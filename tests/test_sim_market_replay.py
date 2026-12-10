from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest
from ibapi.client import EClient

from src.core.position_lifecycle_engine import PositionState
from src.core.replay_engine import ReplayEngine
from src.core.sim_market_replay import SimMarketCycle, SimReplayEntryFill, SimReplayExitBar
from src.strategy.strategy_runner import StrategyRunner
from src.strategies.common.candles.candle_types import Candle
from test_next_session_catalyst import receipt
from test_opening_drive_strategy_modes import configure_measured_replay, measured_opening
from test_power_hour_replay import _replay


@pytest.fixture(autouse=True)
def forbid_broker(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Measured SIM replay reached a broker operation")

    for name in ("connect", "placeOrder", "cancelOrder", "reqHistoricalData", "reqMktData"):
        monkeypatch.setattr(EClient, name, forbidden)


def _opening_order(measured_opening, *, fill=None):
    replay, quote, now = measured_opening
    bar_end = replay.history.bars[-1].timestamp + timedelta(minutes=1)
    decision_id = f"P05:{replay.candidate.con_id}:{bar_end.isoformat()}"
    fills = {decision_id: fill} if fill is not None else {}
    return decision_id, SimMarketCycle(now, "RTH", "RTH_OPEN", (replay,), {quote.symbol: quote}, fills)


def _run(cycles, *, strategy="opening_drive", quantity=4):
    return ReplayEngine().replay_market_cycles(strategy_key=strategy, cycles=cycles, requested_quantity=quantity)


def test_zero_fill_waits_for_cutoff_and_retires_without_protection(measured_opening):
    decision_id, entry = _opening_order(measured_opening)
    pending, = _run([entry])
    assert pending.decision_id == decision_id
    assert pending.state == PositionState.PENDING_ENTRY
    assert pending.entry_filled == pending.initial_protection == pending.remaining == 0
    assert pending.entry_fill_price is None and pending.entry_filled_at is None

    cutoff = datetime.fromisoformat("2026-11-13T15:30:00+00:00")
    before = SimMarketCycle(cutoff - timedelta(seconds=1), "RTH", "RTH_OPEN")
    end = SimMarketCycle(cutoff, "RTH", "RTH_MID")
    rejected, = _run([entry, before, end])
    assert rejected.state == PositionState.REJECTED
    assert rejected.entry_filled == rejected.initial_protection == rejected.remaining == 0
    assert rejected.exit_reason == "SIM_ENTRY_EXPIRED_UNFILLED"
    assert rejected.expired_entry_quantity == 4 and rejected.working_protection == 0
    assert rejected.exit_fill_price is None and rejected.exit_filled_at is None
    assert rejected.gross_realised_pnl is None


@pytest.mark.parametrize("expiry", [None, "2026-11-13T15:00:00", "2026-11-13T15:30:01+00:00", "already_expired"])
def test_invalid_or_window_extending_entry_expiry_cannot_create_a_position(measured_opening, monkeypatch, expiry):
    _, entry = _opening_order(measured_opening, fill=2)
    if expiry == "already_expired":
        expiry = entry.assessed_at.isoformat()
    process = StrategyRunner.process

    def with_invalid_expiry(self, **kwargs):
        intents = process(self, **kwargs)
        for intent in intents:
            intent.setup_metadata["replay_entry_expires_at_utc"] = expiry
        return intents

    monkeypatch.setattr(StrategyRunner, "process", with_invalid_expiry)
    assert _run([entry]) == ()


@pytest.mark.parametrize("filled", [1, 2, 4])
def test_only_owned_sim_fill_is_protected_then_closed(measured_opening, filled):
    decision_id, entry = _opening_order(measured_opening, fill=filled)
    replay, quote, now = measured_opening
    contract_id = replay.candidate.con_id
    bar = Candle(10.40, 10.45, 10.25, 10.28, 1200, now + timedelta(minutes=1))
    forming = SimMarketCycle(bar.timestamp, "RTH", "RTH_OPEN",
                            exit_bars={decision_id: SimReplayExitBar(contract_id, bar)})
    at_close = bar.timestamp + timedelta(minutes=1)
    foreign = SimMarketCycle(at_close, "RTH", "RTH_OPEN",
                            exit_bars={decision_id: SimReplayExitBar(contract_id + 1, bar)})
    wrong_decision = replace(foreign, assessed_at=at_close + timedelta(seconds=1),
                             exit_bars={decision_id + "-foreign": SimReplayExitBar(contract_id, bar)})
    held, = _run([entry, forming, foreign, wrong_decision])
    assert held.setup_family_id == "OPENING_RANGE_BREAKOUT"
    assert held.trigger_id == "XL_ORB_BREAK"
    assert held.strategy_owner == "OpeningDriveStrategy"
    assert held.entry_filled == held.initial_protection == held.remaining == filled
    assert held.state == (PositionState.OPEN if filled == 4 else PositionState.PARTIALLY_FILLED)
    assert held.entry_fill_price == Decimal(str(quote.ask)) and held.entry_filled_at == now
    assert held.exit_fill_price is None and held.exit_filled_at is None and held.gross_realised_pnl is None

    valid = replace(wrong_decision, assessed_at=at_close + timedelta(seconds=2),
                    exit_bars={decision_id: SimReplayExitBar(contract_id, bar)})
    closed, = _run([entry, forming, foreign, wrong_decision, valid])
    assert closed.decision_id == held.decision_id and closed.contract_id == contract_id
    assert closed.state == PositionState.CLOSED and closed.remaining == 0
    assert closed.initial_protection == filled and closed.exit_reason == "REPLAY_RANGE_FAILURE"
    assert (closed.entry_fill_price, closed.entry_filled_at) == (held.entry_fill_price, held.entry_filled_at)
    assert closed.exit_fill_price == Decimal("10.28") and closed.exit_filled_at == valid.assessed_at
    assert closed.gross_realised_pnl == Decimal("-0.13") * filled


def test_power_hour_uses_early_exchange_close_in_shared_replay(measured_opening, monkeypatch):
    candidate, quote, now, close = _replay(measured_opening, monkeypatch, early_close=True)
    bar_end = candidate.history.bars[-1].timestamp + timedelta(minutes=1)
    contract_id = candidate.candidate.con_id
    decision_id = f"P07:{contract_id}:{bar_end.isoformat()}"
    entry = SimMarketCycle(now, "RTH", "RTH_MID", (candidate,), {quote.symbol: quote}, {decision_id: 2})
    bar = Candle(10.38, 10.41, 10.25, 10.35, 1300, close - timedelta(minutes=1))
    end = SimMarketCycle(close, "CLOSED", "CLOSED", exit_bars={decision_id: SimReplayExitBar(contract_id, bar)})
    trade, = _run([entry, end], strategy="power_hour")
    assert trade.setup_family_id == "SF_HIGH_OF_DAY_BREAK"
    assert trade.entry_filled == trade.initial_protection == 2
    assert trade.remaining == 0 and trade.exit_reason == "REPLAY_SESSION_CLOSE"


@pytest.mark.parametrize("offset", [
    pytest.param(timedelta(seconds=-30), id="straddles-regular-close"),
    pytest.param(timedelta(0), id="after-hours-first-bar"),
    pytest.param(timedelta(days=2, hours=17, minutes=30), id="next-session-open"),
])
def test_intraday_replay_does_not_settle_using_bars_beyond_the_entry_session(measured_opening, offset):
    decision_id, entry = _opening_order(measured_opening, fill=4)
    replay, _, _ = measured_opening
    regular_close = datetime.fromisoformat("2026-11-13T21:00:00+00:00")
    started_at = regular_close + offset
    bar = Candle(10.30, 10.37, 10.03, 10.07, 1300, started_at)
    exit_cycle = SimMarketCycle(
        started_at + timedelta(minutes=1), "RTH", "RTH_MID",
        exit_bars={decision_id: SimReplayExitBar(replay.candidate.con_id, bar)},
    )

    unresolved, = _run([entry, exit_cycle])
    assert unresolved.state == PositionState.OPEN and unresolved.remaining == 4
    assert unresolved.working_protection == 4
    assert unresolved.exit_reason is None and unresolved.gross_realised_pnl is None
    assert unresolved.exit_fill_price is None and unresolved.exit_filled_at is None


@pytest.mark.parametrize("mode", ["PAPER", "READ_ONLY", "LIVE"])
def test_measured_market_replay_refuses_other_modes(measured_opening, monkeypatch, mode):
    _, entry = _opening_order(measured_opening, fill=2)
    configure_measured_replay(monkeypatch, "opening_drive", RUN_MODE=mode)
    with pytest.raises(RuntimeError, match="requires SIM mode"):
        _run([entry])


def test_market_replay_preserves_risk_size_gate(measured_opening, monkeypatch):
    _, entry = _opening_order(measured_opening, fill=2)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_POSITION_SIZE=1)
    assert _run([entry]) == ()


