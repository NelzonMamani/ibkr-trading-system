"""Synthetic HALT_RESUME receipt measurements; no broker request or authority."""

from dataclasses import FrozenInstanceError, asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal as D, localcontext

import pytest

from src.ibkr.historical_tick_receipt import (
    HaltResumeEvidenceReceipt,
    HistoricalBidAskTick,
    HistoricalLastTick,
    HistoricalTickReceipt,
)
from src.market_data.candidate_identity import CandidateIdentity
from src.setup_engine.setup_families.ross_families import HaltResumePattern
from src.strategies.ross_momentum.patterns.halt_resume_evidence import (
    measure_halt_resume_evidence,
)
from src.strategies.ross_momentum.patterns.pattern_inputs import (
    IndicatorSet,
    LevelSet,
    LiquidityContext,
    PatternInputs,
)
from src.strategies.strategy_contracts import SessionContext


BASE = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
IDENTITY = CandidateIdentity(
    "TEST", con_id=42, sec_type="STK", exchange="SMART", currency="USD",
)


def trade(ordinal, seconds, *, price="10.00", size="100", past=False,
          unreported=False, special=""):
    return HistoricalLastTick(
        42, 71, ordinal, int((BASE + timedelta(seconds=seconds)).timestamp()),
        D(price), D(size), past, unreported, "NASDAQ", special,
    )


def quote(ordinal, seconds, *, bid="9.99", ask="10.01", bid_size="80",
          ask_size="90", bid_past=False, ask_past=False):
    return HistoricalBidAskTick(
        42, 72, ordinal, int((BASE + timedelta(seconds=seconds)).timestamp()),
        D(bid), D(ask), D(bid_size), D(ask_size), bid_past, ask_past,
    )


def rows(*, resume=60):
    start = resume + (-resume) % 60
    trades = [
        trade(0, resume - 40),
        trade(1, resume - 30, price="0", size="0", past=True),
        trade(2, resume, price="0", size="0"),
    ]
    trades.extend(trade(len(trades), start + seconds) for seconds in range(0, 120, 10))
    trades.append(trade(len(trades), start + 120))
    quotes = [quote(index, start + seconds) for index, seconds in enumerate(range(1, 120, 10))]
    quotes.append(quote(len(quotes), start + 120))
    return trades, quotes


def reordinal(items):
    return tuple(replace(row, ordinal=index) for index, row in enumerate(items))


def receipt(trades=None, quotes=None, *, resume=60, cutoff=None):
    default_trades, default_quotes = rows(resume=resume)
    trades = reordinal(default_trades if trades is None else trades)
    quotes = reordinal(default_quotes if quotes is None else quotes)
    start = resume + (-resume) % 60
    cutoff = cutoff or BASE + timedelta(seconds=start + 180)
    complete = cutoff + timedelta(seconds=1)

    def captured(family, request_id, captured_rows):
        return HistoricalTickReceipt(
            status="COMPLETE",
            contract_identity=IDENTITY,
            client_id=17,
            connection_epoch=3,
            request_id=request_id,
            number_of_ticks=1000,
            what_to_show=family,
            use_rth=False,
            ignore_size=False,
            end_at_utc=cutoff,
            completed_at_utc=complete,
            done=True,
            received_count=len(captured_rows),
            rows=captured_rows,
        )

    return HaltResumeEvidenceReceipt(
        trades=captured("TRADES", 71, trades),
        bid_ask=captured("BID_ASK", 72, quotes),
    )


def test_measures_exact_two_minute_trade_liquidity_and_structure_without_authority(monkeypatch):
    def forbidden_request(*_args, **_kwargs):
        raise AssertionError("measurement must not request historical ticks")

    monkeypatch.setattr("ibapi.client.EClient.reqHistoricalTicks", forbidden_request)
    trades, quotes = rows()
    trades.insert(4, trade(4, 65, price="10.50", size="25"))
    quotes.insert(1, quote(1, 65, bid="9.98", ask="10.05", bid_size="9", ask_size="8"))
    measured = measure_halt_resume_evidence(receipt(trades, quotes))

    assert measured.contract_identity == IDENTITY
    assert (measured.trades_request_id, measured.bid_ask_request_id) == (71, 72)
    assert measured.halted_at_utc == BASE + timedelta(seconds=30)
    assert measured.resumed_at_utc == measured.first_clean_trade_at_utc == BASE + timedelta(seconds=60)
    assert (measured.halt_ordinal, measured.resume_ordinal, measured.first_clean_trade_ordinal) == (1, 2, 3)
    assert measured.window_start_at_utc == BASE + timedelta(seconds=60)
    assert measured.window_end_at_utc == BASE + timedelta(seconds=180)
    assert len(measured.buckets) == 12
    assert len(measured.minutes) == 2

    first = measured.buckets[0]
    assert (first.open, first.high, first.low, first.close, first.volume) == (
        D("10.00"), D("10.50"), D("10.00"), D("10.50"), D("125"),
    )
    assert (first.trade_count, first.quote_update_count, first.widest_spread,
            first.minimum_bid_size, first.minimum_ask_size) == (
        2, 2, D("0.07"), D("9"), D("8"),
    )
    early, late = measured.minutes
    assert (early.open, early.high, early.close, early.volume,
            early.trade_count, early.quote_update_count) == (
        D("10.00"), D("10.50"), D("10.00"), D("625"), 7, 7,
    )
    assert (late.volume, late.trade_count, late.quote_update_count) == (D("600"), 6, 6)
    assert early.buckets == measured.buckets[:6]
    assert late.buckets == measured.buckets[6:]
    for forbidden in ("trigger_level", "stop_level", "target_level", "quantity", "order"):
        assert not hasattr(measured, forbidden)
    with pytest.raises(FrozenInstanceError):
        measured.buckets = ()


