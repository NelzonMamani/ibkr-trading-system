from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from src.strategies.volatility_carry_risk_premium.hedged_carry import (
    StraddleMark, event_straddle_edge, replay_hedged_straddle,
)

T = datetime(2026, 12, 10, 15, tzinfo=timezone.utc)
ENTRY = StraddleMark("XYZ", T + timedelta(days=1), 100, 100, T,
                     99.9, 100.1, 2, 2.1, 2, 2.1, .6, -.4)
EXIT = replace(ENTRY, observed=T + timedelta(minutes=5), stock_bid=100.9,
               stock_ask=101.1, call_ask=2.3, put_bid=1.3, put_ask=1.4)


def replay(marks):
    return replay_hedged_straddle(marks, fee_per_contract=.5, fee_per_share=.01)


def test_separate_legs_costs_and_prior_delta():
    outcome = replay([ENTRY, EXIT])
    assert outcome.stock_pnl == pytest.approx(16)
    assert outcome.option_pnl == pytest.approx(30)
    assert outcome.share_turnover == 40
    assert outcome.net_pnl == pytest.approx(43.6)
    assert replay([ENTRY, replace(EXIT, call_delta=.99)]) == outcome


def test_rebalance_can_reverse_direction():
    mid = replace(EXIT, observed=T+timedelta(minutes=1), call_delta=.25, put_delta=-.75)
    assert replay([ENTRY, mid, EXIT]).share_turnover == 140


@pytest.mark.parametrize("bad", [replace(EXIT, underlying="ABC"), replace(EXIT, stock_bid=110),
                                replace(EXIT, observed=T), replace(EXIT, put_delta=float("nan")),
                                replace(EXIT, observed=T+timedelta(days=1))])
def test_bad_marks_rejected(bad):
    with pytest.raises(ValueError):
        replay([ENTRY, bad])


def event(**kwargs):
    args = dict(decision_at=T, calendar_known_at=T, event_at=T+timedelta(hours=2),
                forecast_known_at=T, forecast_expiry_absolute_move=3, costs_per_share=.1)
    args.update(kwargs)
    return event_straddle_edge(ENTRY, **args)


def test_event_edge_can_have_either_sign():
    assert event() == pytest.approx(.9)
    assert event(forecast_expiry_absolute_move=5) < 0


@pytest.mark.parametrize("kwargs", [dict(forecast_known_at=T+timedelta(seconds=1)),
                                    dict(event_at=ENTRY.expiry), dict(calendar_known_at=ENTRY.expiry)])
def test_event_lookahead_rejected(kwargs):
    with pytest.raises(ValueError):
        event(**kwargs)
