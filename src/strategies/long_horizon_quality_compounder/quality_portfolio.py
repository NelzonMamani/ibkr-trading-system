"""Cross-campaign capital and daily risk for offline USD quality-equity simulation."""
from dataclasses import dataclass, replace
from datetime import datetime, date, time
from math import floor, isfinite
from zoneinfo import ZoneInfo
from src.strategies.common.intraday_replay import aware_time, positive_number
from src.strategies.common.replay_fill_quote import fresh_replay_quote, displayed_shares
from .quality_replay import open_quality, review_quality

NY = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class QualityBook:
    cash: float
    campaigns: tuple = ()
    # Cash includes net sale proceeds. Only receipts with an explicit due time
    # become spendable when that time has passed.
    settlements: tuple = ()
    last_execution: datetime | None = None
    day: date | None = None
    opening_equity: float = 0
    day_locked: bool = False


def step_quality_book(book, quotes, *, con_id=None, as_of, idea=None, thesis=None,
                      max_risk=100, fee_per_share=0, sale_settles_at=None):
    """Update one contract from a synchronized mark set. Establish each day at its open."""
    if (not isinstance(book, QualityBook) or type(book.cash) not in (int,float) or not isfinite(book.cash)
            or book.cash < 0 or con_id is not None and (type(con_id) is not int or con_id<=0) or aware_time(as_of) is None
            or not isinstance(as_of,datetime) or type(quotes) is not dict
            or con_id is None and (idea is not None or thesis is not None)
            or not positive_number(max_risk) or type(fee_per_share) not in (int,float)
            or not isfinite(fee_per_share) or fee_per_share<0
            or sale_settles_at is not None and (not isinstance(sale_settles_at,datetime)
                or aware_time(sale_settles_at) is None or sale_settles_at <= as_of)):
        raise ValueError('invalid portfolio cycle')
    if book.last_execution and as_of < book.last_execution:
        raise ValueError('out-of-order portfolio cycle')
    states = {p.con_id:p for p in book.campaigns}
    held = {cid:p for cid,p in states.items() if p.shares}
    old = states.get(con_id)
    if old and as_of <= old.last_quote_at:
        return book
    mark_only = con_id is None or old is None and idea is None
    for cid in set(held) | (set() if mark_only else {con_id}):
        symbol = states[cid].symbol if cid in states else getattr(idea,'symbol',None)
        if not fresh_replay_quote(quotes.get(cid), as_of, symbol, cid):
            raise ValueError('fresh quotes required for all held and affected equities')
    now = as_of.astimezone(NY)
    if now.weekday() >= 5 or not time(9,30) <= now.time() < time(16):
        raise ValueError('quality replay requires a modeled regular trading session')
    nav = book.cash + sum(p.shares*quotes[cid].bid for cid,p in held.items())
    if now.date() != book.day:
        if now.time().replace(second=0,microsecond=0) != time(9,30):
            raise ValueError('first equity mark must be in opening minute')
        opening, locked = nav, False
    else:
        opening, locked = book.opening_equity, book.day_locked
    locked = locked or nav <= opening * (1-.018)
    pending = tuple((due,value) for due,value in book.settlements if due is None or due>as_of)
    if mark_only:
        return replace(book,settlements=pending,last_execution=as_of,day=now.date(),
                       opening_equity=opening,day_locked=locked)
    available = book.cash-sum(value for _,value in pending)
    q = quotes[con_id]
    fee = old.fee if old else fee_per_share
    held_qty = old.shares if old else 0
    capacity = min(floor(max(0, .08*nav/q.ask - held_qty)),
                   floor(max(0, available)/(q.ask+2*fee)))
    data = getattr(idea, 'setup_metadata', None)
    issuer = data.get('issuer_cik') if isinstance(data, dict) else None
    duplicate_issuer = any(cid != con_id and p.issuer_cik == issuer for cid,p in held.items())
    can_buy = not locked and not duplicate_issuer and (con_id in held or len(held) < 6)
    limited = replace(q,ask_size=min(capacity,displayed_shares(q.ask_size)) if can_buy else 0)
    opening_new = old is None or old.shares == 0 and idea is not None
    if opening_new:
        new = open_quality(idea,limited,cash=nav,max_risk=max_risk,fee_per_share=fee,as_of=as_of)
    else:
        new = review_quality(old,limited,as_of=as_of,idea=idea,thesis=thesis)
    cash = book.cash
    if new is not None:
        cash_delta = new.cash-(new.starting_cash if opening_new else old.cash)
        cash += cash_delta
        if new.shares < held_qty and cash_delta>0:
            pending += ((sale_settles_at,cash_delta),)
        states[con_id] = new
    return QualityBook(cash,tuple(states[cid] for cid in sorted(states)),pending,as_of,now.date(),opening,locked)
