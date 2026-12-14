"""Offline, single-issuer USD compounder campaign; no broker dependencies or writes."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import floor, isfinite

from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import aware_time, positive_number
from src.strategies.common.replay_fill_quote import displayed_shares, fresh_replay_quote
from src.utils.time_utils import to_ny_time
from .statement_exit import StatementThesis, statement_thesis_failed
from .strategy import IssuerProfitabilityComparisonCandidate, compare_issuer_profitability


@dataclass(frozen=True)
class QualityPosition:
    symbol: str
    con_id: int
    issuer_cik: int
    entered_at: datetime
    last_quote_at: datetime
    last_decision: datetime
    starting_cash: float
    cash: float
    max_weight: float
    max_risk: float
    fee: float
    stop: float
    shares: int = 0
    net_realized: float = 0
    average_cost: float = 0
    sale_proceeds: float = 0  # net sale receipts are included in cash but reserved
    exit_reason: str | None = None
    method: str | None = None
    entry_accession: str | None = None
    last_assessed_at: datetime | None = None


def _entry_terms(idea, quote, as_of):
    if (not isinstance(idea, TradeIntent) or idea.synthetic is not True or idea.direction != 'LONG'
            or idea.strategy_name != 'LongHorizonQualityCompounderStrategy'
            or not isinstance(idea.setup_metadata, dict)):
        return None
    data = idea.setup_metadata
    if (type(data.get('issuer_cik')) is not int or data['issuer_cik'] <= 0
            or not fresh_replay_quote(quote, as_of, idea.symbol, data.get('con_id'))):
        return None
    decided = aware_time(data.get('decision_at'))
    stamp = aware_time(quote.market_timestamp_utc)
    if (decided is None or not decided <= stamp <= decided+timedelta(seconds=5)
            or not positive_number(data.get('max_price')) or quote.ask > data['max_price']
            or not positive_number(idea.stop_loss_price) or quote.bid <= idea.stop_loss_price):
        return None
    return decided, stamp


def _buy(position, quote, stop):
    """Cap post-fill notional at the marked account weight and total modeled stop loss."""
    price, fee = quote.ask, position.fee
    equity = position.cash + position.shares * quote.bid
    qty_by_cap = floor(max(0, equity * position.max_weight / price - position.shares))
    prior_risk = max(0, position.starting_cash-position.cash-position.shares*(stop-fee))
    remaining_risk = max(0, position.max_risk-prior_risk)
    qty = min(displayed_shares(quote.ask_size), qty_by_cap,
              floor(remaining_risk / (price-stop+2*fee)),
              floor(max(0, position.cash-position.sale_proceeds-position.shares*fee) / (price+2*fee)))
    if not qty:
        return position
    shares = position.shares+qty
    cost = (position.average_cost*position.shares + price*qty) / shares
    return replace(position, shares=shares, cash=position.cash-qty*(price+fee),
                   average_cost=cost, stop=stop, net_realized=position.net_realized-qty*fee)


def open_quality(intent, quote, *, cash, max_risk, fee_per_share, as_of, max_weight=.08):
    terms = _entry_terms(intent, quote, as_of)
    if (terms is None or not positive_number(cash) or not positive_number(max_risk)
            or not positive_number(max_weight) or max_weight > .08
            or type(fee_per_share) not in (int,float) or not isfinite(fee_per_share) or fee_per_share < 0):
        return None
    decided, stamp = terms
    pos = QualityPosition(intent.symbol, quote.con_id, intent.setup_metadata['issuer_cik'], stamp, stamp, decided, cash, cash,
                          max_weight, max_risk, fee_per_share, intent.stop_loss_price,
                          method=intent.setup_metadata.get("method"), entry_accession=intent.setup_metadata.get("accession"), last_assessed_at=as_of)
    opened = _buy(pos, quote, pos.stop)
    return opened if opened.shares else None


def assess_quality_thesis(position, filings, *, as_of):
    """Two consecutive annual gross-profit/assets declines and >=25% cumulative erosion.

    This is an explicit simulation exit threshold. All three annual filings must
    be comparable. The latest one must have appeared after entry and be current.
    """
    if not isinstance(filings, (list, tuple)) or len(filings) != 3:
        return False
    first, middle, last = filings
    recent = compare_issuer_profitability(IssuerProfitabilityComparisonCandidate(middle,last), assessed_at=as_of)
    early = compare_issuer_profitability(IssuerProfitabilityComparisonCandidate(first,middle), assessed_at=as_of)
    if (early is None or recent is None or last.identity.con_id != position.con_id or last.symbol != position.symbol
            or last.issuer_cik != position.issuer_cik
            or not to_ny_time(position.entered_at).date() < recent.latest.filed_on
            or (to_ny_time(as_of).date()-recent.latest.filed_on).days > 450):
        return False
    base = early.previous.gross_profit_to_assets
    return (base > 0 and early.profitability_change < 0 and recent.profitability_change < 0
            and recent.latest.gross_profit_to_assets <= base*3/4)


def review_quality(position, quote, *, as_of, idea=None, thesis=None):
    """A missing thesis update preserves holdings. Fresh adverse facts or stop trigger exit."""
    if not isinstance(position, QualityPosition):
        raise ValueError('invalid synthetic quality position')
    if not position.shares or not fresh_replay_quote(quote, as_of, position.symbol, position.con_id):
        return position
    stamp = aware_time(quote.market_timestamp_utc)
    if stamp <= position.last_quote_at or (position.last_assessed_at and as_of < position.last_assessed_at):
        return position
    updated = replace(position,last_quote_at=stamp, last_assessed_at=as_of)
    reason = position.exit_reason
    if reason is None:
        if quote.bid <= position.stop:
            reason = 'STOP'
        elif isinstance(thesis, StatementThesis) and statement_thesis_failed(position, thesis, stamp):
            reason = 'METHOD_DETERIORATION'
        elif assess_quality_thesis(position, thesis, as_of=stamp):
            reason = 'FUNDAMENTAL_DETERIORATION'
    if reason:
        qty = min(position.shares,displayed_shares(quote.bid_size))
        credit = qty*(quote.bid-position.fee)
        return replace(updated, shares=position.shares-qty, cash=position.cash+credit,
                       sale_proceeds=position.sale_proceeds+credit, exit_reason=reason,
                       net_realized=position.net_realized+credit-qty*position.average_cost)
    terms = _entry_terms(idea,quote,as_of)
    if terms is None or idea.setup_metadata['issuer_cik'] != position.issuer_cik or terms[0] <= position.last_decision:
        return updated
    return _buy(replace(updated,last_decision=terms[0]),quote,max(position.stop,idea.stop_loss_price))
