from datetime import datetime, timezone, timedelta
import json
from src.strategies.ross_momentum.observation_pulse import trade_print, Pulse
from src.strategies.ross_momentum.focus_bidask import paired_quote
from src.strategies.ross_momentum.observation_callbacks import QuoteJournal

T = datetime(2026, 12, 22, 15, tzinfo=timezone.utc)


def time_at(n):
    return (T + timedelta(seconds=n)).isoformat()


def book(n=0, ask="5.02", size="200"):
    return dict(
        stream=9,
        epoch=15,
        symbol="XYZ",
        con_id=3,
        received=time_at(n),
        second=int(T.timestamp() + n),
        sent=time_at(-8),
        bid="5",
        ask=ask,
        bid_size=size,
        ask_size="100",
        id=12,
    )


row = dict(
    stream_id=9,
    market_data_type=1,
    connection_epoch=15,
    symbol="XYZ",
    con_id=3,
    requested_utc=time_at(-10),
    market_data_type_received_utc=time_at(-9),
    bid_size="17",
    bid_size_received_utc=time_at(-1),
)


def test_preserve_raw_print():
    stamp = int(T.timestamp() * 1000) - 25
    payload = f"5.120;0;{stamp};12000;4.12;true"
    info = json.loads(trade_print(payload, T))
    assert info["size_raw"] == "0" and info["age_s"] == 0.025 and info["market_ms"] == stamp
    assert info["price"] == "5.120" and info["single"] is True
    for wrong in [
        None,
        "",
        payload + ";bad",
        payload.replace("5.120", "NaN"),
        payload.replace(str(stamp), "12"),
    ]:
        assert trade_print(wrong, T) is None


def test_clocks():
    result = paired_quote(row, book(), T)
    assert result["primary_bid_size"] == "17"
    assert result["primary_bid_size_received_utc"] == time_at(-1)
    assert result["bid_size_received_utc"] == result["ask_size_received_utc"] == time_at(0)


def test_record_size_at_same_price_without_conflating_receipts():
    journal = QuoteJournal(15)
    pulse = Pulse()
    for n, a, x in [(0, "5.02", "200"), (0.1, "5.03", "60"), (0.2, "5.02", "190"), (5, "5.02", "10")]:
        journal.record(row, "paired_book", json.dumps(book(n, a, x)), T + timedelta(seconds=n))
        pulse.observe(journal.drain())
    assert pulse.report(2) == dict(
        execution_allowed=False,
        complete_tape=False,
        counts=dict(
            paired=4,
            bid_smaller=1,
            bid_larger=1,
            bid_halved=1,
            spread_wider=1,
            spread_narrower=1,
            discontinuous=1,
        ),
        size_units="raw",
        comparison_window_s=2,
        focus_tail_requested_s=300,
    )


def test_no_comparison_after_invalid_receipt():
    journal = QuoteJournal(15)
    pulse = Pulse()
    for n, cid in [(0, 3), (0.1, 4), (0.2, 3)]:
        journal.record(
            row,
            "paired_book",
            json.dumps(dict(book(n, size=str(100 + n)), con_id=cid)),
            T + timedelta(seconds=n),
        )
    pulse.observe(journal.drain())
    assert pulse.totals == dict(paired=2, invalid=1)
