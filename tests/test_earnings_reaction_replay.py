from dataclasses import replace
from datetime import timedelta

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.event_earnings_reaction.strategy import (
    EarningsGapBaseReplayCandidate,
    EarningsOpeningRangeRetestReplayCandidate, EarningsReactionReplayCandidate, EarningsReplayRelease,
)
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "event_earnings_reaction"


@pytest.fixture
def earnings_opening(measured_opening, monkeypatch):
    opening, quote, assessed_at = measured_opening
    configure_measured_replay(monkeypatch, STRATEGY_KEY)
    row = replace(opening.candidate, prev_close=10.00)
    market_open = opening.history.bars[0].timestamp
    release = EarningsReplayRelease(
        symbol=row.symbol, con_id=row.con_id, event_id="earnings-1", source_id="fixture-release",
        released_at=market_open - timedelta(minutes=45), observed_at=market_open - timedelta(minutes=44),
        consensus_observed_at=market_open - timedelta(hours=3), actual_eps=1.05, consensus_eps=1.00,
    )
    return EarningsReactionReplayCandidate(row, opening.history, opening.target_r,
                                          opening.maximum_hold, release), quote, assessed_at


def _process(runner, replay, quote, now, *, mode=RunMode.SIM, watchlist=None):
    return runner.process(
        strategy_key=STRATEGY_KEY, watchlist=watchlist if watchlist is not None else [replay],
        snapshots={replay.symbol: quote}, mode=mode, session_label="RTH", session_phase="RTH_OPEN",
        timestamp_utc=now.isoformat(),
    )


@pytest.mark.parametrize("event_change", [
    {"symbol": "FOREIGN"}, {"con_id": 43}, {"source_id": ""}, {"event_id": " "},
    {"actual_eps": 1.049}, {"consensus_eps": 0.0}, {"actual_eps": True},
])
def test_measured_earnings_requires_exact_qualified_event(earnings_opening, event_change):
    replay, quote, now = earnings_opening
    bad = replace(replay, release=replace(replay.release, **event_change))
    legacy = {"symbol": "DECOY", "earnings_surprise": 0.25, "gap_pct": 5, "rvol": 3}
    assert _process(StrategyRunner(), bad, quote, now, watchlist=[bad, legacy]) == []


@pytest.mark.parametrize("fault", ["late_receipt", "pre_release_clock", "revised_consensus", "old_release", "naive"])
def test_event_times_must_be_point_in_time(earnings_opening, fault):
    replay, quote, now = earnings_opening
    market_open = replay.history.bars[0].timestamp
    event = replay.release
    updates = {
        "late_receipt": {"observed_at": market_open + timedelta(seconds=1)},
        "pre_release_clock": {"observed_at": event.released_at - timedelta(seconds=1)},
        "revised_consensus": {"consensus_observed_at": event.released_at + timedelta(seconds=1)},
        "old_release": {"released_at": now - timedelta(hours=4),
                        "consensus_observed_at": now - timedelta(hours=5)},
        "naive": {"observed_at": event.observed_at.replace(tzinfo=None)},
    }
    bad = replace(replay, release=replace(event, **updates[fault]))
    assert _process(StrategyRunner(), bad, quote, now) == []


@pytest.mark.parametrize("fault", ["weak_gap", "weak_participation", "foreign_quote", "no_breakout", "range_low_lost"])
def test_qualified_event_still_requires_measured_opening_break(earnings_opening, fault):
    replay, quote, now = earnings_opening
    if fault == "weak_gap":
        replay = replace(replay, candidate=replace(replay.candidate, prev_close=10.01))
    elif fault == "weak_participation":
        replay = replace(replay, candidate=replace(replay.candidate, rvol=1.49))
    elif fault == "foreign_quote":
        quote = replace(quote, con_id=43)
    else:
        last = replay.history.bars[-1]
        changed = replace(last, close=10.30) if fault == "no_breakout" else replace(last, low=10.10)
        replay = replace(replay, history=replace(replay.history, bars=(*replay.history.bars[:-1], changed)))
    assert _process(StrategyRunner(), replay, quote, now) == []


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_earnings_replay_stays_in_sim(earnings_opening, mode):
    replay, quote, now = earnings_opening
    assert _process(StrategyRunner(), replay, quote, now, mode=mode) == []


