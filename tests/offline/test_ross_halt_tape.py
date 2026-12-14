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
