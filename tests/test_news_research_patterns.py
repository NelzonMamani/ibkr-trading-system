from dataclasses import replace
from datetime import timedelta

import pytest

from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayExitBar
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_news_shock_continuation.strategy import NewsPatternReplayCandidate
from src.strategy.strategy_runner import StrategyRunner
from test_news_shock_replay import STRATEGY_KEY, _process, news_rectangle
from test_opening_drive_strategy_modes import measured_opening
from test_sim_market_replay import forbid_broker
from test_volatility_contraction_replay import measured_bull_flag, measured_coil, measured_tight_flag
from test_volatility_expansion_coil_replay import measured_local_coil
from test_volatility_expansion_range_replay import local_rectangle_expansion
from test_volatility_expansion_replay import expansion_evidence


@pytest.mark.parametrize("variant", ["P12-S01", "P12-S03", "P12-S04", "P12-S05"])
def test_distinct_news_structure_and_partial_fill_lifecycle(variant, news_rectangle, measured_bull_flag, monkeypatch):
    from test_opening_drive_strategy_modes import configure_measured_replay
    configure_measured_replay(monkeypatch, STRATEGY_KEY)
    template, quote, _ = news_rectangle
    start = template.history.bars[0].timestamp
    if variant == "P12-S03":
        bars = list(template.history.bars)
        bars.extend([
            Candle(10.51, 10.55, 10.44, 10.48, 700, start + timedelta(minutes=len(bars))),
            Candle(10.51, 10.67, 10.49, 10.65, 1500, start + timedelta(minutes=len(bars) + 1)),
        ])
        invalid = replace(bars[-2], low=10.30)
    elif variant == "P12-S04":
        bars = list(measured_bull_flag[0].history.bars)
        invalid = replace(bars[-2], high=12.0)
    else:
        rows = [(10., 10.42, 9.99, 10.40, 1000), (10.40, 10.43, 10.25, 10.32, 500),
                (10.32, 10.61, 10.30, 10.60, 1700)]
        if variant == "P12-S05":
            rows = [(10.20, 10.42, 10.19, 10.40, 1100), (10.40, 10.46, 10.39, 10.44, 600),
                    (10.44, 10.72, 10.42, 10.70, 1250)]
        bars = [Candle(*row, start + timedelta(minutes=i)) for i, row in enumerate(rows)]
        invalid = replace(bars[-2], volume=bars[-3].volume + 1)
    now = bars[-1].timestamp + timedelta(minutes=1, seconds=2)
    last = bars[-1].close
    quote = replace(quote, last=last, bid=last-.01, ask=last+.01, asof_utc=now,
                    market_timestamp_utc=now-timedelta(seconds=1))
    history = replace(template.history, bars=tuple(bars), completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now-timedelta(seconds=1)).isoformat())
    published = start - timedelta(seconds=10)
    event = replace(template.news, published_at=published, first_seen_at=published+timedelta(seconds=1),
                    fetched_at=published+timedelta(seconds=2))
    entry = NewsPatternReplayCandidate(template.candidate, history, template.target_r, template.maximum_hold,
                                       event, template.news_identity, published+timedelta(seconds=3), variant)
    runner = StrategyRunner()
    invalid_bars = (*bars[:-2], invalid, bars[-1])
    assert not _process(runner, replace(entry, history=replace(history, bars=invalid_bars)), quote, now)
    assert not _process(runner, replace(entry, score_assessed_at=bars[-1].timestamp), quote, now)
    intent, = _process(runner, entry, quote, now)
    assert intent.setup_metadata["research_setup_id"] == variant
    assert intent.stop_loss_price < intent.setup_metadata["range_high"] < intent.entry_price
    first = SimMarketCycle(now, "RTH", "RTH_OPEN", (entry,), {entry.symbol: quote}, {intent.decision_id: 2})
    stop = intent.stop_loss_price
    bar = Candle(last, last+.01, stop-.01, stop, 1000, now+timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp+timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(entry.candidate.con_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(first, exit_cycle),
                                                 requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_RANGE_LOW_STOP"