def test_partial_reopening_minute_is_validated_but_not_measured():
    bound = receipt(resume=65)
    measured = measure_halt_resume_evidence(bound)
    assert measured.resumed_at_utc == BASE + timedelta(seconds=65)
    assert measured.window_start_at_utc == BASE + timedelta(seconds=120)
    assert measured.buckets[0].start_at_utc == BASE + timedelta(seconds=120)


def test_decimal_measurement_is_isolated_from_low_ambient_precision():
    trades, quotes = rows()
    exact_size = D("100000.000000000001")
    trades[3] = replace(trades[3], size=exact_size)
    trades.insert(4, trade(4, 65, size=str(exact_size)))
    quotes[0] = replace(
        quotes[0], bid=D("1.111111111111"), ask=D("1.234567890123"),
    )
    with localcontext(Context(prec=4)):
        measured = measure_halt_resume_evidence(receipt(trades, quotes))
    assert measured.buckets[0].volume == D("200000.000000000002")
    assert measured.buckets[0].widest_spread == D("0.123456779012")
    assert measured.minutes[0].volume == D("200500.000000000002")


def test_same_second_adjacent_halt_and_unhalt_markers_preserve_ordinal_order():
    trades, quotes = rows()
    trades[1] = replace(trades[1], time=int((BASE + timedelta(seconds=59)).timestamp()))
    trades[2] = replace(trades[2], time=int((BASE + timedelta(seconds=59)).timestamp()))
    measured = measure_halt_resume_evidence(receipt(trades, quotes))
    assert measured.halted_at_utc == measured.resumed_at_utc == BASE + timedelta(seconds=59)
    assert (measured.halt_ordinal, measured.resume_ordinal) == (1, 2)


def test_quote_in_unhalt_second_is_excluded_from_post_resume_liquidity():
    trades, quotes = rows()
    quotes.insert(
        0, quote(0, 60, bid="1.00", ask="9.00", bid_size="1", ask_size="1"),
    )
    measured = measure_halt_resume_evidence(receipt(trades, quotes))
    first = measured.buckets[0]
    assert first.quote_update_count == 1
    assert first.widest_spread == D("0.02")
    assert (first.minimum_bid_size, first.minimum_ask_size) == (D("80"), D("90"))


def test_unhalt_second_quote_cannot_complete_first_liquidity_bucket():
    trades, quotes = rows()
    quotes = [row for row in quotes
              if row.time != int((BASE + timedelta(seconds=61)).timestamp())]
    quotes.insert(0, quote(0, 60))
    with pytest.raises(ValueError, match="missing completed ten-second quote bucket"):
        measure_halt_resume_evidence(receipt(trades, quotes))


def test_strictly_later_quote_restores_first_liquidity_bucket():
    trades, quotes = rows()
    quotes = [row for row in quotes
              if row.time != int((BASE + timedelta(seconds=61)).timestamp())]
    quotes.insert(
        0, quote(0, 60, bid="1.00", ask="9.00", bid_size="1", ask_size="1"),
    )
    quotes.insert(
        1, quote(1, 65, bid="9.98", ask="10.04", bid_size="7", ask_size="6"),
    )
    measured = measure_halt_resume_evidence(receipt(trades, quotes))
    first = measured.buckets[0]
    assert first.quote_update_count == 1
    assert (first.widest_spread, first.minimum_bid_size, first.minimum_ask_size) == (
        D("0.06"), D("7"), D("6"),
    )


