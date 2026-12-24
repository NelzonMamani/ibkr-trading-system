from datetime import datetime, timezone, timedelta
from tools.ross.level_replay import approach, at_signal, describe, levels, outcome


def test_frozen_levels():
    history = [(100, 1)]*18+[(97, 1), (99, 1)]
    before = levels(history)
    assert before["whole_dollar"] == 100
    assert before["sma20"] == 99.8
    assert before["rolling20_volume_weighted_close"] == 99.8
    touches = approach(history+[(100, 2)])
    assert {r["level"] for r in touches} == {"whole_dollar", "prior_close_high"}
    assert all(r["slowing"] and r["volume_rising"] for r in touches)
    assert not approach(history+[(100, 0)])


def test_only_closed_available_history():
    now = datetime(2026, 12, 23, 15, tzinfo=timezone.utc)
    end = int(now.timestamp())
    tape = {t: dict(received_utc=datetime.fromtimestamp(t+5, timezone.utc).isoformat(),
                    ohlc=[1,1,1,1], volume=1) for t in range(end-210, end+5, 5)}
    assert at_signal(tape, now)["state"] == "READY"
    tape[end-5]["received_utc"] = (now+timedelta(milliseconds=1)).isoformat()
    assert at_signal(tape, now)["state"] == "MISSING_BARS"


def test_missing_future_is_neither_success_nor_failure():
    assert outcome(100, [(101, 1), (100, 1), (99, 1)]) == "REJECTED"
    assert outcome(100, [(100, 1), (101, 1), (102, 1)]) == "HELD"
    assert outcome(100, [(100, 1), (100, 1), (102, 1)]) == "LATE_CROSS"
    assert outcome(100, [(100, 1), (101, 0), (102, 1)]) == "CENSORED"
    assert describe([dict(result="CENSORED", symbol="A")])["held_frequency"] is None


def test_prior_session_vwap_and_post_confirmation_move():
    from tools.ross.minute_levels import session_points
    # 100, 98 at weights 3:1 give a frozen 99.5 line before the approach.
    tape = {0:(100,3,100), 60:(98,1,98), 120:(99,500,99),
            180:(104,1,104), 240:(101,1,101), 300:(100,1,100)}
    row = next(session_points(tape, 0, 360))
    assert row["level"] == "rth_vwap" and row["cents"] == 99.5
    assert row["result"] == "HELD" and row["later_cents"] == -4
    assert next(session_points(tape,0,300))["result"] == "CENSORED"
    del tape[60]
    assert list(session_points(tape,0,360)) == []


def test_symbol_concentration():
    rows = [dict(symbol="X", result="HELD")]*3 + [dict(symbol="Y", result="NO_CROSS")]
    report = describe(rows)
    assert report["equal_symbol_rate"] == .5
    assert report["held_frequency"] == .75
    assert report["omit_one_symbol_range"] == [0,1]
