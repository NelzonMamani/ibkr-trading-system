from dataclasses import replace
from datetime import timedelta

import pytest

from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.common.intraday_replay import opening_replay_window
from src.strategies.event_news_shock_continuation.strategy import NewsPremarketHighReplayCandidate
from test_news_shock_replay import STRATEGY_KEY, _process, news_rectangle
from test_opening_drive_strategy_modes import measured_opening
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_range_replay import local_rectangle_expansion
from test_volatility_expansion_replay import expansion_evidence


@pytest.fixture
def news_premarket(news_rectangle):
    replay, quote, now = news_rectangle
    window = opening_replay_window(now, "RTH")
    minute = timedelta(minutes=1)
    opened = window.current_open
    pub = opened - 30 * minute
    news = replace(replay.news, published_at=pub, first_seen_at=pub, fetched_at=pub)
    pre_bars = tuple(Candle(10.3, 10.49 if i == 328 else 10.4, 10.20, 10.35, 1000,
                            opened - (330-i)*minute) for i in range(330))
    prev = window.previous_close
    def receipt(bars, completed, rth, offset):
        return replace(replay.history, bars=bars, request_id=replay.history.request_id + offset,
                       request_spec=replace(replay.history.request_spec, use_rth=rth),
                       request_dispatched_at_utc=completed.isoformat(), completed_at_utc=completed.isoformat())
    pre = receipt(pre_bars, opened, 0, 1)
    prior = receipt((Candle(10.0, 10.1, 9.9, 10., 850, prev-minute),), prev, 1, 2)
    bars = (replace(replay.history[0], high=10.44), *replay.history.bars[1:])
    history = replace(replay.history, bars=bars)
    return NewsPremarketHighReplayCandidate(replay.candidate, history, replay.target_r, replay.maximum_hold,
                                            news, replay.news_identity, pub, pre, prior), quote, now


def test_premarket_level_break_partial_fill_and_exit(news_premarket):
    replay, quote, now = news_premarket
    intent, = _process(StrategyRunner(), replay, quote, now)
    assert intent.setup_metadata["premarket_high"] == 10.49
    assert intent.setup_metadata["research_variant_id"] == "PREMARKET_HIGH_BREAK"
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.50, 10.54, 10.42, 10.43, 1500, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entry, exit_cycle),
                                                 requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"


@pytest.mark.parametrize("fault", ["gap", "pre_missing", "foreign", "too_late", "level_uncrossed", "prior_close",
                                   "wrong_session", "same_request", "duplicate_break", "pre_news_peak"])
def test_premarket_evidence_veto(news_premarket, fault):
    replay, quote, now = news_premarket
    pre, prior = replay.premarket_history, replay.prior_close_history
    if fault == "gap":
        replay = replace(replay, history=replace(replay.history,
            bars=(replace(replay.history[0], low=9.95, open=10.), *replay.history.bars[1:])))
    elif fault == "pre_missing":
        pre = replace(pre, bars=pre.bars[1:])
    elif fault == "foreign":
        pre = replace(pre, contract_identity=replace(pre.contract_identity, con_id=879))
    elif fault == "too_late":
        pre = replace(pre, completed_at_utc=now.isoformat())
    elif fault == "level_uncrossed":
        pre = replace(pre, bars=(*pre.bars[:-1], replace(pre[-1], high=11)))
    elif fault == "prior_close":
        prior = replace(prior, bars=(replace(prior[0], close=9.99),))
    elif fault == "wrong_session":
        pre = replace(pre, request_spec=replace(pre.request_spec, use_rth=1))
    elif fault == "same_request":
        pre = replace(pre, request_id=replay.history.request_id)
    elif fault == "duplicate_break":
        replay = replace(replay, history=replace(replay.history,
            bars=(replace(replay.history[0], high=10.5), *replay.history.bars[1:])))
    else:
        pre = replace(pre, bars=(replace(pre[0], high=10.50), *pre.bars[1:]))
    assert _process(StrategyRunner(), replace(replay, premarket_history=pre, prior_close_history=prior), quote, now) == []
