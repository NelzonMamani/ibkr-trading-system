from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from src.config.runtime_config import RunMode
from src.risk.risk_engine import RiskEngine
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.range_bound_fade.strategy import RangeBoundVwapReclaimReplayCandidate
from test_opening_drive_strategy_modes import measured_opening
from test_range_bound_fade_replay import _dispatch, measured_fade


@pytest.fixture
def measured_vwap_fade(measured_fade):
    ordinary, _, quote, now = measured_fade
    reclaimed = replace(ordinary.history.bars[-1], high=10.34, close=10.32, volume=1800)
    history = replace(ordinary.history, bars=(*ordinary.history.bars[:-1], reclaimed))
    quote = replace(quote, last=10.32, bid=10.31, ask=10.33)
    candidate = RangeBoundVwapReclaimReplayCandidate(
        ordinary.candidate, history, .15, ordinary.maximum_hold, ordinary.baseline_bars,
    )
    return candidate, quote, now


def test_range_fade_vwap_reclaim_keeps_the_existing_midpoint_and_stop(measured_fade, measured_vwap_fade):
    ordinary, _, low_quote, _ = measured_fade
    replay, quote, now = measured_vwap_fade
    ordinary_intent, = _dispatch(StrategyRunner(), ordinary, low_quote, now)
    assert ordinary_intent.trigger_id == "XL_LIQUIDITY_SWEEP_RECLAIM"
    assert not _dispatch(StrategyRunner(), replace(replay, history=ordinary.history), low_quote, now)

    runner = StrategyRunner()
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.setup_family_id == "SF_KEY_LEVEL_RECLAIM" and intent.trigger_id == "XL_VWAP_RECLAIM"
    assert intent.setup_metadata["range_lower"] < intent.setup_metadata["vwap"] < quote.bid
    assert intent.stop_loss_price == intent.invalidation_level == 9.90
    assert intent.take_profit_price == pytest.approx(10.40)
    assert RiskEngine().assess_simulated_trade_intent(intent, assessed_at=now).qualified

    bar = Candle(10.33, 10.43, 10.32, 10.41, 900, now + timedelta(minutes=1))
    closed_at = bar.timestamp + timedelta(minutes=1)
    assert runner.strategies[0].replay_exit_reason(
        intent, bar=bar, assessed_at=closed_at, filled_at=now,
    ) == "REPLAY_TARGET"


@pytest.mark.parametrize("fault", ["no_excursion", "weak_volume", "vwap_not_reclaimed",
                                  "target_spent", "foreign_quote", "before_close"])
def test_range_fade_vwap_refuses_missing_setup_evidence(measured_vwap_fade, fault):
    replay, quote, now = measured_vwap_fade
    bars = list(replay.history.bars)
    if fault == "no_excursion":
        bars[-2] = replace(bars[-2], close=10.03)
    elif fault == "weak_volume":
        bars[-1] = replace(bars[-1], volume=900)
    elif fault == "vwap_not_reclaimed":
        bars[-1] = replace(bars[-1], close=10.20)
    elif fault == "target_spent":
        quote = replace(quote, last=10.40, bid=10.39, ask=10.40)
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=replay.candidate.con_id + 1)
    else:
        quote = replace(quote, market_timestamp_utc=bars[-1].timestamp + timedelta(seconds=59))
    replay = replace(replay, history=replace(replay.history, bars=tuple(bars)))
    assert not _dispatch(StrategyRunner(), replay, quote, now)


@pytest.mark.parametrize("fault", ["duck_row", "oversized_reference", "duck_history_identity", "partial_history"])
def test_range_fade_vwap_refuses_bad_receipts_without_losing_the_next_row(measured_vwap_fade, fault):
    replay, quote, now = measured_vwap_fade
    if fault == "duck_row":
        invalid = replace(replay, candidate=SimpleNamespace(symbol=replay.symbol))
    elif fault == "oversized_reference":
        invalid = replace(replay, candidate=replace(replay.candidate, reference_price=10**400))
    elif fault == "duck_history_identity":
        identity = SimpleNamespace(**vars(replay.history.contract_identity))
        invalid = replace(replay, history=replace(replay.history, contract_identity=identity,
                                                  dispatched_contract_identity=identity))
    else:
        invalid = replace(replay, history=replace(replay.history, partial_count=2))
    runner = StrategyRunner()

    assert _dispatch(runner, invalid, quote, now) == []
    intent, = _dispatch(runner, replay, quote, now)
    assert intent.trigger_id == "XL_VWAP_RECLAIM" and intent.take_profit_price == pytest.approx(10.40)


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_range_fade_vwap_is_sim_only(measured_vwap_fade, mode):
    replay, quote, now = measured_vwap_fade
    assert not _dispatch(StrategyRunner(), replay, quote, now, mode=mode)
