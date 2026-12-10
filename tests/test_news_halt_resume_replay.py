"""The news halt replay needs observed trade resumption and measured post-resume price formation."""
from dataclasses import replace
from datetime import timedelta

from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_news_shock_continuation.strategy import HaltResumeReplayReceipt, NewsHaltResumeReplayCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_news_shock_replay import (
    STRATEGY_KEY, _process, news_rectangle, measured_opening, measured_local_coil,
    local_rectangle_expansion, expansion_evidence, forbid_broker,
)


def test_halt_resume_requires_actual_trading_and_qualified_post_resume_break(news_rectangle):
    replay, quote, now = news_rectangle
    pre, *post = replay.history.bars
    delay = timedelta(minutes=3)
    halted = pre.timestamp + timedelta(minutes=1)
    resumed = halted + delay
    receipt = HaltResumeReplayReceipt(replay.news_identity, replay.news.evidence_id, "exchange-replay-fixture",
                                      "TRADING_RESUMED", halted, resumed, resumed + timedelta(seconds=1))
    bars = (pre, *(replace(bar, timestamp=bar.timestamp + delay) for bar in post))
    now += delay
    history = replace(replay.history, bars=bars, completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    quote = replace(quote, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    entry = NewsHaltResumeReplayCandidate(replay.candidate, history, replay.target_r, replay.maximum_hold,
                                          replay.news, replay.news_identity, replay.score_assessed_at, receipt)
    for fault in (
        replace(receipt, status="QUOTES_RESUMED"),
        replace(receipt, identity=replace(receipt.identity, con_id=receipt.identity.con_id + 1)),
        replace(receipt, news_evidence_id="unrelated"),
        replace(receipt, observed_at=now),
        replace(receipt, halted_at=halted + timedelta(seconds=1)),
    ):
        assert not _process(StrategyRunner(), replace(entry, halt=fault), quote, now)
    phantom = replace(pre, timestamp=halted)
    assert not _process(StrategyRunner(), replace(entry, history=replace(history, bars=(pre, phantom, *bars[1:]))),
                        quote, now)
    assert not _process(StrategyRunner(), replace(entry, history=replace(history, bars=bars[:1]+bars[2:])), quote, now)
    intent, = _process(StrategyRunner(), entry, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == ("SF_HALT_RESUME", "XL_RANGE_BREAK")
    assert intent.setup_metadata["resumed_at_utc"] == resumed.isoformat()
    entered = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {quote.symbol: quote}, {intent.decision_id: 2})
    bar = Candle(10.53, 10.56, 10.39, 10.42, 1000, now + timedelta(minutes=1))
    exited = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(entry.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entered, exited), requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_NEWS_RANGE_FAILURE"