def test_market_replay_rejects_bad_clock_and_impossible_fill(measured_opening):
    decision_id, entry = _opening_order(measured_opening)
    with pytest.raises(ValueError, match="increasing"):
        _run([entry, entry])
    with pytest.raises(ValueError, match="within"):
        _run([replace(entry, entry_fills={decision_id: 5})])


def test_expired_replay_bar_cannot_flatten_owned_partial_at_cutoff(measured_opening):
    decision_id, entry = _opening_order(measured_opening, fill=2)
    blotter, _, now = measured_opening
    cutoff = datetime.fromisoformat("2026-11-13T15:30:00+00:00")
    previous = Candle(10.38, 10.41, 10.25, 10.28, 1300, now + timedelta(minutes=1))
    end = SimMarketCycle(cutoff, "RTH", "RTH_MID",
                         exit_bars={decision_id: SimReplayExitBar(blotter.candidate.con_id, previous)})
    trade, = _run([entry, end])
    assert trade.state == PositionState.OPEN
    assert trade.remaining == trade.initial_protection == trade.working_protection == 2
    assert trade.expired_entry_quantity == 2 and trade.exit_reason is None

    # A same-decision receipt delivered at or after the deadline cannot add exposure.
    later = replace(end, assessed_at=cutoff + timedelta(seconds=10), exit_bars={},
                    later_entry_fills={decision_id: SimReplayEntryFill(blotter.candidate.con_id, 4, 10.40)})
    still_held, = _run([entry, end, later])
    assert still_held == trade

    current_bar = replace(previous, timestamp=cutoff + timedelta(minutes=1))
    exit_cycle = replace(later, assessed_at=current_bar.timestamp + timedelta(minutes=1),
                         later_entry_fills={}, exit_bars={decision_id: SimReplayExitBar(blotter.candidate.con_id,
                                                                                     current_bar)})
    closed, = _run([entry, end, later, exit_cycle])
    assert closed.state == PositionState.CLOSED and closed.remaining == closed.working_protection == 0
    assert closed.entry_filled == closed.initial_protection == closed.expired_entry_quantity == 2


