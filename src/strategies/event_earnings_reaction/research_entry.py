"""Offline-only composition of as-released fundamentals, drift and executable price evidence."""
from datetime import timedelta
from math import isfinite
from src.models.data_models import TradeIntent
from src.strategies.common.intraday_replay import (
    aware_time, covered_replay_close_sessions, contiguous_regular_bars, fresh_trigger_bar_end, positive_number, validate_replay_evidence,
)
from .strategy_policy_v2 import POLICY_V2
from . import fundamentals, price_reactions, post_earnings_drift, attention, call_tone, intraday_release


def _side(value):
    if value in ("BULLISH", "LONG"):
        return "LONG"
    if value in ("BEARISH", "SHORT"):
        return "SHORT"
    return None


def _fundamental(row, event, now):
    if row.fundamental_method in fundamentals.METHODS:
        facts = row.facts
        if (not isinstance(facts, fundamentals.EarningsFacts) or facts.released_at != event.released_at
                or aware_time(facts.observed_at) is None or facts.observed_at < event.observed_at
                or not isinstance(facts.metrics, tuple)):
            return None
        for metric in facts.metrics:
            if isinstance(metric, fundamentals.Comparison) and metric.metric == 'EPS':
                if (metric.actual != event.actual_eps or metric.expected != event.consensus_eps or
                        metric.expected_at != event.consensus_observed_at):
                    return None
        return _side(fundamentals.fundamental_direction(row.fundamental_method, facts, symbol=event.symbol,
                     con_id=event.con_id, event_id=event.event_id, as_of=now))
    if row.fundamental_method in call_tone.METHODS:
        return _side(call_tone.classify_call(row.fundamental_method, row.facts, symbol=event.symbol,
                     con_id=event.con_id, event_id=event.event_id, release_at=event.released_at, as_of=now))
    return None


def _drift(row, event, now):
    kwargs = dict(con_id=event.con_id, event_id=event.event_id, released_at=event.released_at, as_of=now)
    if row.drift_method in post_earnings_drift.METHODS:
        evidence = row.drift
        if (not isinstance(evidence,post_earnings_drift.DriftEvidence)
                or (evidence.eps,evidence.forecast_eps,evidence.actual_known_at,evidence.forecast_known_at)
                != (event.actual_eps,event.consensus_eps,event.observed_at,event.consensus_observed_at)):
            return None
        if row.drift_method == "PEAD_EPS_REVENUE_CONFIRMATION" and isinstance(row.facts,fundamentals.EarningsFacts):
            sales = [m for m in row.facts.metrics if m.metric == "REVENUE"]
            if len(sales)!=1 or (sales[0].actual,sales[0].expected)!=(evidence.revenue,evidence.forecast_revenue):
                return None
        return _side(post_earnings_drift.drift_signal(row.drift_method,evidence,**kwargs))
    if row.drift_method in attention.METHODS:
        if row.drift_method == "MARKET_MOVING_DAY_UNDERREACTION" and event.actual_eps >= event.consensus_eps:
            return None
        evidence = row.drift
        if (not isinstance(evidence,attention.AttentionEvidence)
                or not covered_replay_close_sessions((evidence.start,evidence.end))):
            return None
        return _side(attention.attention_signal(row.drift_method,evidence,**kwargs))
    return None


