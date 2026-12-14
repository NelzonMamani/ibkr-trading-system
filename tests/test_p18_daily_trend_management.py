from dataclasses import replace
from datetime import timedelta

import pytest

from src.models.data_models import TradeIntent
from src.strategies.trend_following_classic.trend_replay import open_trend, manage_daily_trend
from test_relative_strength_rotation_replay import rotation
from test_opening_drive_strategy_modes import measured_opening


def example(rotation, method):
    replay, _, quotes, now = rotation
    daily = replay.daily_history
    bar = daily[-1]
    prior = bar.timestamp-timedelta(days=1, hours=2)
    quote = replace(quotes[replay.symbol],bid=10.,ask=10.02,bid_size=10,ask_size=10,
                    asof_utc=prior,market_timestamp_utc=prior)
    buy = TradeIntent(quote.symbol,'LONG','TrendFollowingClassicStrategy',.5,'Trend',
                      synthetic=True,stop_loss_price=6,setup_metadata=dict(
                          decision_at=prior,con_id=quote.con_id,atr=.4,method=method))
    position = open_trend(buy,quote,cash=1000,max_risk=20,fee_per_share=0.,as_of=prior)
    incoming = replace(quote,asof_utc=now,market_timestamp_utc=now,bid=11.,ask=11.01)
    return position,incoming,daily,now


def test_s1_uses_completed_ten_session_channel_s2_uses_twenty(rotation):
    for method, period in [('TURTLE_S1_20',10),('TURTLE_S1_FAILSAFE_55',10),('TURTLE_S2_55',20)]:
        position,quote,daily,now = example(rotation,method)
        managed = manage_daily_trend(position,quote,daily,as_of=now)
        assert managed.stop == min(b.low for b in daily[-period:])
        assert managed.shares == position.shares


def test_sell_after_confirmed_channel_penetration_at_next_executable_bid(rotation):
    p,quote,daily,now = example(rotation,"TURTLE_S1_20")
    low = min(b.low for b in daily[-11:-1])-.01
    daily = replace(daily,bars=(*daily[:-1],replace(daily[-1],low=low)))
    closed = manage_daily_trend(p,quote,daily,as_of=now)
    assert closed.shares == 0 and closed.exit_reason == "TREND_EXIT"
    assert closed.cash-p.starting_cash == pytest.approx(closed.net_realized)


def test_unconfirmed_foreign_or_future_history_cannot_tighten_stop(rotation):
    p,quote,daily,now = example(rotation,"PRICE_SMA")
    for bad in [replace(daily,end_received=False),replace(daily,completed_at_utc=(now+timedelta(days=1)).isoformat()),
                replace(daily,contract_identity=replace(daily.contract_identity,con_id=9182))]:
        assert manage_daily_trend(p,quote,bad,as_of=now).stop == p.stop
    updated = manage_daily_trend(p,quote,daily,as_of=now)
    assert p.stop < updated.stop < quote.bid