@pytest.mark.parametrize("quantity", [2, 4])
def test_later_pending_fill_is_decision_bound_and_protected_once(measured_opening, quantity):
    decision_id, entry = _opening_order(measured_opening)
    candidate, _, now = measured_opening
    contract_id = candidate.candidate.con_id
    fill = SimReplayEntryFill(contract_id, quantity, 10.40)
    at_fill = now + timedelta(minutes=1)
    foreign = SimMarketCycle(at_fill - timedelta(seconds=10), "RTH", "RTH_OPEN",
                            later_entry_fills={decision_id: replace(fill, contract_id=contract_id + 1)})
    other_decision = replace(foreign, assessed_at=at_fill - timedelta(seconds=5),
                             later_entry_fills={decision_id + "-foreign": fill})
    pending, = _run([entry, foreign, other_decision])
    assert pending.state == PositionState.PENDING_ENTRY
    assert pending.remaining == pending.initial_protection == 0

    valid = replace(other_decision, assessed_at=at_fill, later_entry_fills={decision_id: fill})
    duplicate = replace(valid, assessed_at=at_fill + timedelta(seconds=5),
                        later_entry_fills={decision_id: replace(fill, quantity=4)})
    before_fill = Candle(10.40, 10.41, 10.25, 10.28, 1200, at_fill - timedelta(seconds=30))
    prefill_bar = SimMarketCycle(before_fill.timestamp + timedelta(minutes=1), "RTH", "RTH_OPEN",
                                exit_bars={decision_id: SimReplayExitBar(contract_id, before_fill)})
    held, = _run([entry, foreign, other_decision, valid, duplicate, prefill_bar])
    assert held.remaining == held.entry_filled == held.initial_protection == quantity
    assert held.state == (PositionState.PARTIALLY_FILLED if quantity == 2 else PositionState.OPEN)
    assert held.entry_fill_price == Decimal("10.40") and held.entry_filled_at == at_fill

    postfill_bar = replace(before_fill, timestamp=at_fill + timedelta(minutes=1))
    end = replace(prefill_bar, assessed_at=postfill_bar.timestamp + timedelta(minutes=1),
                  exit_bars={decision_id: SimReplayExitBar(contract_id, postfill_bar)})
    closed, = _run([entry, foreign, other_decision, valid, duplicate, prefill_bar, end])
    assert closed.state == PositionState.CLOSED and closed.remaining == 0
    assert closed.entry_filled == closed.initial_protection == quantity