@pytest.mark.parametrize("earliest_seconds", [60, 65])
def test_saturated_quote_response_must_witness_before_window_left_edge(
    earliest_seconds,
):
    trades, _ = rows()
    quotes = [
        quote(index, earliest_seconds + index // 100)
        for index in range(1000)
    ]
    with pytest.raises(ValueError, match="window left boundary"):
        measure_halt_resume_evidence(receipt(trades, quotes))


def test_saturated_quote_response_with_pre_window_witness_is_complete():
    trades, quotes = rows()
    end_witness = quotes.pop()
    quotes.insert(0, quote(0, 59))
    quotes.extend(
        quote(0, 179) for _ in range(999 - len(quotes))
    )
    quotes.append(end_witness)
    measured = measure_halt_resume_evidence(receipt(trades, quotes))
    assert len(measured.buckets) == 12


def test_pattern_evaluation_remains_unconditionally_disabled_with_measurable_receipt():
    bound = receipt()
    measured = measure_halt_resume_evidence(bound)
    inputs = PatternInputs(
        symbol="TEST", timeframe="1m", candles=[],
        session_context=SessionContext.REGULAR,
        levels=LevelSet(), indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=None),
        halt_resume_receipt=bound, candidate_identity=IDENTITY,
        observed_at_utc=bound.completed_at_utc,
    )
    result = HaltResumePattern().evaluate(inputs)
    assert measured.minutes and not result.detected
    assert result.rejection_reason == "disabled_no_halt_tape_in_pattern_inputs"


def test_pattern_inputs_derives_bound_measurement_and_compact_diagnostics(monkeypatch):
    def forbidden_request(*_args, **_kwargs):
        raise AssertionError("measurement transport must not request historical ticks")

    monkeypatch.setattr("ibapi.client.EClient.reqHistoricalTicks", forbidden_request)
    bound = receipt()
    inputs = PatternInputs(
        symbol="TEST", timeframe="1m", candles=[],
        session_context=SessionContext.REGULAR,
        levels=LevelSet(), indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=None),
        halt_resume_receipt=bound, candidate_identity=IDENTITY,
        observed_at_utc=bound.completed_at_utc,
    )

    measured = inputs.halt_resume_measurement
    assert measured is not None
    assert measured.contract_identity == bound.contract_identity
    assert measured.client_id == bound.trades.client_id
    assert measured.connection_epoch == bound.trades.connection_epoch
    assert measured.trades_request_id == bound.trades.request_id
    assert measured.bid_ask_request_id == bound.bid_ask.request_id
    assert measured.cutoff_at_utc == bound.end_at_utc
    assert measured.completed_at_utc == bound.completed_at_utc
    assert asdict(inputs.halt_resume_diagnostics) == {
        "status": "MEASURED",
        "complete": True,
        "rejection_reason": None,
        "window_start_at_utc": measured.window_start_at_utc,
        "window_end_at_utc": measured.window_end_at_utc,
        "bucket_count": 12,
        "minute_count": 2,
    }
    result = HaltResumePattern().evaluate(inputs)
    assert result.setup_metadata == {
        "halt_resume_evidence": {
            "status": "MEASURED",
            "complete": True,
            "rejection_reason": None,
            "window_start_at_utc": measured.window_start_at_utc.isoformat(),
            "window_end_at_utc": measured.window_end_at_utc.isoformat(),
            "bucket_count": 12,
            "minute_count": 2,
        },
    }
    for forbidden in ("trigger_level", "stop_level", "target_level", "quantity", "order"):
        assert not hasattr(inputs.halt_resume_diagnostics, forbidden)
        assert forbidden not in result.setup_metadata["halt_resume_evidence"]
    with pytest.raises(FrozenInstanceError):
        inputs.halt_resume_diagnostics.complete = False
    with pytest.raises((TypeError, ValueError), match="init=False"):
        replace(inputs, halt_resume_measurement=measured)
    with pytest.raises((TypeError, ValueError), match="init=False"):
        replace(inputs, halt_resume_diagnostics=inputs.halt_resume_diagnostics)


def test_valid_but_unmeasurable_receipt_retains_explicit_fail_closed_diagnostic():
    trades, quotes = rows()
    trades = [row for row in trades
              if row.time != int((BASE + timedelta(seconds=100)).timestamp())]
    bound = receipt(trades, quotes)
    inputs = PatternInputs(
        symbol="TEST", timeframe="1m", candles=[],
        session_context=SessionContext.REGULAR,
        levels=LevelSet(), indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=None),
        halt_resume_receipt=bound, candidate_identity=IDENTITY,
        observed_at_utc=bound.completed_at_utc,
    )

    assert inputs.halt_resume_receipt is bound
    assert inputs.halt_resume_measurement is None
    assert inputs.halt_resume_diagnostics.status == "REJECTED"
    assert not inputs.halt_resume_diagnostics.complete
    assert inputs.halt_resume_diagnostics.rejection_reason == (
        "missing completed ten-second trade bucket"
    )
    result = HaltResumePattern().evaluate(inputs)
    assert result.rejection_reason == "disabled_no_halt_tape_in_pattern_inputs"
    assert result.setup_metadata == {
        "halt_resume_evidence": {
            "status": "REJECTED",
            "complete": False,
            "rejection_reason": "missing completed ten-second trade bucket",
            "window_start_at_utc": None,
            "window_end_at_utc": None,
            "bucket_count": 0,
            "minute_count": 0,
        },
    }


