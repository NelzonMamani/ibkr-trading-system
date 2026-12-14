from dataclasses import replace
from datetime import timedelta
import pytest

from src.strategy.strategy_runner import StrategyRunner
from src.strategies.event_earnings_reaction.earnings_execution import EarningsStore
from src.strategies.support_resistance_channel.channel_execution import BorrowLocate, ChannelStore
from test_support_resistance_replay import measured_channel, measured_opening, _dispatch


@pytest.fixture
def channel_order(measured_channel):
    replay, _, quote, now = measured_channel
    intent, = _dispatch(StrategyRunner(), replay, quote, now)
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now, ask_size=10, bid_size=10)
    return intent, quote, now


def mark(quote, when, price, depth=10):
    return replace(quote, asof_utc=when, market_timestamp_utc=when, bid=price,
                   last=price, ask=price + .01, bid_size=depth, ask_size=depth)


def enter(store, idea, quote, now, **kwargs):
    return store.enter(idea, quote, as_of=now, max_risk=20, fee_per_share=.01, **kwargs)


def test_runner_to_partial_target_trail_and_gap_stop_after_restart(channel_order, tmp_path):
    idea, q, t = channel_order
    path = tmp_path / 'ledger'
    store = ChannelStore(path, cash=10000)
    assert enter(store, idea, q, t) == 10
    assert enter(store, idea, q, t) == 0
    for i, (price, available, filled) in enumerate(
            [(10.86, 2, 2), (10.85, 10, 3), (10.90, 10, 0), (10.88, 10, 0),
             (10.91, 10, 0), (10.70, 2, 2), (10.80, 10, 3)], 1):
        now = t + timedelta(seconds=i)
        store = ChannelStore(path, cash=10000)
        assert store.review(q.con_id, mark(q, now, price, available), as_of=now) == filled
        assert store.review(q.con_id, mark(q, now, price, available), as_of=now) == 0
    assert [f['qty'] for f in store.book()['fills']] == [10, -2, -3, -2, -3]
    assert not store.book()['positions']
    assert store.book()['unsettled'] > 0
    with pytest.raises(ValueError, match='another strategy'):
        EarningsStore(path, cash=10000)


def test_failed_channel_trim_once_then_clock_exits_remainder(channel_order, tmp_path):
    idea, q, t = channel_order
    idea = replace(idea, setup_metadata={**idea.setup_metadata, 'channel_failure_level':10.48})
    store = ChannelStore(tmp_path/'book', cash=10000)
    assert enter(store, idea, q, t) == 10
    for i, filled in [(1, 5), (2, 0), (250, 5)]:
        now = t + timedelta(seconds=i)
        assert store.review(q.con_id, mark(q, now, 10.46), as_of=now) == filled
    assert not store.book()['positions']


def test_short_requires_borrow_and_gap_stop_owns_only_located_shares(channel_order, tmp_path):
    idea, q, t = channel_order
    short = replace(idea, direction='SHORT', stop_loss_price=11, take_profit_price=9.5,
                    setup_metadata={**idea.setup_metadata, 'channel_branch':'SHORT_FAILED_BREAKOUT'})
    store = ChannelStore(tmp_path/'book', cash=10000)
    assert enter(store, short, q, t) == 0
    locate = BorrowLocate(q.con_id, q.symbol, t, t+timedelta(days=1), 6, .05, 'SIM')
    assert enter(store, short, q, t, locate=locate) == 6
    now = t+timedelta(seconds=30)
    assert store.review(q.con_id, mark(q, now, 11.5), as_of=now) == 6
    assert store.book()['fills'][-1]['borrow'] > 0

def test_quote_must_still_pay_for_round_trip_risk(channel_order, tmp_path):
    idea, q, t = channel_order
    store = ChannelStore(tmp_path/'book', cash=10000)
    assert enter(store, idea, mark(q, t, idea.take_profit_price - .03), t) == 0
    assert not store.book()['fills']


@pytest.mark.parametrize('side', ['LONG','SHORT'])
def test_funded_research_rail_signal_through_time_exit(tmp_path, measured_channel, side):
    from test_p10_failed_rail_runner import failed_reach_case
    row, q, t = failed_reach_case(measured_channel, side)
    idea, = _dispatch(StrategyRunner(), row, q, t)
    store = ChannelStore(tmp_path/'book', cash=10000)
    q = replace(q,asof_utc=t,market_timestamp_utc=t,ask_size=10,bid_size=10)
    options = dict(max_risk=50, fee_per_share=0, as_of=t)
    if side == 'SHORT':
        assert store.enter(idea,q,**options) == 0
        options['locate'] = BorrowLocate(q.con_id,q.symbol,t,t+timedelta(days=1),10,.05,'SIM')
    assert store.enter(idea,q,**options) == 10
    late = t + row.maximum_hold + timedelta(seconds=1)
    q = replace(q,asof_utc=late,market_timestamp_utc=late)
    assert store.review(q.con_id,q,as_of=late) == 10
    assert not store.book()['positions']


def test_p10_cannot_adopt_existing_p11_campaign_even_before_owner_migration(channel_order, tmp_path):
    import sqlite3
    from test_p11_earnings_execution import buy

    path = tmp_path / 'old'
    earnings = EarningsStore(path,cash=10000)
    assert buy(earnings) == 8
    before = earnings.book()
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE replay_owner')
    with pytest.raises(ValueError,match='another strategy'):
        ChannelStore(path,cash=10000)
    assert EarningsStore(path,cash=10000).book() == before
    with pytest.raises(ValueError,match='another strategy'):
        ChannelStore(path,cash=10000)