@pytest.mark.parametrize("fault", ["at_cutoff", "above_entry_limit", "at_stop", "excess_quantity"])
def test_later_receipt_cannot_revive_or_overfill_an_entry(measured_opening, fault):
    decision_id, entry = _opening_order(measured_opening)
    candidate, _, now = measured_opening
    cutoff = datetime.fromisoformat("2026-11-13T15:30:00+00:00")
    receipt_at = cutoff if fault == "at_cutoff" else now + timedelta(minutes=1)
    price = {"above_entry_limit": 10.42, "at_stop": 10.10}.get(fault, 10.40)
    fill = SimReplayEntryFill(candidate.candidate.con_id, 5 if fault == "excess_quantity" else 2, price)
    cycle = SimMarketCycle(receipt_at, "RTH", "RTH_OPEN", later_entry_fills={decision_id: fill})
    trade, = _run([entry, cycle])
    assert trade.initial_protection == trade.entry_filled == trade.remaining == 0
    expected = PositionState.REJECTED if fault == "at_cutoff" else PositionState.PENDING_ENTRY
    assert trade.state == expected


def _other_opening(measured_opening, *, delay=0, days=0, fill=4):
    candidate, quote, now = measured_opening
    now += timedelta(days=days, minutes=delay)
    identity = replace(candidate.history.contract_identity, symbol="NEXT", con_id=43)
    bars = tuple(replace(bar, timestamp=bar.timestamp + timedelta(days=days)) for bar in candidate.history.bars)
    trigger = bars[-1]
    continuation = tuple(
        replace(bars[0], low=10.15, timestamp=trigger.timestamp + timedelta(minutes=index)) for index in range(delay)
    )
    bars = (*bars[:-1], *continuation, replace(trigger, timestamp=trigger.timestamp + timedelta(minutes=delay)))
    history = replace(candidate.history, bars=bars, request_id=118, contract_identity=identity,
                      dispatched_contract_identity=identity, completed_at_utc=now.isoformat(),
                      request_dispatched_at_utc=(now - timedelta(seconds=1)).isoformat())
    candidate = replace(candidate, candidate=replace(candidate.candidate, symbol="NEXT", con_id=43), history=history)
    quote = replace(quote, symbol="NEXT", con_id=43, asof_utc=now, market_timestamp_utc=now - timedelta(seconds=1))
    return _opening_order((candidate, quote, now), fill=fill)