def measured_entry(row, quote, now, window):
    """Require the final trigger to develop after the release was public."""
    evidence = validate_replay_evidence(row,quote,assessed_at=now,
                   spread_max_pct=POLICY_V2.liquidity_sanity_model.spread_max_pct)
    event = row.release
    from .strategy import EarningsReplayRelease
    if (evidence is None or not isinstance(event,EarningsReplayRelease)
            or (event.symbol,event.con_id) != (row.symbol,row.candidate.con_id)
            or type(event.con_id) is not int or not all(isinstance(s,str) and s.strip() for s in
                       (event.event_id,event.source_id,row.price_method,row.fundamental_method))
            or not positive_number(row.candidate.prev_close) or row.candidate.rvol < 1.5
            or not positive_number(quote.ask_size) or not positive_number(quote.bid_size)):
        return None
    released,observed,consensus = map(aware_time,(event.released_at,event.observed_at,event.consensus_observed_at))
    if (None in (released,observed,consensus) or not consensus < released <= observed <= now
            or not all(type(v) in (float,int) and isfinite(v) for v in (event.actual_eps,event.consensus_eps))):
        return None
    # Overnight reports act at the next available regular session even if the
    # exchange closed for a weekend. An old release requires explicit drift data.
    if row.drift_method is None and (released < window.previous_close or
            now > max(released,window.current_open)+timedelta(minutes=POLICY_V2.selection_plan.recency_window_minutes)):
        return None
    if row.drift_method is not None and (released >= window.previous_close or now-released > timedelta(days=95)):
        return None
    intraday = row.price_method in intraday_release.METHODS
    if intraday:
        bars = intraday_release.reaction_bars(row.price_method,row.history.bars,event=event,
            resumption=row.resumption,as_of=now,session_open=window.current_open,session_close=window.current_close)
    elif observed > window.current_open or released >= window.current_open:
        return None
    else:
        bars = contiguous_regular_bars(row.history,window.current_open)
    bars = [b for b in (bars or ()) if b.timestamp >= observed]
    if not bars:
        return None
    trigger_end = fresh_trigger_bar_end(bars[-1],evidence,now)
    if trigger_end is None:
        return None
    fund = _fundamental(row,event,bars[-1].timestamp)
    if not fund:
        return None
    if intraday:
        result = intraday_release.detect(row.price_method,bars,event=event,resumption=row.resumption,
            as_of=now,previous_close=row.candidate.prev_close)
    else:
        result = price_reactions.detect(row.price_method,bars,previous_close=row.candidate.prev_close,
            straddle=row.straddle,event=event,as_of=now)
    if result is None:
        return None
    direction = _side(result.direction)
    if direction is None:
        return None
    reversal = result.family == "SF_EVENT_REVERSAL"
    if (direction == fund) == reversal:
        return None
    if row.drift_method is not None and _drift(row,event,bars[-1].timestamp) != direction:
        return None
    if direction == "LONG":
        if not 0 < result.stop < quote.bid or quote.bid <= result.level:
            return None
        entry = quote.ask
        target = entry+row.target_r*(entry-result.stop)
    else:
        if result.stop <= quote.ask or quote.ask >= result.level:
            return None
        entry = quote.bid
        target = entry-row.target_r*(result.stop-entry)
    if not positive_number(target):
        return None
    deadline = min(window.current_close, now+row.maximum_hold)
    if row.holding_plan is not None:
        deadline = post_earnings_drift.drift_deadline(row.holding_plan,row.drift,row.drift_method,now=now)
        if deadline is None:
            return None
    method = "/".join(x for x in (row.fundamental_method,row.drift_method,row.price_method) if x)
    return TradeIntent(symbol=row.symbol,direction=direction,strategy_name="EventEarningsReactionStrategy",
                       trader_type="EVENT",synthetic=True,confidence=0.,rvol=row.candidate.rvol,
                       pattern_name=method,setup_family_id=result.family,trigger_id=result.trigger,
                       rationale=f"Observed {method} for {event.event_id} on contract {event.con_id}.",
                       stop_loss_price=result.stop,take_profit_price=target,invalidation_level=result.stop,
                       decision_id=f"P11/{event.con_id}/{event.event_id}/{trigger_end.isoformat()}/{method}",
                       setup_metadata={"con_id":event.con_id,"decision_at":now.isoformat(),
                       "window_end":deadline.isoformat(),"earnings_event_id":event.event_id,
                       "earnings_source_id":event.source_id,"released_at_utc":released.isoformat(),
                       "event_observed_at_utc":observed.isoformat(),"price_trigger_level":result.level,
                       "entry_price":entry,"fundamental_method":row.fundamental_method,
                       "price_method":row.price_method,"drift_method":row.drift_method})
