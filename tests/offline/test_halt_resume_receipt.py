"""Synthetic receipt transport tests; no IBKR connection or request is made."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.ibkr.historical_tick_receipt import (
    HaltResumeEvidenceReceipt,
    HistoricalBidAskTick,
    HistoricalLastTick,
    HistoricalTickReceipt,
)
from src.market_data.candidate_identity import CandidateIdentity
from src.setup_engine.setup_families.ross_families import HaltResumePattern
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
    build_authoritative_pattern_inputs,
)
from src.strategies.ross_momentum.patterns.pattern_types import Direction
from src.strategies.strategy_contracts import SessionContext


END_AT = datetime(2026, 12, 14, 15, 5, tzinfo=timezone.utc)
COMPLETED = END_AT + timedelta(seconds=1)
IDENTITY = CandidateIdentity(
    "TEST", con_id=42, sec_type="STK", exchange="SMART", currency="USD"
)


def trade_row(request_id=71, ordinal=0, seconds=-10):
    return HistoricalLastTick(
        42, request_id, ordinal, int((END_AT + timedelta(seconds=seconds)).timestamp()),
        Decimal("10.25"), Decimal("100"), False, False, "NASDAQ", "",
    )


def quote_row(request_id=72, ordinal=0, seconds=-9):
    return HistoricalBidAskTick(
        42, request_id, ordinal, int((END_AT + timedelta(seconds=seconds)).timestamp()),
        Decimal("10.24"), Decimal("10.26"), Decimal("300"), Decimal("250"),
        False, False,
    )


def receipt(callback_family, **changes):
    request_id = 71 if callback_family == "TRADES" else 72
    rows = ((trade_row(request_id),) if callback_family == "TRADES"
            else (quote_row(request_id),))
    values = dict(
        status="COMPLETE",
        contract_identity=IDENTITY,
        client_id=17,
        connection_epoch=3,
        request_id=request_id,
        number_of_ticks=1000,
        what_to_show=callback_family,
        use_rth=False,
        ignore_size=False,
        end_at_utc=END_AT,
        completed_at_utc=COMPLETED,
        done=True,
        received_count=1,
        rows=rows,
    )
    return HistoricalTickReceipt(**(values | changes))


def evidence(**changes):
    values = dict(trades=receipt("TRADES"), bid_ask=receipt("BID_ASK"))
    return HaltResumeEvidenceReceipt(**(values | changes))


def pattern_inputs(bound):
    return PatternInputs(
        symbol="TEST",
        timeframe="1m",
        candles=[],
        session_context=SessionContext.REGULAR,
        levels=LevelSet(),
        indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=None),
        halt_resume_receipt=bound,
        observed_at_utc=COMPLETED,
        candidate_identity=IDENTITY,
    )


def test_complete_pair_is_immutable_and_binds_separate_request_families():
    bound = evidence()
    assert bound.contract_identity == IDENTITY
    assert bound.end_at_utc == END_AT
    assert bound.completed_at_utc == COMPLETED
    assert (bound.trades.request_id, bound.bid_ask.request_id) == (71, 72)
    assert bound.bid_ask.ignore_size is False
    with pytest.raises(FrozenInstanceError):
        bound.trades.done = False
    with pytest.raises(TypeError):
        bound.trades.rows[0] = trade_row()


@pytest.mark.parametrize("changes,match", [
    ({"done": False}, "complete historical tick receipt is ambiguous"),
    ({"received_count": 2}, "count mismatch"),
    ({"rows": (trade_row(71, ordinal=1),)}, "foreign or out-of-order"),
    ({"rows": (trade_row(71, seconds=1),)}, "newer than request cutoff"),
    ({"what_to_show": "BID_ASK"}, "callback family mismatch"),
])
def test_receipt_fails_closed_on_completion_count_ordinal_and_cutoff(changes, match):
    with pytest.raises(ValueError, match=match):
        receipt("TRADES", **changes)


def test_timeout_and_error_facts_are_bound_but_cannot_become_evidence():
    timed_out = receipt(
        "TRADES", status="TIMEOUT", done=False,
        timeout_source="REQUEST_BUDGET",
    )
    failed = receipt(
        "TRADES", status="ERROR", done=False, error_code=162,
    )
    assert not timed_out.completed and timed_out.timeout_source == "REQUEST_BUDGET"
    assert not failed.completed and failed.error_code == 162
    for incomplete in (timed_out, failed):
        with pytest.raises(ValueError, match="unbound halt/resume evidence receipts"):
            evidence(trades=incomplete)


@pytest.mark.parametrize("field,value", [
    ("contract_identity", CandidateIdentity("OTHER", con_id=43)),
    ("client_id", 18),
    ("connection_epoch", 4),
    ("end_at_utc", END_AT + timedelta(seconds=1)),
    ("request_id", 71),
    ("number_of_ticks", 999),
    ("use_rth", True),
    ("ignore_size", True),
])
def test_pair_rejects_cross_request_scope(field, value):
    changes = {field: value}
    if field == "contract_identity":
        changes["rows"] = (replace(quote_row(), con_id=value.con_id),)
    elif field == "request_id":
        changes["rows"] = (replace(quote_row(), request_id=value),)
    quote = replace(receipt("BID_ASK"), **changes)
    with pytest.raises(ValueError, match="unbound halt/resume evidence receipts"):
        evidence(bid_ask=quote)


def test_builder_transports_receipt_without_enabling_halt_resume(monkeypatch):
    def forbidden_request(*_args, **_kwargs):
        raise AssertionError("historical tick request must not be sent")

    monkeypatch.setattr("ibapi.client.EClient.reqHistoricalTicks", forbidden_request)
    bound = evidence()
    built = build_authoritative_pattern_inputs(
        symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
        now=COMPLETED, halt_resume_receipt=bound, candidate_identity=IDENTITY,
    )
    assert built.halt_resume_receipt is bound
    result = HaltResumePattern().evaluate(pattern_inputs(bound))
    assert not result.detected
    assert result.direction is Direction.NEUTRAL
    assert result.rejection_reason == "disabled_no_halt_tape_in_pattern_inputs"


def test_builder_rejects_untyped_receipt():
    with pytest.raises(ValueError, match="invalid halt/resume evidence receipt"):
        build_authoritative_pattern_inputs(
            symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
            now=COMPLETED, halt_resume_receipt={"done": True},
        )


@pytest.mark.parametrize("changes", [
    {"status": []},
    {"what_to_show": []},
    {"rows": None},
    {"rows": [trade_row()]},
    {"number_of_ticks": True},
    {"number_of_ticks": 0},
    {"number_of_ticks": 1001},
    {"use_rth": 0},
    {"end_at_utc": END_AT + timedelta(microseconds=1)},
    {"completed_at_utc": END_AT - timedelta(seconds=1)},
])
def test_malformed_request_envelope_always_raises_value_error(changes):
    with pytest.raises(ValueError):
        receipt("TRADES", **changes)


def test_last_tick_exchange_is_retained_as_uninterpreted_string():
    row = trade_row()
    assert row.exchange == "NASDAQ"
    assert replace(row, exchange="").exchange == ""
    with pytest.raises(ValueError, match="invalid historical last tick identity"):
        replace(row, exchange=None)


def test_receipt_rejects_descending_times_but_allows_same_second_ordinals():
    first = trade_row(71, ordinal=0, seconds=-5)
    descending = trade_row(71, ordinal=1, seconds=-6)
    with pytest.raises(ValueError, match="descending historical tick timestamp"):
        receipt("TRADES", rows=(first, descending), received_count=2)
    same_second = replace(descending, time=first.time)
    completed = receipt("TRADES", rows=(first, same_second), received_count=2)
    assert [row.ordinal for row in completed.rows] == [0, 1]


def test_full_second_may_return_more_rows_than_number_requested():
    first = trade_row(71, ordinal=0, seconds=-5)
    second = replace(first, ordinal=1)
    completed = receipt(
        "TRADES", number_of_ticks=1, rows=(first, second), received_count=2,
    )
    assert completed.number_of_ticks == 1
    assert completed.received_count == len(completed.rows) == 2


def test_full_second_over_return_rejects_another_second():
    first = trade_row(71, ordinal=0, seconds=-5)
    second = trade_row(71, ordinal=1, seconds=-4)
    with pytest.raises(ValueError, match="over-return spans multiple seconds"):
        receipt(
            "TRADES", number_of_ticks=1, rows=(first, second), received_count=2,
        )


def test_bid_ask_transport_preserves_non_executable_callback_facts():
    row = quote_row()
    removed_side = replace(row, bid=Decimal("0"), bid_size=Decimal("0"))
    locked = replace(row, ask=row.bid)
    crossed = replace(row, ask=row.bid - Decimal("0.01"))
    for raw in (removed_side, locked, crossed):
        completed = receipt("BID_ASK", rows=(raw,), received_count=1)
        assert completed.rows == (raw,)


@pytest.mark.parametrize("field,value", [
    ("bid", Decimal("-0.01")),
    ("ask", Decimal("NaN")),
    ("bid_size", Decimal("-1")),
    ("ask_size", Decimal("Infinity")),
])
def test_bid_ask_transport_still_rejects_invalid_numeric_facts(field, value):
    with pytest.raises(ValueError, match=f"invalid {field}"):
        replace(quote_row(), **{field: value})


def test_pair_rejects_empty_completed_receipt():
    empty = receipt("TRADES", rows=(), received_count=0)
    assert empty.completed
    with pytest.raises(ValueError, match="unbound halt/resume evidence receipts"):
        evidence(trades=empty)


def test_builder_requires_now_and_rejects_future_completion():
    bound = evidence()
    for now in (None, COMPLETED.replace(tzinfo=None), COMPLETED - timedelta(microseconds=1)):
        with pytest.raises(ValueError, match="exceeds builder observation time"):
            build_authoritative_pattern_inputs(
                symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
                now=now, halt_resume_receipt=bound, candidate_identity=IDENTITY,
            )


def test_builder_rejects_receipt_for_different_symbol():
    with pytest.raises(ValueError, match="candidate identity conflicts with pattern symbol"):
        build_authoritative_pattern_inputs(
            symbol="OTHER", session_label="RTH_OPEN", timeframe_candles={},
            now=COMPLETED, halt_resume_receipt=evidence(), candidate_identity=IDENTITY,
        )


def test_builder_explicitly_rejects_cutoff_after_now():
    with pytest.raises(ValueError, match="exceeds builder observation time"):
        build_authoritative_pattern_inputs(
            symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
            now=END_AT - timedelta(microseconds=1), halt_resume_receipt=evidence(),
            candidate_identity=IDENTITY,
        )


def test_builder_requires_qualified_identity_for_receipt():
    with pytest.raises(ValueError, match="identity is not qualified"):
        build_authoritative_pattern_inputs(
            symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
            now=COMPLETED, halt_resume_receipt=evidence(),
        )


def test_builder_rejects_same_symbol_with_different_con_id():
    other_contract = replace(IDENTITY, con_id=43)
    with pytest.raises(ValueError, match="identity is not qualified"):
        build_authoritative_pattern_inputs(
            symbol="TEST", session_label="RTH_OPEN", timeframe_candles={},
            now=COMPLETED, halt_resume_receipt=evidence(),
            candidate_identity=other_contract,
        )


def test_direct_pattern_inputs_rejects_untyped_receipt():
    with pytest.raises(ValueError, match="invalid halt/resume evidence receipt"):
        pattern_inputs({"done": True})


def test_builder_rejects_candidate_identity_for_different_symbol_without_receipt():
    with pytest.raises(ValueError, match="candidate identity conflicts with pattern symbol"):
        build_authoritative_pattern_inputs(
            symbol="OTHER", session_label="RTH_OPEN", timeframe_candles={},
            now=COMPLETED, candidate_identity=IDENTITY,
        )


def test_direct_pattern_inputs_rejects_candidate_identity_for_different_symbol():
    with pytest.raises(ValueError, match="candidate identity conflicts with pattern symbol"):
        replace(pattern_inputs(None), symbol="OTHER")


@pytest.mark.parametrize("clock", [
    None, COMPLETED.replace(tzinfo=None), COMPLETED - timedelta(microseconds=1), True,
])
def test_direct_input_cannot_precede_receipt_or_omit_aware_clock(clock):
    initial = pattern_inputs(None)
    with pytest.raises(ValueError, match="observation time"):
        replace(initial, halt_resume_receipt=evidence(), observed_at_utc=clock)


def test_direct_input_accepts_equivalent_instant_and_rechecks_clock_on_replace():
    clock = COMPLETED.astimezone(timezone(timedelta(hours=-5)))
    bound = replace(pattern_inputs(None), halt_resume_receipt=evidence(), observed_at_utc=clock)
    with pytest.raises(ValueError, match="observation time"):
        replace(bound, observed_at_utc=clock - timedelta(microseconds=1))
