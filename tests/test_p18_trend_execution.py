from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from src.domain.market_snapshot import MarketSnapshot
from src.models.data_models import TradeIntent
from src.strategies.trend_following_classic.trend_replay import open_trend, manage_trend

T = datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
S = timedelta(seconds=1)


def intent():
    return TradeIntent('XYZ','LONG','TrendFollowingClassicStrategy',.6,'Synthetic trend',
                       synthetic=True,stop_loss_price=98,
                       setup_metadata={'con_id':7,'decision_at':T,'atr':2})


def q(i=0, bid=100, ask=100.25, depth=100):
    at = T+i*S
    return MarketSnapshot('XYZ',bid,ask,bid,at,market_timestamp_utc=at,
                          con_id=7,snapshot_complete=True,ask_size=depth,bid_size=depth)


def enter(**kwargs):
    args = dict(intent=intent(), quote=q(), cash=5000, max_risk=20, fee_per_share=.05, as_of=T)
    return open_trend(**(args | kwargs))


def test_stop_gap_partial_and_retry_duplicate():
    p = enter()
    assert p.shares == 8
    first = manage_trend(p,q(1,97,97.3,2),as_of=T+S)
    assert (first.shares,first.exit_reason)==(6,'STOP')
    assert manage_trend(first,q(1,97,97.3,2),as_of=T+S) == first
    done = manage_trend(first,q(2,96,96.2),as_of=T+2*S,add=True)
    assert done.shares==0 and done.cash-5000 == pytest.approx(done.net_realized)
    assert done.net_realized==pytest.approx(-32.8)


def test_pyramids_bounded_and_each_requires_favorable_move():
    p = enter(max_units=3)
    assert p.shares == 2
    steady = manage_trend(p,q(1,101,101.1),as_of=T+S,add=True)
    assert steady.units_entered == 1
    for i, price in [(2,102),(3,104),(4,106)]:
        now = T+i*S
        steady = manage_trend(steady,q(i,price,price+.1),as_of=now,add=True,
                              signal_at=now,trail_stop=price-2)
        assert steady.cash + steady.shares*(steady.stop-steady.fee_per_share) >= steady.starting_cash-steady.max_risk
    assert steady.units_entered == 3 and steady.shares == 6
    done = manage_trend(steady,q(5,105,106),as_of=T+5*S,signal_at=T+5*S,trend_exit=True,add=True)
    assert done.exit_reason == 'TREND_EXIT' and done.net_realized == pytest.approx(done.cash-done.starting_cash)


def test_trailing_ratchet_and_causality():
    p = enter()
    now = T+S
    p = manage_trend(p,q(1,104,104.1),as_of=now,trail_stop=102,signal_at=now+S,trend_exit=True)
    assert p.stop == 98 and p.exit_reason is None
    p = manage_trend(p,q(2,104,104.1),as_of=now+S,trail_stop=102,signal_at=now)
    p = manage_trend(p,q(3,103,103.1),as_of=now+2*S,trail_stop=99,signal_at=now+S)
    assert p.stop == 102
    done = manage_trend(p,q(4,101,102),as_of=now+3*S)
    assert done.exit_reason == 'STOP' and done.shares == 0


@pytest.mark.parametrize('bad',[dict(quote=q(1),as_of=T),dict(as_of=T+6*S),dict(cash=99),
                               dict(atr=0),dict(max_units=5),dict(quote=q(depth=0)),
                               dict(quote=replace(q(),con_id=42)),dict(intent=replace(intent(),synthetic=False)),
                               dict(quote=q(6),as_of=T+6*S)])
def test_bad_entry(bad):
    assert enter(**bad) is None


def test_bad_quote_never_fills_strategy_exit():
    p = enter()
    assert manage_trend(p,replace(q(1),snapshot_complete=False),as_of=T+S,trend_exit=True,signal_at=T) == p


def test_future_or_missing_signal_cannot_pyramid():
    p = enter(max_units=3)
    for signal in (None, T+2*S):
        result = manage_trend(p,q(1,104,104.1),as_of=T+S,add=True,signal_at=signal)
        assert result.units_entered == 1 and result.cash == p.cash


def test_delayed_observation_cannot_be_followed_by_a_backdated_stop():
    seen = manage_trend(enter(), q(1), as_of=T+3*S)
    assert manage_trend(seen, q(2,97,98), as_of=T+2*S) == seen
    assert manage_trend(seen, q(4,97,98), as_of=T+4*S).shares == 0
