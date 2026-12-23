"""Optional synthetic long-equity admission backed by the P20 budget journal."""
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime
import sqlite3

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import aware_time
from src.strategies.common.replay_fill_quote import displayed_shares, fresh_replay_quote
from .sleeve_book import _clock, _encode, _number

_MAX_SQLITE_SHARES = (1 << 63) - 1

# StrategyRunner keys and their exact emitting owners. P20 is never its own child.
_OWNERS = {
    'P01': ('ross_momentum','RossMomentumStrategyV1'),
    'P02': ('statistical_intraday_momentum','StatisticalIntradayMomentum'),
    'P03': ('mean_reversion','MeanReversionStrategy'), 'P04': ('long_horizon_value','LongHorizonValueStrategy'),
    'P05': ('opening_drive','OpeningDriveStrategy'), 'P06': ('vwap_reclaim','VwapReclaimStrategy'),
    'P07': ('power_hour','PowerHourStrategy'), 'P08': ('volatility_expansion','VolatilityExpansionStrategy'),
    'P09': ('range_bound_fade','RangeBoundFadeStrategy'), 'P10': ('support_resistance_channel','SupportResistanceChannelStrategy'),
    'P11': ('event_earnings_reaction','EventEarningsReactionStrategy'), 'P12': ('event_news_shock_continuation','EventNewsShockContinuationStrategy'),
    'P13': ('volatility_contraction_breakout','VolatilityContractionBreakoutStrategy'), 'P14': ('volatility_carry_risk_premium','VolatilityCarryRiskPremiumStrategy'),
    'P15': ('pairs_divergence_reversion','PairsDivergenceReversionStrategy'), 'P16': ('cross_sectional_relative_strength_rotation','CrossSectionalRelativeStrengthRotationStrategy'),
    'P17': ('time_based_seasonality','TimeBasedSeasonalityStrategy'), 'P18': ('trend_following_classic','TrendFollowingClassicStrategy'),
    'P19': ('long_horizon_quality_compounder','LongHorizonQualityCompounderStrategy'),
}


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS p20_permission (sleeve TEXT PRIMARY KEY, ends TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS p20_capacity (sleeve TEXT PRIMARY KEY, free REAL, stamp TEXT, enabled INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS p20_child (decision TEXT PRIMARY KEY,sleeve TEXT,contract INTEGER,"
               "symbol TEXT,qty INTEGER,remaining INTEGER,limit_px REAL,fee REAL,spent REAL,last_at TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS p20_lots (decision TEXT PRIMARY KEY,open_qty INTEGER,basis REAL)")
    db.execute("CREATE TABLE IF NOT EXISTS p20_sales (id TEXT PRIMARY KEY,sleeve TEXT,decision TEXT,"
               "due TEXT,basis REAL,proceeds REAL,applied INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS p20_child_actions (id TEXT PRIMARY KEY,request TEXT,result INTEGER)")


def committed(db,sleeve):
    return db.execute("SELECT COALESCE(SUM(remaining*(limit_px+fee)+spent),0) FROM p20_child WHERE sleeve=?",
                      (sleeve,)).fetchone()[0]


@dataclass(frozen=True)
class ChildBudget:
    path: str
    sleeve: str
    shares: int
    fee_per_share: float = 0

    def admit(self, strategy_key, intent, quote, as_of):
        """Return a funded synthetic intent with an explicit share limit."""
        meta = getattr(intent,'setup_metadata',None)
        if (not isinstance(intent,TradeIntent) or intent.synthetic is not True or intent.direction!='LONG'
                or _OWNERS.get(self.sleeve)!=(strategy_key,intent.strategy_name)
                or not isinstance(meta,dict) or not isinstance(intent.decision_id,str) or not intent.decision_id.strip()
                or type(self.shares) is not int or not 0 < self.shares <= _MAX_SQLITE_SHARES
                or not _number(self.fee_per_share) or self.fee_per_share < 0
                or not fresh_replay_quote(quote,as_of,intent.symbol,meta.get('con_id'))
                or not displayed_shares(quote.ask_size)):
            return None
        decision_at = aware_time(meta.get('decision_at', meta.get('trigger_completed_at_utc')))
        stamp = aware_time(quote.market_timestamp_utc)
        if decision_at is None or not decision_at <= stamp or (as_of-decision_at).total_seconds() > 5:
            return None
        reserve = self.shares*(quote.ask+self.fee_per_share)
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            schema(db)
            capacity = db.execute("SELECT free,stamp,enabled,ends FROM p20_capacity JOIN p20_permission USING(sleeve) WHERE sleeve=?",(self.sleeve,)).fetchone()
            if (not capacity or not capacity[2] or datetime.fromisoformat(capacity[1]) > decision_at
                    or as_of >= datetime.fromisoformat(capacity[3])):
                return None
            previous = db.execute("SELECT sleeve,contract,symbol,qty,remaining,limit_px,fee,last_at FROM p20_child WHERE decision=?",
                                  (intent.decision_id,)).fetchone()
            if previous:
                if datetime.fromisoformat(previous[-1]) > as_of:
                    return None
                if previous[:-1] != (self.sleeve,quote.con_id,intent.symbol,self.shares,self.shares,quote.ask,self.fee_per_share):
                    return None
            else:
                # A later release changes both the sleeve's free budget and
                # ownership of its contract. Do not spend either retroactively.
                prior = db.execute("SELECT last_at FROM p20_child WHERE sleeve=? OR contract=?",
                                   (self.sleeve, quote.con_id))
                if any(datetime.fromisoformat(stamp) > as_of for (stamp,) in prior):
                    return None
                claim = db.execute("SELECT 1 FROM p20_child WHERE contract=? AND sleeve<>? AND (remaining>0 OR spent>0)",
                                   (quote.con_id,self.sleeve)).fetchone()
                if claim or reserve > capacity[0]-committed(db,self.sleeve):
                    return None
                db.execute("INSERT INTO p20_child VALUES (?,?,?,?,?,?,?,?,0,?)",
                           (intent.decision_id,self.sleeve,quote.con_id,intent.symbol,self.shares,self.shares,
                            quote.ask,self.fee_per_share,as_of.isoformat()))
        return replace(intent,setup_metadata={**meta,'p20_sleeve':self.sleeve,'p20_reserved_shares':self.shares,
                                               'p20_limit_ask':quote.ask})

    def update(self, decision, action_id, *, as_of, quote=None, release=False):
        """Simulate a buy at the ask or cancel unfilled shares. Return shares filled by this action."""
        if (not _clock(as_of) or not isinstance(action_id,str) or not action_id.strip() or type(release) is not bool
                or (release and quote is not None)):
            raise ValueError('invalid synthetic child action')
        request = _encode([self.sleeve,decision,as_of,release,None if quote is None else
                           [quote.symbol,quote.con_id,quote.bid,quote.ask,quote.ask_size,
                            quote.market_timestamp_utc,quote.asof_utc]])
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            schema(db)
            receipt = db.execute("SELECT request,result FROM p20_child_actions WHERE id=?",(action_id,)).fetchone()
            if receipt:
                if request!=receipt[0]:
                    raise ValueError('conflicting child action')
                return receipt[1]
            row = db.execute("SELECT contract,symbol,remaining,limit_px,fee,last_at FROM p20_child WHERE decision=? AND sleeve=?",
                             (decision,self.sleeve)).fetchone()
            if not row or as_of < datetime.fromisoformat(row[5]):
                raise ValueError('unknown or out-of-sequence child action')
            contract,symbol,remaining,limit_px,fee,_ = row
            capacity = db.execute("SELECT enabled,stamp,ends FROM p20_capacity JOIN p20_permission USING(sleeve) WHERE sleeve=?",(self.sleeve,)).fetchone()
            if not release and (not capacity or not capacity[0] or as_of<datetime.fromisoformat(capacity[1])
                                or as_of >= datetime.fromisoformat(capacity[2])
                                or not fresh_replay_quote(quote,as_of,symbol,contract)
                                or aware_time(quote.market_timestamp_utc) < datetime.fromisoformat(row[5])):
                raise ValueError('unfunded or stale child fill')
            qty = 0
            if release:
                remaining = 0
            elif quote.ask <= limit_px:
                # A displayed ask can be consumed once across children of this contract.
                key = _encode([contract,quote.market_timestamp_utc])
                db.execute("CREATE TABLE IF NOT EXISTS p20_consumed (tick TEXT PRIMARY KEY,qty INTEGER)")
                old = db.execute("SELECT qty FROM p20_consumed WHERE tick=?",(key,)).fetchone()
                used = old[0] if old else 0
                qty = min(remaining,max(0,displayed_shares(quote.ask_size)-used))
                db.execute("INSERT OR REPLACE INTO p20_consumed VALUES (?,?)",(key,used+qty))
                remaining -= qty
            cost = 0 if release else qty*(quote.ask+fee)
            db.execute("UPDATE p20_child SET remaining=?,spent=spent+?,last_at=? WHERE decision=?",
                       (remaining,cost,as_of.isoformat(),decision))
            if qty:
                db.execute("INSERT INTO p20_lots VALUES (?,?,?) ON CONFLICT(decision) DO UPDATE SET "
                           "open_qty=open_qty+excluded.open_qty,basis=basis+excluded.basis",(decision,qty,cost))
            db.execute("INSERT INTO p20_child_actions VALUES (?,?,?)",(action_id,request,qty))
            return qty

    def close(self, decision, action_id, *, shares, quote, as_of, settles_at):
        """Sell owned simulated inventory on a fresh bid. A later P20 mark must reconcile settlement."""
        if (type(shares) is not int or shares <= 0 or not isinstance(action_id,str) or not action_id.strip()
                or not _clock(as_of) or not _clock(settles_at) or settles_at <= as_of):
            raise ValueError('invalid synthetic child close')
        request = _encode(['sale',self.sleeve,decision,shares,as_of,settles_at,quote.symbol,quote.con_id,
                           quote.bid,quote.ask,quote.bid_size,quote.market_timestamp_utc,quote.asof_utc])
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            db.execute("BEGIN IMMEDIATE")
            schema(db)
            receipt = db.execute("SELECT request,result FROM p20_child_actions WHERE id=?",(action_id,)).fetchone()
            if receipt:
                if request!=receipt[0]:
                    raise ValueError('conflicting sale receipt')
                return receipt[1]
            row = db.execute("SELECT c.contract,c.symbol,c.fee,c.last_at,l.open_qty,l.basis FROM p20_child c "
                             "JOIN p20_lots l USING(decision) WHERE c.decision=? AND c.sleeve=?",
                             (decision,self.sleeve)).fetchone()
            # A recall may disable new entries, but owned lots still need exits.
            # Do not let a new sale rewrite an already reconciled sleeve mark.
            mark = db.execute("SELECT stamp FROM p20_capacity WHERE sleeve=?", (self.sleeve,)).fetchone()
            if (not mark or as_of < datetime.fromisoformat(mark[0])
                    or not row or shares>row[4] or not fresh_replay_quote(quote,as_of,row[1],row[0])
                    or aware_time(quote.market_timestamp_utc)<datetime.fromisoformat(row[3])
                    or quote.bid <= row[2]):
                raise ValueError('unknown, stale or oversized sale')
            # Independent bid depth, shared across every owning lot for this tick.
            db.execute("CREATE TABLE IF NOT EXISTS p20_sold_depth (tick TEXT PRIMARY KEY,qty INTEGER)")
            key = _encode([quote.con_id,quote.market_timestamp_utc])
            old = db.execute("SELECT qty FROM p20_sold_depth WHERE tick=?",(key,)).fetchone()
            used = old[0] if old else 0
            qty = min(shares,max(0,displayed_shares(quote.bid_size)-used))
            if qty:
                basis = row[5]*qty/row[4]
                db.execute("INSERT OR REPLACE INTO p20_sold_depth VALUES (?,?)",(key,used+qty))
                db.execute("UPDATE p20_lots SET open_qty=open_qty-?,basis=basis-? WHERE decision=?",(qty,basis,decision))
                db.execute("INSERT INTO p20_sales VALUES (?,?,?,?,?,?,0)",
                           (action_id,self.sleeve,decision,settles_at.isoformat(),basis,qty*(quote.bid-row[2])))
                db.execute("UPDATE p20_child SET last_at=? WHERE decision=?",(as_of.isoformat(),decision))
            db.execute("INSERT INTO p20_child_actions VALUES (?,?,?)",(action_id,request,qty))
            return qty


def settled_child_pnl(db, as_of):
    """Release sale basis only upon settlement and reconcile realized net P&L in the next sleeve mark."""
    net = {}
    pending = db.execute("SELECT id,sleeve,decision,due,basis,proceeds FROM p20_sales WHERE applied=0").fetchall()
    for receipt,sleeve,decision,due,basis,proceeds in pending:
        if datetime.fromisoformat(due)>as_of:
            continue
        net[sleeve] = net.get(sleeve,0)+proceeds-basis
        db.execute("UPDATE p20_child SET spent=MAX(0,spent-?) WHERE decision=?",(basis,decision))
        db.execute("UPDATE p20_sales SET applied=1 WHERE id=?",(receipt,))
    return net
