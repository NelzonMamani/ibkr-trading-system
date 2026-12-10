"""Transactional offline earnings campaigns. Only executable, contract-bound quotes fill shares."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import floor, isfinite
import sqlite3

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import aware_time, positive_number
from src.strategies.common.replay_fill_quote import displayed_shares, fresh_replay_quote
from src.utils.time_utils import to_ny_time
from .strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class BorrowLocate:
    con_id: int
    symbol: str
    known_at: datetime
    valid_until: datetime
    available_shares: int
    annual_rate: float
    source: str


@dataclass(frozen=True)
class EventCorrection:
    con_id: int
    event_id: str
    known_at: datetime
    source: str
    reason: str  # WITHDRAWN or MATERIAL_CORRECTION


@dataclass(frozen=True)
class SubsequentEarnings:
    con_id: int
    symbol: str
    prior_event_id: str
    event_id: str
    released_at: datetime
    observed_at: datetime
    source: str


def _clock(t):
    return isinstance(t,datetime) and t.utcoffset() is not None


def _valid_fee(v):
    return type(v) in (float,int) and isfinite(v) and v >= 0


def _stamp(t):
    return t.astimezone(timezone.utc).isoformat()


def _locate_ok(locate, cid, symbol, at):
    return (isinstance(locate,BorrowLocate) and type(locate.con_id) is int and locate.con_id==cid
            and locate.symbol==symbol and _clock(locate.known_at) and _clock(locate.valid_until)
            and locate.known_at <= at < locate.valid_until and type(locate.available_shares) is int
            and locate.available_shares>0 and _valid_fee(locate.annual_rate)
            and isinstance(locate.source,str) and bool(locate.source.strip()))


class EarningsStore:
    """One SQLite file per simulated cash account, with short-sale collateral kept separate."""
    def __init__(self,path,*,cash):
        if not positive_number(cash):
            raise ValueError("invalid initial cash")
        self.path=path
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS p11_account (id INTEGER PRIMARY KEY,initial REAL,free REAL,day TEXT,opening REAL,locked INTEGER,clock TEXT)")
            db.execute("INSERT OR IGNORE INTO p11_account VALUES (1,?,?,NULL,?,0,NULL)",(cash,cash,cash))
            if db.execute("SELECT initial FROM p11_account").fetchone()[0]!=cash:
                raise ValueError("initial cash conflicts with the saved account")
            db.execute("""CREATE TABLE IF NOT EXISTS p11_trade (
                decision TEXT PRIMARY KEY, cid INTEGER, symbol TEXT, event TEXT, side TEXT,
                qty INTEGER, entered TEXT, last TEXT, entry REAL, stop REAL, target REAL,
                deadline TEXT, fee REAL, collateral REAL, rate REAL, borrow_end TEXT, reason TEXT, reason_at TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS p11_fills(decision TEXT,stamp TEXT,qty INTEGER,price REAL,fee REAL,borrow REAL, PRIMARY KEY(decision,stamp))")
            db.execute("CREATE TABLE IF NOT EXISTS p11_settlement (decision TEXT,fill TEXT,amount REAL,due TEXT,PRIMARY KEY(decision,fill))")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            db.row_factory=sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def _settle(db,now):
        last=db.execute("SELECT clock FROM p11_account").fetchone()[0]
        if last and _stamp(now)<last:
            return False
        db.execute("UPDATE p11_account SET clock=?",(_stamp(now),))
        rows=db.execute("SELECT SUM(amount) FROM p11_settlement WHERE due IS NOT NULL AND due<=?",(_stamp(now),)).fetchone()
        if rows[0] is not None:
            db.execute("UPDATE p11_account SET free=free+?",(rows[0],))
            db.execute("DELETE FROM p11_settlement WHERE due IS NOT NULL AND due<=?",(_stamp(now),))

        return True

    def confirm_settlement(self,decision,fill_at,*,amount,as_of):
        """Credit one previously unconfirmed simulated settlement by its original fill key."""
        if (not isinstance(decision,str) or not _clock(fill_at) or not _clock(as_of)
                or fill_at>as_of or not positive_number(amount)):
            return False
        with self._transaction() as db:
            if not self._settle(db,as_of):
                return False
            row=db.execute("SELECT amount,due FROM p11_settlement WHERE decision=? AND fill=?",
                           (decision,_stamp(fill_at))).fetchone()
            if row is None or row['due'] is not None or abs(row['amount']-amount)>1e-8:
                return False
            db.execute("DELETE FROM p11_settlement WHERE decision=? AND fill=?",(decision,_stamp(fill_at)))
            db.execute("UPDATE p11_account SET free=free+?",(row['amount'],))
            return True

    def book(self):
        with self._transaction() as db:
            return dict(cash=db.execute("SELECT free FROM p11_account").fetchone()[0],
                        unsettled=db.execute("SELECT COALESCE(SUM(amount),0) FROM p11_settlement").fetchone()[0],
                        positions=[dict(r) for r in db.execute("SELECT * FROM p11_trade WHERE qty>0 ORDER BY cid")],
                        fills=[dict(r) for r in db.execute("SELECT * FROM p11_fills ORDER BY stamp,decision")])

    @staticmethod
    def _mark(db,marks,now):
        """Update the daily loss lock, including outstanding borrow at supplied marks."""
        day=to_ny_time(now).date().isoformat()
        acc=db.execute("SELECT * FROM p11_account").fetchone()
        positions=db.execute("SELECT * FROM p11_trade WHERE qty>0").fetchall()
        unsettled=db.execute("SELECT COALESCE(SUM(amount),0) FROM p11_settlement").fetchone()[0]
        equity=acc['free']+unsettled
        if not isinstance(marks,(list,tuple)):
            return None
        quotes={getattr(q,'con_id',None):q for q in marks}
        if len(quotes)!=len(marks):
            return None
        for p in positions:
            q=quotes.get(p['cid'])
            if not fresh_replay_quote(q,now,p['symbol'],p['cid']):
                return None
            if p['side']=='LONG':
                equity+=p['qty']*q.bid
            else:
                elapsed=(now-aware_time(p['entered'])).total_seconds()
                accrued=p['entry']*p['rate']*elapsed/(365*86400)
                equity+=p['qty']*(p['collateral']+p['entry']-q.ask-accrued)
        if day==acc['day']:
            opening,locked=acc['opening'],bool(acc['locked'])
        else:
            local=to_ny_time(now)
            if positions and (local.hour,local.minute)!=(9,30):
                return None
            opening,locked=equity,False
        locked=locked or equity<=opening*(1-POLICY_V2.risk_model.daily_loss_limit)
        db.execute("UPDATE p11_account SET day=?,opening=?,locked=?",(day,opening,locked))
        return None if locked else equity

    def mark(self,quotes,*,as_of):
        """Provide a synchronized opening or intraday account mark without a trade."""
        if not _clock(as_of):
            return None
        with self._transaction() as db:
            if self._settle(db,as_of):
                return self._mark(db,quotes,as_of)

    def enter(self,intent,quote,*,max_risk,fee_per_share,as_of,locate=None,marks=()):
        """Try one opening fill. Multiple held contracts require current marks for all of them."""
        if (not _clock(as_of) or not isinstance(intent,TradeIntent) or intent.synthetic is not True
                or intent.strategy_name!="EventEarningsReactionStrategy" or intent.direction not in ("LONG","SHORT")
                or not isinstance(intent.decision_id,str) or not intent.decision_id.strip()
                or not isinstance(intent.setup_metadata,dict) or not positive_number(max_risk)
                or not _valid_fee(fee_per_share)):
            return 0
        data=intent.setup_metadata
        cid=data.get("con_id")
        eid=data.get("earnings_event_id")
        decided=aware_time(data.get("decision_at") or data.get("trigger_completed_at_utc"))
        end=aware_time(data.get("window_end") or data.get("opening_cutoff_utc"))
        if (not isinstance(eid,str) or not eid.strip() or decided is None or end is None
                or not fresh_replay_quote(quote,as_of,intent.symbol,cid)):
            return 0
        stamp=aware_time(quote.market_timestamp_utc)
        if not decided <= stamp <= as_of < end or as_of-decided > timedelta(seconds=5):
            return 0
        hold=data.get("replay_maximum_hold_seconds")
        if hold is not None:
            if not positive_number(hold):
                return 0
            if hold < (end-stamp).total_seconds():
                end=stamp+timedelta(seconds=hold)
        stop,target=intent.stop_loss_price,intent.take_profit_price
        if not positive_number(stop) or not positive_number(target):
            return 0
        short=intent.direction=="SHORT"
        if short:
            if not (target<quote.bid<=quote.ask<stop and _locate_ok(locate,cid,intent.symbol,stamp)):
                return 0
            price,depth=quote.bid,min(displayed_shares(quote.bid_size),locate.available_shares)
        else:
            if not stop<quote.bid<=quote.ask<target:
                return 0
            price,depth=quote.ask,displayed_shares(quote.ask_size)
        if (quote.ask-quote.bid)/quote.bid*100 > POLICY_V2.liquidity_sanity_model.spread_max_pct:
            return 0
        with self._transaction() as db:
            if not self._settle(db,as_of):
                return 0
            if db.execute("SELECT 1 FROM p11_trade WHERE decision=? OR (cid=? AND (qty>0 OR last>=?))",
                          (intent.decision_id,cid,_stamp(stamp))).fetchone():
                return 0
            held=db.execute("SELECT * FROM p11_trade WHERE qty>0").fetchall()
            account=db.execute("SELECT * FROM p11_account").fetchone()
            nav=self._mark(db,marks,as_of)
            if nav is None or len(held)>=POLICY_V2.risk_model.max_open_positions:
                return 0
            # 150% cash collateral for a simulated short, plus restricted sale proceeds.
            collateral=(1.5 if short else 1.)*price
            qty=min(depth,floor(nav*POLICY_V2.risk_model.max_position_pct/price),
                    floor(account['free']/(collateral+2*fee_per_share)),
                    floor(max_risk/(abs(price-stop)+2*fee_per_share)))
            if qty<=0:
                return 0
            db.execute("INSERT INTO p11_trade VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                       (intent.decision_id,cid,intent.symbol,eid,intent.direction,qty,_stamp(stamp),_stamp(stamp),
                        price,stop,target,_stamp(end),fee_per_share,collateral,locate.annual_rate if short else 0,
                        _stamp(locate.valid_until) if short else None))
            db.execute("UPDATE p11_account SET free=free-?",(qty*(collateral+fee_per_share),))
            db.execute("INSERT INTO p11_fills VALUES (?,?,?,?,?,0)",
                       (intent.decision_id,_stamp(stamp),-qty if short else qty,price,qty*fee_per_share))
            return qty

    def review(self,con_id,quote,*,as_of,revision=None,settles_at=None,other_marks=()):
        """Close at bid/ask as depth arrives. Unsettled exit cash stays reserved."""
        if not _clock(as_of) or type(con_id) is not int or (settles_at is not None and
                (not _clock(settles_at) or settles_at<=as_of)):
            return 0
        with self._transaction() as db:
            if not self._settle(db,as_of):
                return 0
            p=db.execute("SELECT * FROM p11_trade WHERE cid=? AND qty>0",(con_id,)).fetchone()
            if p is None:
                return 0
            reason=p["reason"]
            reason_at=aware_time(p["reason_at"])
            if (not reason and isinstance(revision,EventCorrection) and revision.con_id==con_id
                    and revision.event_id==p['event'] and revision.reason in ('WITHDRAWN','MATERIAL_CORRECTION')
                    and isinstance(revision.source,str) and revision.source.strip() and _clock(revision.known_at)
                    and aware_time(p['entered'])<=revision.known_at<=as_of):
                reason=revision.reason
                reason_at=revision.known_at
            elif (not reason and isinstance(revision,SubsequentEarnings)
                    and revision.con_id==con_id and revision.symbol==p['symbol']
                    and revision.prior_event_id==p['event'] and revision.event_id!=p['event']
                    and isinstance(revision.event_id,str) and revision.event_id.strip()
                    and isinstance(revision.source,str) and revision.source.strip()
                    and _clock(revision.released_at) and _clock(revision.observed_at)
                    and aware_time(p['entered'])<revision.released_at<=revision.observed_at<=as_of):
                reason='NEXT_EARNINGS'
                reason_at=revision.observed_at
            if reason and not p['reason']:
                db.execute("UPDATE p11_trade SET reason=?,reason_at=? WHERE decision=?",(reason,_stamp(reason_at),p["decision"]))
            if not fresh_replay_quote(quote,as_of,p['symbol'],con_id):
                return 0
            stamp=aware_time(quote.market_timestamp_utc)
            if isinstance(other_marks,(tuple,list)):
                self._mark(db,(*other_marks,quote),as_of)
            if stamp<=aware_time(p['last']) or (reason_at is not None and stamp<reason_at):
                return 0
            short=p['side']=='SHORT'
            price=quote.ask if short else quote.bid
            if not reason:
                if (price>=p['stop'] if short else price<=p['stop']):
                    reason='STOP'
                elif (price<=p['target'] if short else price>=p['target']):
                    reason='TARGET'
                elif short and stamp>=aware_time(p['borrow_end']):
                    reason='BORROW_EXPIRY'
                elif stamp>=aware_time(p['deadline']):
                    reason='WINDOW_END'
            qty=min(p['qty'],displayed_shares(quote.ask_size if short else quote.bid_size)) if reason else 0
            db.execute("UPDATE p11_trade SET qty=qty-?,last=?,reason=? WHERE decision=?",
                       (qty,_stamp(stamp),reason,p["decision"]))
            if qty:
                elapsed=(stamp-aware_time(p['entered'])).total_seconds()
                borrow=qty*p['entry']*p['rate']*elapsed/(365*86400)
                net_per=p['collateral']+p['entry']-price if short else price
                net=qty*(net_per-p['fee'])-borrow
                if net<=0:
                    db.execute('UPDATE p11_account SET free=free+?',(net,))
                else:
                    db.execute("INSERT INTO p11_settlement(decision,fill,amount,due) VALUES (?,?,?,?)",
                               (p["decision"],_stamp(stamp),net,_stamp(settles_at) if settles_at else None))
                db.execute("INSERT INTO p11_fills VALUES (?,?,?,?,?,?)",
                           (p['decision'],_stamp(stamp),qty if short else -qty,price,qty*p['fee'],borrow))
            return qty