def test_missing_receipt_exposes_only_absent_non_authoritative_summary():
    inputs = PatternInputs(
        symbol="TEST", timeframe="1m", candles=[],
        session_context=SessionContext.REGULAR,
        levels=LevelSet(), indicators=IndicatorSet(),
        liquidity_context=LiquidityContext(spread=None),
    )
    result = HaltResumePattern().evaluate(inputs)
    assert inputs.halt_resume_measurement is None
    assert result.rejection_reason == "disabled_no_halt_tape_in_pattern_inputs"
    assert result.setup_metadata == {
        "halt_resume_evidence": {
            "status": "ABSENT",
            "complete": False,
            "rejection_reason": None,
            "window_start_at_utc": None,
            "window_end_at_utc": None,
            "bucket_count": 0,
            "minute_count": 0,
        },
    }


def test_trade_between_halt_and_unhalt_interrupts_the_marker_pair():
    trades, quotes = rows()
    trades.insert(2, trade(2, 40))
    with pytest.raises(ValueError, match="interrupts halt marker pair"):
        measure_halt_resume_evidence(receipt(trades, quotes))


@pytest.mark.parametrize("changes,match", [
    ({"unreported": True}, "unreported or special"),
    ({"special_conditions": "X"}, "unreported or special"),
    ({"price": D("100000.000000000001")}, "lossy historical trade price"),
])
def test_ambiguous_or_lossy_trade_fails_the_entire_measurement(changes, match):
    trades, quotes = rows()
    trades[3] = replace(trades[3], **changes)
    with pytest.raises(ValueError, match=match):
        measure_halt_resume_evidence(receipt(trades, quotes))


@pytest.mark.parametrize("changes,match", [
    ({"bid": D("0"), "bid_size": D("0")}, "unsupported historical bid price"),
    ({"ask": D("9.99")}, "non-executable historical quote"),
    ({"ask": D("9.98")}, "non-executable historical quote"),
    ({"ask_size": D("0")}, "unsupported historical ask size"),
    ({"bid_past_low": True}, "non-executable historical quote"),
    ({"ask_past_high": True}, "non-executable historical quote"),
    ({"ask": D("100000.000000000001")}, "lossy historical ask price"),
])
def test_non_executable_or_lossy_post_resume_quote_fails_closed(changes, match):
    trades, quotes = rows()
    quotes[0] = replace(quotes[0], **changes)
    with pytest.raises(ValueError, match=match):
        measure_halt_resume_evidence(receipt(trades, quotes))


@pytest.mark.parametrize("stream,missing,match", [
    ("trades", 100, "missing completed ten-second trade bucket"),
    ("quotes", 101, "missing completed ten-second quote bucket"),
    ("trades", 180, "trade tape does not witness"),
    ("quotes", 180, "quote tape does not witness"),
])
def test_each_bucket_and_each_stream_requires_its_own_end_witness(stream, missing, match):
    trades, quotes = rows()
    selected = trades if stream == "trades" else quotes
    selected[:] = [row for row in selected
                   if row.time != int((BASE + timedelta(seconds=missing)).timestamp())]
    with pytest.raises(ValueError, match=match):
        measure_halt_resume_evidence(receipt(trades, quotes))


def test_pre_resume_non_executable_quote_is_not_mislabeled_as_post_resume_liquidity():
    trades, quotes = rows()
    quotes.insert(0, quote(0, 50, bid="0", ask="0", bid_size="0", ask_size="0"))
    measured = measure_halt_resume_evidence(receipt(trades, quotes))
    assert measured.buckets[0].quote_update_count == 1


def test_wrong_type_and_cutoff_before_two_complete_minutes_fail_closed():
    with pytest.raises(ValueError, match="typed halt/resume evidence receipt"):
        measure_halt_resume_evidence({"done": True})

    trades, quotes = rows()
    trades.pop()
    quotes.pop()
    with pytest.raises(ValueError, match="cutoff precedes"):
        measure_halt_resume_evidence(receipt(
            trades, quotes, cutoff=BASE + timedelta(seconds=179),
        ))
