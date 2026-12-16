"""Synthetic IBKR historical TRADES receipts. No acquisition or entry."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from src.setup_engine.setup_families.ross_families import HaltResumePattern

AT = datetime(2026, 12, 14, 15, tzinfo=timezone.utc)
START = int(AT.timestamp())
REQUEST = dict(con_id=42, request_id=71, what_to_show="TRADES", done=True,
               received_count=4, observed_at=AT + timedelta(minutes=6))


def tick(i, seconds, *, marker=False, past=False):
    return dict(con_id=42, request_id=71, ordinal=i, time=START + seconds,
                price=D(0 if marker else 10), size=D(0 if marker else 100),
                pastLimit=past, unreported=False, specialConditions="")


TAPE = (tick(0, -1), tick(1, 0, marker=True, past=True),
        tick(2, 300, marker=True), tick(3, 300))


def measure(tape=TAPE, **changes):
    return HaltResumePattern._offline_halt_episode(tape, **(REQUEST | changes))


def test_marker_pair_and_first_reported_trade_preserve_same_second_order():
    resume = AT + timedelta(minutes=5)
    assert measure() == (AT, resume, resume)
    assert measure(TAPE + (tick(4, 310),), received_count=5) == (AT, resume, resume)


@pytest.mark.parametrize("changes", [
    dict(done=False), dict(done=1), dict(what_to_show="BID_ASK"), dict(request_id=True),
    dict(con_id=43), dict(received_count=3), dict(observed_at=AT),
    dict(observed_at=AT.replace(tzinfo=None)), dict(observed_at=AT + timedelta(days=1)),
])
def test_request_binding(changes):
    with pytest.raises(ValueError):
        measure(**changes)


@pytest.mark.parametrize("i,changes", [
    (0, dict(time=START - 86400)), (1, dict(con_id=43)), (1, dict(request_id=72)),
    (1, dict(ordinal=True)), (2, dict(ordinal=3)), (1, dict(pastLimit=1)),
    (1, dict(pastLimit=False)), (2, dict(pastLimit=True)), (2, dict(time=START)),
    (3, dict(time=START + 299)), (3, dict(time=True)), (3, dict(size=D("NaN"))),
    (3, dict(unreported=0)), (3, dict(unreported=True)), (3, dict(specialConditions="X")),
    (3, dict(price=D("Infinity"))), (3, dict(size=D(0))), (1, dict(price=False)),
    (2, dict(size=D(10))), (2, dict(price=D(10), size=D(100))),
])
def test_tick_integrity(i, changes):
    with pytest.raises(ValueError):
        measure(TAPE[:i] + (TAPE[i] | changes,) + TAPE[i+1:])


@pytest.mark.parametrize("tape", [
    TAPE[:-1], TAPE[:1], TAPE[:2] + TAPE[3:],
    TAPE + (tick(4, 315, marker=True, past=True),),
    TAPE + (tick(4, 315, marker=True, past=True), tick(5, 335, marker=True), tick(6, 336)),
])
def test_missing_or_ambiguous_episode(tape):
    with pytest.raises(ValueError):
        measure(tape, received_count=len(tape))


def candles(tape, **changes):
    return HaltResumePattern._offline_resume_candles(
        tape, **(REQUEST | dict(received_count=len(tape), observed_at=AT + timedelta(minutes=8))
                 | changes))


def replay(seconds):
    return TAPE + tuple(tick(i, s) for i, s in enumerate(seconds, 4))


def test_completed_minute_preserves_trade_order_and_excludes_boundary_print():
    tape = list(replay([300, 309, 310, 320, 330, 340, 350, 360]))
    tape[4].update(price=D("9.50"), size=D("1.25"))
    tape[5].update(price=D("10.50"))
    tape[-1].update(price=D("99"))
    bars = candles(tuple(tape))
    assert [b.timestamp for b in bars] == [AT + timedelta(seconds=s) for s in range(300, 360, 10)]
    first = bars[0]
    assert (first.open, first.high, first.low, first.close, first.volume) == (
        10, 10.5, 9.5, 10.5, 201.25)
    assert all(b.volume == 100 and b.high == 10 for b in bars[1:])


def test_partial_reopening_minute_excluded_even_with_prints():
    tape = list(replay(range(360, 421, 10)))
    tape[2] = tape[2] | dict(time=START + 301)
    tape[3] = tape[3] | dict(time=START + 301, price=D("99"))
    bars = candles(tuple(tape))
    assert bars[0].timestamp == AT + timedelta(minutes=6)
    assert all(b.high == 10 for b in bars)


@pytest.mark.parametrize("missing", range(310, 361, 10))
def test_no_interpolation_or_wall_clock_completion(missing):
    with pytest.raises(ValueError):
        candles(replay(s for s in range(310, 361, 10) if s != missing))


@pytest.mark.parametrize("changes", [
    {"price": D("1e9999")}, {"size": D("1e-500")},
    {"price": D("10000000000.000000001")}, {"request_id": 72},
    {"price": D(0), "size": D(0), "pastLimit": True},
])
def test_bad_trade_or_second_halt_invalidates_window(changes):
    tape = replay(range(310, 361, 10))
    with pytest.raises(ValueError):
        candles(tape[:5] + (tape[5] | changes,) + tape[6:])


QUOTES = tuple(dict(con_id=42, request_id=72, ordinal=i, time=START + s,
                    bid=D("9.99"), ask=D("10.01"), bid_size=D(80), ask_size=D(90),
                    bidPastLow=False, askPastHigh=False)
               for i, s in enumerate([300, 309, 310, 320, 330, 340, 350, 360]))


def liquidity(quotes=QUOTES, **changes):
    tape = replay(range(310, 361, 10))
    return HaltResumePattern._offline_resume_liquidity(
        tape, quotes=quotes, quote_request=dict(con_id=42, request_id=72, done=True,
            what_to_show="BID_ASK", ignore_size=False, received_count=len(quotes)) | changes,
        **(REQUEST | dict(received_count=len(tape))))


def test_quote_extrema_are_bucket_local_and_boundary_is_only_a_witness():
    quotes = [row.copy() for row in QUOTES]
    quotes[1] = quotes[1] | dict(ask=D("10.05"), bid_size=D(9))
    quotes[2] = quotes[2] | dict(ask_size=D(7))
    quotes[-1] = quotes[-1] | dict(ask=D("20"))
    result = liquidity(tuple(quotes))
    assert tuple(r[0] for r in result) == candles(replay(range(310, 361, 10)))
    assert result[0][1:] == (2, D(".06"), D(9), D(90))
    assert result[1][1:] == (1, D(".02"), D(80), D(7))
    assert result[-1][1:] == (1, D(".02"), D(80), D(90))


@pytest.mark.parametrize("changes", [
    dict(request_id=71), dict(request_id=True), dict(what_to_show="TRADES"),
    dict(done=1), dict(con_id=41), dict(received_count=7),
    dict(ignore_size=True), dict(ignore_size=0), dict(ignore_size=None),
    dict(ignoreSize=True), dict(observed_at=AT)])
def test_quote_capture_identity(changes):
    with pytest.raises(ValueError):
        liquidity(**changes)


@pytest.mark.parametrize("changes", [
    dict(con_id=43), dict(request_id=71), dict(ordinal=1), dict(time=START+308),
    dict(time=START+320), dict(time=START+361), dict(bid=D("10.02")),
    dict(bid=D("10.01")), dict(ask=D("NaN")), dict(bid=True), dict(ask_size=D(0)),
    dict(bid_size=D("Infinity")), dict(askPastHigh=True), dict(bidPastLow=0)])
def test_bad_quote_or_missing_bucket_never_forward_fills(changes):
    with pytest.raises(ValueError):
        liquidity(QUOTES[:2] + (QUOTES[2] | changes,) + QUOTES[3:])


def test_quote_end_requires_own_witness():
    with pytest.raises(ValueError):
        liquidity(QUOTES[:-1])


def test_missing_size_update_policy_rejected():
    tape = replay(range(310, 361, 10))
    with pytest.raises(ValueError):
        HaltResumePattern._offline_resume_liquidity(
            tape, quotes=QUOTES, quote_request=dict(con_id=42, request_id=72, done=True,
                what_to_show="BID_ASK", received_count=len(QUOTES)),
            **(REQUEST | dict(received_count=len(tape))))


def test_size_only_update_can_set_both_minima():
    quotes = QUOTES[:1] + (QUOTES[1] | dict(bid_size=D(1), ask_size=D(2)),) + QUOTES[2:]
    assert liquidity(quotes)[0][1:] == (2, D(".02"), D(1), D(2))


def partial_reopening_liquidity(quotes=None):
    tape = list(replay(range(360, 421, 10)))
    tape[2] = tape[2] | dict(time=START + 301)
    tape[3] = tape[3] | dict(time=START + 301)
    if quotes is None:
        quote_seconds = (301, 309, 360, 370, 380, 390, 400, 410, 420)
        quotes = tuple(dict(con_id=42, request_id=72, ordinal=i, time=START + second,
                            bid=D("9.99"), ask=D("10.01"), bid_size=D(80),
                            ask_size=D(90), bidPastLow=False, askPastHigh=False)
                       for i, second in enumerate(quote_seconds))
    return HaltResumePattern._offline_resume_liquidity(
        tuple(tape), quotes=quotes, quote_request=dict(
            con_id=42, request_id=72, done=True, what_to_show="BID_ASK",
            ignore_size=False, received_count=len(quotes)),
        **(REQUEST | dict(received_count=len(tape), observed_at=AT + timedelta(minutes=8))))


def test_partial_reopening_quote_minute_is_validated_but_excluded():
    rows = partial_reopening_liquidity()
    assert tuple(row[0].timestamp for row in rows) == tuple(
        AT + timedelta(seconds=second) for second in range(360, 420, 10))
    assert tuple(row[1] for row in rows) == (1, 1, 1, 1, 1, 1)


def test_quote_before_resumption_marker_is_rejected():
    quote_seconds = (300, 309, 360, 370, 380, 390, 400, 410, 420)
    quotes = tuple(dict(con_id=42, request_id=72, ordinal=i, time=START + second,
                        bid=D("9.99"), ask=D("10.01"), bid_size=D(80), ask_size=D(90),
                        bidPastLow=False, askPastHigh=False)
                   for i, second in enumerate(quote_seconds))
    with pytest.raises(ValueError, match="invalid BID_ASK time"):
        partial_reopening_liquidity(quotes)


def paired_tape():
    tape = [row.copy() for row in replay(range(310, 421, 10))]
    quotes = [row.copy() for row in QUOTES]
    for s in range(370, 421, 10):
        quotes.append(QUOTES[-1] | dict(ordinal=len(quotes), time=START + s))
    return tape, quotes


def structure(tape, quotes):
    return HaltResumePattern._offline_resume_structure(
        tuple(tape), quotes=tuple(quotes), quote_request=dict(
            con_id=42, request_id=72, done=True, what_to_show="BID_ASK",
            ignore_size=False, received_count=len(quotes)),
        **(REQUEST | dict(received_count=len(tape), observed_at=AT + timedelta(minutes=8))))


def test_two_minute_structure_distinguishes_wick_from_close_and_keeps_size_drop():
    tape, quotes = paired_tape()
    tape[4].update(price=D("10.50"))
    tape[9].update(price=D("10.60"), size=D("1.2"))
    tape[10].update(price=D("9.80"))
    tape[14].update(price=D("10.10"))
    tape[15].update(price=D("99"))
    quotes[7].update(bid_size=D(1))
    quotes[-1].update(ask=D(99))
    (first, early), (second, late) = structure(tape, quotes)
    assert first.timestamp == AT + timedelta(minutes=5)
    assert second.timestamp == AT + timedelta(minutes=6)
    assert (first.high, first.close, first.volume) == (10.5, 10, 600)
    assert (second.open, second.high, second.low, second.close, second.volume) == (
        10.6, 10.6, 9.8, 10.1, 501.2)
    assert len(early) == len(late) == 6
    assert min(row[3] for row in early) == 80
    assert late[0][3] == 1
    assert max(row[2] for row in late) == D(".02")


@pytest.mark.parametrize("stream", [0, 1])
@pytest.mark.parametrize("missing", range(360, 421, 10))
def test_structure_requires_both_second_minute_streams_and_end_witness(stream, missing):
    pair = paired_tape()
    rows = pair[stream]
    rows[:] = [row for row in rows if row["time"] != START + missing]
    for i, row in enumerate(rows):
        rows[i] = row | dict(ordinal=i)
    with pytest.raises(ValueError):
        structure(*pair)


def test_minute_total_must_round_trip_even_when_each_bucket_does():
    tape, quotes = paired_tape()
    tape[9].update(size=D("1000000000000000"))
    tape[10].update(size=D("0.001"))
    with pytest.raises(ValueError, match="lossy minute volume"):
        structure(tape, quotes)


@pytest.mark.parametrize("field,value", [("price", D("1e9999")), ("size", D("1e-500"))])
@pytest.mark.parametrize("offset", [0, 5])
def test_unsupported_trade_cannot_witness_minute_completion(field, value, offset):
    tape = replay([310, 320, 330, 340, 350, 360 + offset])
    with pytest.raises(ValueError, match="unsupported trade precision"):
        candles(tape[:-1] + (tape[-1] | {field: value},))


def test_partial_reopening_trade_is_validated_even_when_excluded():
    tape = list(replay(range(360, 421, 10)))
    tape[2] = tape[2] | dict(time=START + 301)
    tape[3] = tape[3] | dict(time=START + 301, size=D("1e-500"))
    with pytest.raises(ValueError, match="unsupported trade precision"):
        candles(tuple(tape))


def test_unrepresentable_price_cannot_witness_completion():
    tape = replay(range(310, 361, 10))
    price = D("100000.000000000001")
    assert float(price) == 100000.0
    with pytest.raises(ValueError, match="lossy historical trade price"):
        candles(tape[:-1] + (tape[-1] | dict(price=price),))


@pytest.mark.parametrize("index", [0, -1])
def test_bid_ask_spread_cannot_disappear_in_sdk_price_representation(index):
    bid, ask = D("100000.000000000001"), D("100000.000000000002")
    assert bid < ask and float(bid) == float(ask)
    quotes = list(QUOTES)
    quotes[index] = quotes[index] | dict(bid=bid, ask=ask)
    with pytest.raises(ValueError, match="lossy BID_ASK price"):
        liquidity(tuple(quotes))


def test_precise_quote_sizes_remain_decimal():
    size = D("100000.000000000001")
    quotes = tuple(row | dict(bid_size=size, ask_size=size) for row in QUOTES)
    assert liquidity(quotes)[0][3:] == (size, size)