def test_earnings_break_runs_through_later_fill_protection_and_exit(earnings_opening):
    replay, quote, now = earnings_opening
    runner = StrategyRunner()
    intent, = _process(runner, replay, quote, now)
    assert intent.synthetic and intent.setup_family_id == "SF_EARNINGS_REACTION"
    assert intent.trigger_id == "XL_ORB_BREAK" and intent.decision_id.startswith("P11:42:")
    assert intent.setup_metadata["earnings_event_id"] == replay.release.event_id
    assert intent.setup_metadata["opening_gap_pct"] == 2.0
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert _process(runner, replay, quote, now) == []
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote})
    filled_at = now + timedelta(minutes=1)
    filled = SimMarketCycle(filled_at, "RTH", "RTH_OPEN", later_entry_fills={
        intent.decision_id: SimReplayEntryFill(replay.candidate.con_id, 2, quote.ask),
    })
    bar = Candle(10.40, 10.43, 10.25, 10.28, 1400, filled_at + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(replay.candidate.con_id, bar),
    })

    def run(*cycles):
        trade, = ReplayEngine().replay_market_cycles(
            strategy_key=STRATEGY_KEY, cycles=cycles, requested_quantity=4,
        )
        return trade

    pending = run(entry)
    assert pending.state == PositionState.PENDING_ENTRY and pending.working_protection == 0
    protected = run(entry, filled)
    assert protected.state == PositionState.PARTIALLY_FILLED
    assert protected.entry_filled == protected.working_protection == 2
    closed = run(entry, filled, exit_cycle)
    assert closed.state == PositionState.CLOSED and closed.working_protection == closed.remaining == 0
    assert closed.exit_reason == "REPLAY_RANGE_FAILURE"


