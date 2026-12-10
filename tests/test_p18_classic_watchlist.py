"""Normal P18 watchlist to a cash-limited synthetic position and its closing fills."""
from dataclasses import replace
from datetime import timedelta
import json

import pytest

from src.config.runtime_config import RunMode
from src.strategies.trend_following_classic.strategy import ClassicTrendReplayCandidate
from src.strategies.trend_following_classic.trend_replay import manage_trend, open_trend
from src.strategy.strategy_runner import StrategyRunner
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_relative_strength_rotation_replay import rotation


@pytest.fixture
def classic(rotation, monkeypatch):
    template, _, quotes, now = rotation
    configure_measured_replay(
        monkeypatch, 'trend_following_classic',
        MARKET_SESSION_COVERAGE=json.dumps(receipt('2026-10-01', '2026-11-03')),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set(),
    )
    # A rising pole precedes five flat-sided daily bars, then a completed
    # upside breakout. The next session opens and reclaims that daily close.
    shaped = [(9.3,9.32,9.28)] * 11
    shaped += [(p,p+.02,p-.02) for p in (9.3,9.6,9.9,10.3)]
    shaped += [(10.29,10.40,10.18)] * 5 + [(10.55,10.57,10.53)]
    bars = tuple(replace(day, open=p, close=p, high=h, low=l)
                 for day, (p,h,l) in zip(template.daily_history, shaped))
    item = ClassicTrendReplayCandidate(template.candidate, template.history, template.target_r,
                    template.maximum_hold, replace(template.daily_history, bars=bars),
                    'RECTANGLE_CONTINUATION', 'SF_RANGE_EXPANSION')
    return item, replace(quotes[item.symbol], ask_size=10, bid_size=10), now


def run(runner, entry, quote, now, mode=RunMode.SIM):
    return runner.process(strategy_key='trend_following_classic', watchlist=[entry],
                          snapshots={entry.symbol: quote}, mode=mode, session_label='RTH',
                          session_phase='RTH_OPEN', timestamp_utc=now.isoformat())


@pytest.mark.parametrize('family, trigger', [('SF_RANGE_EXPANSION','XL_RANGE_BREAK'),
                                            ('SF_KEY_LEVEL_RECLAIM','XL_MEASURED_MOVE')])
def test_watchlist_trend_then_fill_add_and_exit(classic, family, trigger):
    entry, quote, now = classic
    entry = replace(entry, setup_family=family)
    runner = StrategyRunner()
    idea, = run(runner, entry, quote, now)
    assert (idea.pattern_name, idea.setup_family_id, idea.trigger_id) == ('RECTANGLE_CONTINUATION', family, trigger)
    assert run(runner, entry, quote, now) == []
    def tick(n, bid, depth):
        stamp = now + timedelta(seconds=n)
        return replace(quote, asof_utc=stamp, market_timestamp_utc=stamp, bid=bid, ask=bid+.02,
                       bid_size=depth, ask_size=depth)
    pos = open_trend(idea, tick(0, quote.bid, 10), as_of=now, cash=1000, max_risk=100,
                     fee_per_share=.01, max_units=2)
    assert pos.shares == 10
    stamp = now + timedelta(seconds=1)
    pos = manage_trend(pos, tick(1,quote.ask+pos.atr,10), as_of=stamp, add=True, signal_at=stamp)
    assert (pos.units_entered, pos.shares) == (2,20)
    partial = manage_trend(pos,tick(2,pos.stop-.01,3),as_of=now+timedelta(seconds=2))
    assert partial.shares == 17 and partial.exit_reason == 'STOP'
    settled = manage_trend(partial,tick(3,pos.stop-.03,20),as_of=now+timedelta(seconds=3))
    assert settled.shares == 0 and settled.cash-1000 == pytest.approx(settled.net_realized)


@pytest.mark.parametrize('fault',['future','wrong_contract','no_depth','unconfirmed','missing_day','PAPER','READ_ONLY','LIVE'])
def test_unqualified_evidence_cannot_enter(classic, fault):
    entry, quote, now = classic
    daily = entry.daily_history
    if fault == 'future':
        daily = replace(daily, completed_at_utc=(now+timedelta(minutes=1)).isoformat())
    elif fault == 'wrong_contract':
        quote = replace(quote, con_id=43)
    elif fault == 'no_depth':
        quote = replace(quote, ask_size=0)
    elif fault == 'unconfirmed':
        daily = replace(daily, bars=(*daily.bars[:-1], replace(daily[-1], low=10.05, close=10.15)))
    elif fault == 'missing_day':
        daily = replace(daily, bars=daily.bars[1:])
    mode = RunMode[fault] if fault in {'PAPER','READ_ONLY','LIVE'} else RunMode.SIM
    assert run(StrategyRunner(), replace(entry, daily_history=daily), quote, now, mode) == []


def test_gap_below_completed_daily_structure_vetoes_opening_range_break(classic):
    entry, quote, now = classic
    gap = 3.0
    bars = tuple(replace(b, open=b.open-gap, high=b.high-gap, low=b.low-gap, close=b.close-gap)
                 for b in entry.history)
    broken = replace(entry, history=replace(entry.history, bars=bars))
    fallen = replace(quote, last=quote.last-gap, bid=quote.bid-gap, ask=quote.ask-gap)
    assert bars[-1].range > bars[-2].range and bars[-1].close > bars[-2].high
    assert fallen.bid < entry.daily_history[-1].low
    assert run(StrategyRunner(), broken, fallen, now) == []
