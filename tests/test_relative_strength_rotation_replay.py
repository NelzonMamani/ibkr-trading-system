from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from src.config.runtime_config import RunMode
from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from src.strategies.cross_sectional_relative_strength_rotation.strategy import RelativeStrengthReplayCandidate
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_sim_market_replay import forbid_broker


STRATEGY_KEY = "cross_sectional_relative_strength_rotation"
NEW_YORK = ZoneInfo("America/New_York")


def _daily_bars(start_price, even_return, odd_return):
    cursor = date(2026, 10, 2)
    close = start_price
    bars = []
    while cursor.month == 10:
        if cursor.weekday() < 5:
            next_close = close * (1 + (odd_return if len(bars) % 2 else even_return))
            settled = datetime.combine(cursor, time(16), NEW_YORK).astimezone(timezone.utc)
            bars.append(Candle(close, max(close, next_close) + .05, min(close, next_close) - .05,
                               next_close, 200_000, settled))
            close = next_close
        cursor += timedelta(days=1)
    assert len(bars) == 21
    return tuple(bars)


@pytest.fixture
def rotation(measured_opening, monkeypatch):
    opening, quote, _ = measured_opening
    configure_measured_replay(
        monkeypatch, STRATEGY_KEY,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-10-01", "2026-11-03")),
        MARKET_HOLIDAYS=set(), MARKET_HALF_DAYS=set(),
    )
    opened = datetime(2026, 11, 2, 14, 30, tzinfo=timezone.utc)
    bars = [Candle(10 + .028 * index, 10.02 + .028 * index, 9.98 + .028 * index,
                   10 + .028 * index, 1_000, opened + timedelta(minutes=index)) for index in range(20)]
    bars.extend((
        Candle(10.532, 10.58, 10.52, 10.56, 1400, opened + timedelta(minutes=20)),
        Candle(10.56, 10.57, 10.40, 10.43, 600, opened + timedelta(minutes=21)),
        Candle(10.43, 10.75, 10.42, 10.70, 2000, opened + timedelta(minutes=22)),
    ))
    now = opened + timedelta(minutes=len(bars), seconds=2)
    group = frozenset((42, 73))

    def member(symbol, con_id, daily, request_id):
        row = replace(opening.candidate, symbol=symbol, con_id=con_id)
        identity = replace(opening.history.contract_identity, symbol=symbol, con_id=con_id)
        intraday = replace(opening.history, bars=tuple(bars), contract_identity=identity, request_id=request_id,
                           dispatched_contract_identity=identity, completed_at_utc=now.isoformat(),
                           request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
        adjusted = replace(intraday, bars=daily, request_id=request_id + 1,
                           request_spec=replace(intraday.request_spec, bar_size_setting="1 day",
                                                what_to_show="ADJUSTED_LAST", format_date=1,
                                                timestamp_semantics="SIM_SESSION_CLOSE"),
                           completed_at_utc=opened.isoformat(),
                           request_dispatched_at_utc=(opened - timedelta(seconds=2)).isoformat())
        return RelativeStrengthReplayCandidate(row, intraday, opening.target_r, opening.maximum_hold, adjusted, group)

    leader = member("LEAD", 42, _daily_bars(8.5, .009, .013), 117)
    peer = member("PEER", 73, _daily_bars(8.5, .006, .014), 227)
    quotes = {item.symbol: replace(quote, symbol=item.symbol, con_id=item.candidate.con_id,
                                   last=10.70, bid=10.69, ask=10.71, asof_utc=now,
                                   market_timestamp_utc=now - timedelta(seconds=1)) for item in (leader, peer)}
    return leader, peer, quotes, now


def _process(runner, watchlist, quotes, now, *, mode=RunMode.SIM):
    return runner.process(strategy_key=STRATEGY_KEY, watchlist=watchlist, snapshots=quotes, mode=mode,
                          session_label="RTH", session_phase="RTH_OPEN", timestamp_utc=now.isoformat())


@pytest.mark.parametrize("fault", ["missing_peer", "duplicate", "unadjusted", "stale_receipt", "missing_day",
                                   "future_receipt", "mismatched_dates", "shared_session_gap", "wrong_contract",
                                   "different_cohort"])
def test_p16_fails_closed_on_a_broken_ranking_cohort(rotation, fault):
    leader, peer, quotes, now = rotation
    daily = peer.daily_history
    if fault == "missing_peer":
        peer = {"symbol": "PEER"}
    elif fault == "duplicate":
        peer = leader
    elif fault == "unadjusted":
        peer = replace(peer, daily_history=replace(daily, request_spec=replace(daily.request_spec, what_to_show="TRADES")))
    elif fault == "stale_receipt":
        peer = replace(peer, daily_history=replace(daily, request_dispatched_at_utc=daily[0].timestamp.isoformat()))
    elif fault == "missing_day":
        peer = replace(peer, daily_history=replace(daily, bars=tuple(daily)[1:]))
    elif fault == "future_receipt":
        peer = replace(peer, daily_history=replace(daily, completed_at_utc=now.isoformat()))
    elif fault == "mismatched_dates":
        bars = (replace(daily[0], timestamp=daily[0].timestamp - timedelta(days=1)), *daily[1:])
        peer = replace(peer, daily_history=replace(daily, bars=bars))
    elif fault == "shared_session_gap":
        def replace_first(member):
            history = member.daily_history
            bars = (replace(history[0], timestamp=history[0].timestamp - timedelta(days=1)), *history[1:])
            return replace(member, daily_history=replace(history, bars=bars))

        leader, peer = replace_first(leader), replace_first(peer)
    elif fault == "wrong_contract":
        peer = replace(peer, daily_history=replace(daily, dispatched_contract_identity=leader.daily_history.contract_identity))
    else:
        peer = replace(peer, cohort_contract_ids=frozenset((42, 74)))
    assert _process(StrategyRunner(), [leader, peer, {"symbol": "AAPL"}], quotes, now) == []


def test_p16_rejects_a_nonleader_with_float_ids_in_its_cohort_declaration(rotation):
    leader, peer, quotes, now = rotation
    invalid_peer = replace(peer, cohort_contract_ids=frozenset((42, 73.0)))
    runner = StrategyRunner()

    assert _process(runner, [leader, invalid_peer], quotes, now) == []
    intent, = _process(runner, [leader, peer], quotes, now)
    assert intent.synthetic and intent.symbol == leader.symbol


@pytest.mark.parametrize("peer_quality", [
    pytest.param({"data_quality_ok": False}, id="unqualified"),
    pytest.param({"data_quality_flags": ["STALE_HISTORY"]}, id="quality-flag"),
    pytest.param({"data_integrity_flags": ["CONTRACT_CONFLICT"]}, id="integrity-flag"),
])
def test_p16_refuses_a_cohort_with_an_unqualified_nonleader(rotation, peer_quality):
    leader, peer, quotes, now = rotation
    rejected_peer = replace(peer, candidate=replace(peer.candidate, **peer_quality))
    runner = StrategyRunner()

    assert _process(runner, [leader, rejected_peer], quotes, now) == []
    intent, = _process(runner, [leader, peer], quotes, now)
    assert intent.synthetic and intent.symbol == leader.symbol


@pytest.mark.parametrize("rerank", ["replace_leader", "replace_peer_closes"])
def test_p16_freezes_point_in_time_rank_inputs_before_a_trade_can_trigger(rotation, rerank):
    leader, peer, quotes, now = rotation
    runner = StrategyRunner()
    before_trigger = now - timedelta(minutes=1)
    assert _process(runner, [leader, peer], {}, before_trigger) == []

    if rerank == "replace_leader":
        replacement_leader = replace(leader, daily_history=replace(
            leader.daily_history, bars=peer.daily_history.bars,
        ))
        replacement_peer = replace(peer, daily_history=replace(
            peer.daily_history, bars=leader.daily_history.bars,
        ))
        changed = [replacement_leader, replacement_peer]
    else:
        replacement_peer = replace(peer, daily_history=replace(
            peer.daily_history, bars=_daily_bars(8.5, .005, .012),
        ))
        changed = [leader, replacement_peer]
    assert len(_process(StrategyRunner(), changed, quotes, now)) == 1
    assert not _process(runner, changed, quotes, now)
    intent, = _process(runner, [peer, leader], quotes, now)
    assert intent.symbol == leader.symbol


@pytest.mark.parametrize("mode", [RunMode.PAPER, RunMode.LIVE, RunMode.READ_ONLY])
def test_p16_measured_ranking_retains_the_sim_boundary(rotation, mode):
    leader, peer, quotes, now = rotation
    assert _process(StrategyRunner(), [leader, peer], quotes, now, mode=mode) == []


def test_p16_replay_does_not_admit_another_session_in_the_same_month(rotation):
    leader, peer, quotes, now = rotation
    offset = timedelta(days=1)
    opening = leader.history[0].timestamp + offset
    yesterday_close = datetime(2026, 11, 2, 21, tzinfo=timezone.utc)

    def next_session(member):
        history, daily = member.history, member.daily_history
        intraday = replace(history, bars=tuple(replace(bar, timestamp=bar.timestamp + offset) for bar in history),
                           completed_at_utc=(now + offset).isoformat(),
                           request_dispatched_at_utc=(now + offset - timedelta(seconds=1)).isoformat())
        next_daily = replace(daily, bars=(*daily[1:], replace(daily[-1], timestamp=yesterday_close)),
                             completed_at_utc=opening.isoformat(),
                             request_dispatched_at_utc=(opening - timedelta(seconds=2)).isoformat())
        return replace(member, history=intraday, daily_history=next_daily)

    next_quotes = {symbol: replace(quote, asof_utc=quote.asof_utc + offset,
                                   market_timestamp_utc=quote.market_timestamp_utc + offset)
                   for symbol, quote in quotes.items()}
    assert _process(StrategyRunner(), [next_session(leader), next_session(peer)], next_quotes, now + offset) == []


def test_p16_measured_leader_enters_through_shared_reclaim_and_owns_only_its_fill(rotation):
    leader, peer, quotes, now = rotation
    runner = StrategyRunner()
    intent, = _process(runner, [peer, leader], quotes, now)
    assert intent.symbol == leader.symbol and intent.synthetic
    assert intent.setup_family_id == "SF_RELATIVE_STRENGTH_LEADER" and intent.trigger_id == "XL_EMA_RECLAIM"
    assert intent.setup_metadata["route_trigger"] == "XL_EMA_PULLBACK_BREAKOUT"
    assert intent.setup_metadata["ranking_contract_ids"] == (42, 73)
    assert intent.stop_loss_price == 10.40
    assert _process(runner, [leader, peer], quotes, now) == []
    assert _process(StrategyRunner(), [leader, peer], {"PEER": quotes["PEER"]}, now) == []

    entry = SimMarketCycle(now, "RTH", "RTH_OPEN", (leader, peer), quotes)
    fill = SimMarketCycle(now + timedelta(minutes=1), "RTH", "RTH_OPEN", later_entry_fills={
        intent.decision_id: SimReplayEntryFill(42, 2, quotes[leader.symbol].ask),
    })
    bar = Candle(10.65, 10.68, 10.48, 10.50, 900, now + timedelta(minutes=2))
    from src.strategies.cross_sectional_relative_strength_rotation.strategy import CrossSectionalRelativeStrengthRotationStrategy
    exit_reason = CrossSectionalRelativeStrengthRotationStrategy().replay_exit_reason
    observed = bar.timestamp + timedelta(minutes=1)
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now) is not None
    assert exit_reason(intent, bar=bar, assessed_at=observed, filled_at=now - timedelta(microseconds=1)) is None

    close = SimMarketCycle(bar.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN", exit_bars={
        intent.decision_id: SimReplayExitBar(42, bar),
    })

    def run(*cycles):
        trade, = ReplayEngine().replay_market_cycles(strategy_key=STRATEGY_KEY, cycles=cycles, requested_quantity=4)
        return trade

    assert run(entry).state == PositionState.PENDING_ENTRY
    protected = run(entry, fill)
    assert protected.state == PositionState.PARTIALLY_FILLED and protected.working_protection == 2
    closed = run(entry, fill, close)
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.exit_reason == "REPLAY_EMA_RECLAIM_FAILURE"