@pytest.fixture
def earnings_retest(earnings_opening):
    replay, quote, initial_time = earnings_opening
    now = initial_time + timedelta(minutes=1)
    retest_start = replay.history.bars[-1].timestamp + timedelta(minutes=1)
    retest = Candle(10.38, 10.44, 10.29, 10.41, 1400, retest_start)
    history = replace(replay.history, bars=(*replay.history.bars, retest),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    entry = EarningsOpeningRangeRetestReplayCandidate(
        replay.candidate, history, replay.target_r, replay.maximum_hold, replay.release,
    )
    quote = replace(quote, last=10.41, bid=10.40, ask=10.42, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return entry, quote, now


def test_earnings_opening_retest_waits_then_replays_later_owned_fill_and_exit(earnings_retest, earnings_opening):
    retest, quote, now = earnings_retest
    initial, early_quote, early_time = earnings_opening
    runner = StrategyRunner()
    assert not _process(runner, replace(retest, history=initial.history), early_quote, early_time)
    intent, = _process(runner, retest, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_EARNINGS_REACTION", "XL_ORB_RETEST")
    assert intent.setup_metadata["earnings_event_id"] == retest.release.event_id
    assert intent.setup_metadata["breakout_completed_at_utc"] < intent.setup_metadata["trigger_completed_at_utc"]
    assert intent.stop_loss_price == intent.invalidation_level == 10.10
    assert not _process(runner, retest, quote, now)

    decision_id = intent.decision_id
    contract_id = retest.candidate.con_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (retest,), {quote.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        decision_id: SimReplayEntryFill(contract_id, 2, quote.ask),
    })
    bar = Candle(10.40, 10.43, 10.25, 10.28, 1400, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        decision_id: SimReplayExitBar(contract_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key=STRATEGY_KEY, cycles=(entry, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_RANGE_FAILURE"


@pytest.mark.parametrize("changes", [
    {"low": 10.31},  # Continuation without a retest of range resistance.
    {"low": 10.10},  # A break of the original range low.
    {"close": 10.30},
    {"volume": 1000},
])
def test_earnings_opening_retest_refuses_unqualified_retest_bars(earnings_retest, changes):
    valid, quote, now = earnings_retest
    retest = replace(valid.history.bars[-1], **changes)
    malformed = replace(valid, history=replace(valid.history, bars=(*valid.history.bars[:-1], retest)))
    runner = StrategyRunner()
    assert not _process(runner, malformed, quote, now)
    assert len(_process(runner, valid, quote, now)) == 1


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_earnings_opening_retest_is_sim_only(earnings_retest, mode):
    retest, quote, now = earnings_retest
    assert not _process(StrategyRunner(), retest, quote, now, mode=mode)


@pytest.fixture
def earnings_gap_base(earnings_opening):
    replay, quote, _ = earnings_opening
    start = replay.history.bars[-1].timestamp + timedelta(minutes=1)
    consolidation = tuple(
        Candle(10.42, 10.50 - (index % 2) * 0.01, 10.35 + (index % 2) * 0.01, 10.44, 1000,
               start + timedelta(minutes=index))
        for index in range(6)
    )
    breakout = Candle(10.46, 10.56, 10.43, 10.54, 1800, start + timedelta(minutes=6))
    now = breakout.timestamp + timedelta(minutes=1, seconds=2)
    history = replace(replay.history, bars=(*replay.history.bars, *consolidation, breakout),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat(),
                      completed_at_utc=now.isoformat())
    candidate = EarningsGapBaseReplayCandidate(
        replay.candidate, history, replay.target_r, replay.maximum_hold, replay.release,
    )
    quote = replace(quote, last=10.54, bid=10.53, ask=10.55, asof_utc=now,
                    market_timestamp_utc=now - timedelta(seconds=1))
    return candidate, quote, now


def test_earnings_gap_base_uses_the_later_base_levels_for_owned_fill_and_exit(earnings_gap_base, earnings_opening):
    candidate, quote, now = earnings_gap_base
    opening, early_quote, early_time = earnings_opening
    runner = StrategyRunner()
    assert not _process(runner, replace(candidate, history=opening.history), early_quote, early_time)
    intent, = _process(runner, candidate, quote, now)
    assert intent.synthetic and (intent.setup_family_id, intent.trigger_id) == ("SF_EARNINGS_REACTION", "XL_RANGE_BREAK")
    assert intent.setup_metadata["earnings_event_id"] == candidate.release.event_id
    assert intent.setup_metadata["range_high"] == 10.50
    assert intent.setup_metadata["gap_reference_close"] == 10.00
    assert intent.stop_loss_price == intent.invalidation_level == 10.35
    assert not _process(runner, candidate, quote, now)

    decision_id = intent.decision_id
    contract_id = candidate.candidate.con_id
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (candidate,), {quote.symbol: quote})
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        decision_id: SimReplayEntryFill(contract_id, 2, quote.ask),
    })
    bar = Candle(10.54, 10.55, 10.44, 10.48, 1200, now + timedelta(minutes=2))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        decision_id: SimReplayExitBar(contract_id, bar),
    })
    trade, = ReplayEngine().replay_market_cycles(
        strategy_key=STRATEGY_KEY, cycles=(entry, fill, exit_cycle), requested_quantity=4,
    )
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.remaining == trade.working_protection == 0
    assert trade.exit_reason == "REPLAY_GAP_BASE_FAILURE"


@pytest.mark.parametrize("index, changes", [
    (5, {"low": 10.00}),  # The gap filled before the qualifying base formed.
    (-3, {"low": 10.32}),  # The later base lacks a flat floor.
    (-1, {"close": 10.50}),  # The trigger only wicks above resistance.
    (-1, {"volume": 1000}),
    (-1, {"low": 10.35}),
])
def test_earnings_gap_base_requires_an_unfilled_gap_and_confirmed_base(earnings_gap_base, index, changes):
    candidate, quote, now = earnings_gap_base
    bars = list(candidate.history.bars)
    bars[index] = replace(bars[index], **changes)
    bad = replace(candidate, history=replace(candidate.history, bars=tuple(bars)))
    runner = StrategyRunner()
    assert not _process(runner, bad, quote, now)
    assert len(_process(runner, candidate, quote, now)) == 1


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE])
def test_earnings_gap_base_is_sim_only(earnings_gap_base, mode):
    candidate, quote, now = earnings_gap_base
    assert not _process(StrategyRunner(), candidate, quote, now, mode=mode)


