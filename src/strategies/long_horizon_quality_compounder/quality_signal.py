"""Measure as-of issuer quality, affordability and a separate price trigger for SIM."""
from dataclasses import dataclass, replace
from datetime import datetime
from statistics import median, fmean

from src.market_data.candidate_identity import CandidateIdentity
from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, covered_replay_close_sessions, positive_number,
)
from src.strategies.common.replay_fill_quote import displayed_shares, fresh_replay_quote
from . import quality_fundamentals, quality_growth, peer_quality, valuation, moats
from .industry_scope import IssuerSector, supports_operating_cash_model
from .statements import Statement, validated_years
from .strategy_policy_v2 import POLICY_V2


@dataclass(frozen=True)
class QualityClose:
    con_id: int
    at: datetime
    known_at: datetime
    price: float


@dataclass(frozen=True)
class CompounderCandidate:
    identity: CandidateIdentity
    issuer_cik: int
    binding_known_at: datetime
    statements: tuple[Statement, ...]
    method: str
    family: str
    closes: tuple[QualityClose, ...]
    sector: IssuerSector
    ordinary_shares_per_unit: float
    share_basis_source: str
    max_fcf_multiple: float = 25.0
    benchmark: tuple[QualityClose, ...] = ()
    valuation_reference: object = None
    peer_snapshot: object = None
    moats: tuple = ()
    hurdle: object = None

    @property
    def symbol(self):
        return self.identity.symbol if isinstance(self.identity, CandidateIdentity) else ''


def _prices(closes, con_id, window, now):
    if (type(con_id) is not int or con_id <= 0 or len(closes) < 3 or
            any(not isinstance(m, QualityClose) or type(m.con_id) is not int or m.con_id != con_id
                or not positive_number(m.price) or aware_time(m.at) is None or aware_time(m.known_at) is None
                or not m.at <= m.known_at <= now for m in closes)
            or closes[-1].at != window.previous_close
            or not covered_replay_close_sessions(tuple(m.at for m in closes))):
        return ()
    return tuple(m.price for m in closes)


def _confirmation(row, quote, window, now):
    prices = _prices(row.closes, row.identity.con_id, window, now)
    if not prices:
        return None
    if row.family == 'SF_DAILY_TREND_PULLBACK':
        if len(prices) < 21:
            return None
        ema = fmean(prices[:20])
        for p in prices[20:-1]:
            ema += 2/21 * (p-ema)
        if prices[-1] <= ema < quote.bid:
            return 'XL_EMA_RECLAIM'
    elif row.family == 'SF_MACRO_REGIME_SHIFT':
        if not row.benchmark or row.benchmark[-1].con_id == row.identity.con_id:
            return None
        benchmark = _prices(row.benchmark, row.benchmark[-1].con_id, window, now)
        if (len(benchmark) >= 22 and benchmark[-2] <= fmean(benchmark[-22:-2])
                and benchmark[-1] > fmean(benchmark[-21:-1]) and quote.bid > max(prices[-3:])):
            return 'XL_RANGE_BREAK'
    elif row.family == 'SF_LONG_TERM_ACCUMULATION' and quote.bid > max(prices[-3:]):
        return 'XL_MEASURED_MOVE'
    return None


def _maximum_ask(years, multiple):
    if len(years) < 3 or not positive_number(multiple):
        return None
    try:
        # Use the latest comparable diluted denominator for normalized owner cash.
        shares = years[-1]['diluted_shares']
        cash = [r['operating_cash_flow']-r['capex'] for r in years[-3:]]
        if (not positive_number(shares) or min(cash) <= 0
                or any(r['capex'] < 0 or r['net_income'] <= 0 for r in years[-3:])):
            return None
        cap = median(cash) / shares * multiple
        return cap if positive_number(cap) else None
    except (KeyError, ArithmeticError):
        return None