@pytest.mark.parametrize("filled", [None, 2, 4])
def test_market_replay_applies_portfolio_slot_limit_to_pending_and_owned_trades(measured_opening, monkeypatch, filled):
    original, first = _opening_order(measured_opening, fill=filled)
    other, second = _other_opening(measured_opening)
    combined = replace(first, candidates=first.candidates + second.candidates,
                       snapshots=first.snapshots | second.snapshots, entry_fills=first.entry_fills | second.entry_fills)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=2)
    assert [trade.decision_id for trade in _run([combined])] == [original, other]
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=1)
    assert [trade.decision_id for trade in _run([combined])] == [original]


@pytest.mark.parametrize("filled", [None, 2, 4])
def test_market_replay_applies_remaining_notional_to_next_entry(measured_opening, monkeypatch, filled):
    _, first = _opening_order(measured_opening, fill=filled)
    _, second = _other_opening(measured_opening)
    combined = replace(first, candidates=first.candidates + second.candidates,
                       snapshots=first.snapshots | second.snapshots, entry_fills=first.entry_fills | second.entry_fills)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=2,
                              RISK_ACCOUNT_EQUITY=1000.0, RISK_MAX_TOTAL_EXPOSURE_PCT=6.5)
    assert len(_run([combined])) == 1


@pytest.mark.parametrize("limit,allowed", [(4.163, False), (4.164, True)])
def test_market_replay_bounds_first_entry_by_portfolio_notional(measured_opening, monkeypatch, limit, allowed):
    _, cycle = _opening_order(measured_opening, fill=4)
    configure_measured_replay(monkeypatch, "opening_drive", RISK_ACCOUNT_EQUITY=1000.0, RISK_MAX_TOTAL_EXPOSURE_PCT=limit)
    assert bool(_run([cycle])) == allowed


def test_market_replay_releases_owned_slot_before_next_entry(measured_opening, monkeypatch):
    candidate, _, now = measured_opening
    original, first = _opening_order(measured_opening, fill=2)
    other, second = _other_opening(measured_opening, delay=2)
    bar = Candle(10.39, 10.45, 10.25, 10.28, 1300, now + timedelta(minutes=1))
    with_exit = replace(second, exit_bars={original: SimReplayExitBar(candidate.candidate.con_id, bar)})
    configure_measured_replay(monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=1)
    assert [trade.decision_id for trade in _run([first, second])] == [original]
    closed, opened = _run([first, with_exit])
    assert closed.decision_id == original and closed.state == PositionState.CLOSED and closed.remaining == 0
    assert opened.decision_id == other and opened.state == PositionState.OPEN and opened.remaining == 4


def test_market_replay_releases_only_expired_partial_remainder_notional(measured_opening, monkeypatch):
    original, first = _opening_order(measured_opening, fill=2)
    other, next_session = _other_opening(measured_opening, days=3)
    configure_measured_replay(
        monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=2, RISK_ACCOUNT_EQUITY=1000.0,
        RISK_MAX_TOTAL_EXPOSURE_PCT=6.2,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-12", "2026-11-16")),
    )
    held, = _run([first, next_session])
    assert held.decision_id == original and held.expired_entry_quantity == 2 and held.remaining == 2

    configure_measured_replay(
        monkeypatch, "opening_drive", RISK_MAX_OPEN_POSITIONS=2, RISK_ACCOUNT_EQUITY=1000.0,
        RISK_MAX_TOTAL_EXPOSURE_PCT=6.3,
        MARKET_SESSION_COVERAGE=json.dumps(receipt("2026-11-12", "2026-11-16")),
    )
    held, opened = _run([first, next_session])
    assert held.expired_entry_quantity == 2 and held.remaining == held.initial_protection == 2
    assert opened.decision_id == other and opened.remaining == 4