@pytest.mark.parametrize(("fixture", "variant", "family", "trigger"), [
    ("earnings_opening", "opening", "SF_OPENING_RANGE_BREAKOUT", "XL_ORB_BREAK"),
    ("earnings_gap_base", "continuation", "SF_EVENT_CONTINUATION", "XL_RANGE_BREAK"),
    ("earnings_gap_base", "expansion", "SF_RANGE_EXPANSION", "XL_RANGE_BREAK"),
])
def test_named_earnings_families_require_structure_and_protect_partial_fill(request, fixture, variant, family, trigger):
    from src.strategies.event_earnings_reaction.strategy import (
        EarningsContinuationReplayCandidate, EarningsOpeningBreakReplayCandidate,
        EarningsRangeExpansionReplayCandidate,
    )
    row, quote, now = request.getfixturevalue(fixture)
    kinds = {"opening": EarningsOpeningBreakReplayCandidate, "continuation": EarningsContinuationReplayCandidate,
             "expansion": EarningsRangeExpansionReplayCandidate}
    bars = list(row.history.bars)
    if variant == "expansion":
        bars[-1] = replace(bars[-1], high=10.72, close=10.68)
        quote = replace(quote, last=10.68, bid=10.67, ask=10.69)
    replay = kinds[variant](row.candidate, replace(row.history, bars=tuple(bars)), row.target_r,
                            row.maximum_hold, row.release)
    runner = StrategyRunner()
    if variant == "opening":
        bars[4] = replace(bars[4], close=10.18)
    elif variant == "continuation":
        bars[5] = replace(bars[5], close=10.29)
    else:
        bars[-1] = row.history.bars[-1]
    rejected = replace(replay, history=replace(row.history, bars=tuple(bars)))
    assert not _process(StrategyRunner(), rejected, quote, now)
    assert not _process(runner, replace(replay, release=replace(row.release, consensus_observed_at=now)), quote, now)
    for mode in (RunMode.PAPER, RunMode.READ_ONLY, RunMode.LIVE):
        assert not _process(runner, replay, quote, now, mode=mode)
    intent, = _process(runner, replay, quote, now)
    assert (intent.setup_family_id, intent.trigger_id) == (family, trigger)
    assert not _process(runner, replay, quote, now)
    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, {intent.decision_id: 2})
    target = intent.take_profit_price
    bar = Candle(quote.ask, target + 0.02, quote.bid, target, 1400, now + timedelta(minutes=1))
    exit_cycle = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={intent.decision_id: SimReplayExitBar(row.candidate.con_id, bar)})
    trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=(entry, exit_cycle),
                                                  requested_quantity=4)
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.state == PositionState.CLOSED and trade.exit_reason == "REPLAY_TARGET"


def test_exit_refuses_fill_before_entry_assessment(earnings_opening):
    from src.strategies.event_earnings_reaction.strategy import EventEarningsReactionStrategy

    replay, quote, now = earnings_opening
    intent, = _process(StrategyRunner(), replay, quote, now)
    strategy = EventEarningsReactionStrategy()
    stop = intent.stop_loss_price
    bar = Candle(stop, stop + .01, stop - .01, stop, 100, now + timedelta(minutes=1))
    facts = dict(bar=bar, assessed_at=now + timedelta(minutes=2))
    assert strategy.replay_exit_reason(intent, filled_at=now, **facts)
    assert strategy.replay_exit_reason(intent, filled_at=now - timedelta(microseconds=1), **facts) is None