def _passes(row, years, latest, quote, now):
    for module in (quality_fundamentals, quality_growth):
        if row.method in module.METHODS:
            return module.detect(row.method, years)
    if row.method in valuation.METHODS:
        if not any(detect(name, years) for detect, name in (
                (quality_fundamentals.detect, 'PERSISTENT_ROA'),
                (quality_fundamentals.detect, 'GROSS_PROFITABILITY'),
                (quality_growth.detect, 'PRODUCTIVE_REINVESTMENT'))):
            return False
        ref = row.valuation_reference
        if row.method == 'QUALITY_VALUATION_PULLBACK' and (
                not isinstance(ref, valuation.ValuationReference) or not positive_number(ref.reference_ask)
                or ref.accession != latest.accession or
                aware_time(ref.quoted_at) is None or ref.quoted_at < latest.known_at):
            return False
        if row.method == 'QUALITY_VALUATION_PULLBACK':
            ref = replace(ref, reference_ask=ref.reference_ask/row.ordinary_shares_per_unit)
        return valuation.detect(row.method, years, quote.ask/row.ordinary_shares_per_unit, ref, con_id=row.identity.con_id, as_of=now)
    if row.method in peer_quality.METHODS:
        if not isinstance(row.peer_snapshot, peer_quality.PeerUniverse) or row.peer_snapshot.sector != str(row.sector.gics_sector):
            return False
        arguments = dict(con_id=row.identity.con_id, cik=row.issuer_cik, as_of=now)
        return (peer_quality.peer_quality_select(row.method, row.peer_snapshot, **arguments)
                and peer_quality.peer_matches_statements(row.method, row.peer_snapshot, row.statements, **arguments))
    if row.method in moats.METHODS:
        return moats.qualified_moat(row.method, years, row.moats, row.hurdle, issuer_cik=row.issuer_cik, as_of=now)
    return False


def compounder_signal(row, quote, window, now):
    identity = row.identity
    if (not isinstance(identity, CandidateIdentity) or not row.symbol or identity.sec_type != 'STK'
            or identity.currency != 'USD' or type(row.issuer_cik) is not int or row.issuer_cik <= 0
            or not positive_number(row.ordinary_shares_per_unit) or not isinstance(row.share_basis_source, str)
            or not row.share_basis_source.strip() or aware_time(row.binding_known_at) is None or row.binding_known_at > now
            or not fresh_replay_quote(quote, now, row.symbol, identity.con_id)
            or not min(displayed_shares(quote.ask_size), displayed_shares(quote.bid_size))
            or 100 * (quote.ask-quote.bid)/quote.bid > POLICY_V2.liquidity_sanity_model.spread_max_pct):
        return None
    if not supports_operating_cash_model(row.sector, issuer_cik=row.issuer_cik, con_id=identity.con_id, as_of=now):
        return None
    years = validated_years(row.statements, issuer_cik=row.issuer_cik, as_of=now)
    cap = _maximum_ask(years, row.max_fcf_multiple)
    if cap is None:
        return None
    cap *= row.ordinary_shares_per_unit
    if not positive_number(cap) or quote.ask > cap:
        return None
    latest = max((s for s in row.statements if s.known_at <= now), key=lambda s: (s.period_end,s.known_at))
    if not _passes(row, years, latest, quote, now):
        return None
    trigger = _confirmation(row, quote, window, now)
    if trigger is None:
        return None
    stop = min(p.price for p in row.closes[-3:])
    if stop >= quote.bid:
        return None
    decision_id = f'P19/{identity.con_id}/{latest.accession}/{window.target_session}/{row.family}/{row.method}'
    return TradeIntent(symbol=row.symbol, direction='LONG', strategy_name='LongHorizonQualityCompounderStrategy',
                       confidence=0.0, trader_type='INVESTMENT', synthetic=True, pattern_name=row.method,
                       rationale=f'{row.method} qualified on {latest.accession}; opening price confirmed {row.family}.',
                       setup_family_id=row.family, trigger_id=trigger, decision_id=decision_id,
                       stop_loss_price=stop, invalidation_level=stop,
                       setup_metadata={'con_id':identity.con_id, 'issuer_cik':row.issuer_cik, 'accession':latest.accession,
                                       'method':row.method, 'decision_at':now.isoformat(), 'max_price':cap})
