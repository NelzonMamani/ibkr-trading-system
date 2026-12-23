import csv
from datetime import timedelta
import io
import json
from zipfile import ZipFile

import pytest
from test_ross_level1_pressure import T, book
from src.strategies.ross_momentum.observation_pulse import decode_print, validated_print
from tools.ross.print_review import volume_links


def tick(ms, price, total):
    t = T + timedelta(milliseconds=ms)
    return decode_print(
        f"{price};5;{int(T.timestamp()) * 1000 + ms};{total};1;true", t
    )[0]


def test_print_pressure():
    def measure(total, ms):
        p = book(
            [
                ("rt_volume", tick(400, "1.02", 100)),
                ("rt_volume", tick(500, "1", total)),
            ]
        )
        return p.at(T + timedelta(milliseconds=ms), 100)["falling_prints"]

    assert measure(105, 600)
    assert not measure(105, 500)
    assert not measure(104, 600)
    assert not measure(100, 600)


def test_false_clock():
    data = json.loads(tick(400, "1", 100))
    with pytest.raises(ValueError):
        validated_print(json.dumps(data), T)


@pytest.mark.parametrize(
    "delay,stream,expected", [(500, 4, 1), (2001, 4, 0), (500, 3, 0)]
)
def test_link(delay, stream, expected):
    tape = book(
        [("rt_volume", tick(400, "1", 100)), ("raw_volume", 100), ("raw_volume", 100)]
    ).trial["tape"]
    for r in tape[-2:]:
        r.update(
            received_utc=(T + timedelta(milliseconds=400 + delay)).isoformat(),
            stream_id=stream,
        )
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=list(tape[0]))
    w.writeheader()
    w.writerows(tape)
    meta = dict(
        execution_allowed=False,
        quote_events_dropped=0,
        connection_epoch=1,
        quote_events=len(tape),
    )
    with ZipFile(io.BytesIO(), "w") as z:
        z.writestr("quote_events.csv", f.getvalue())
        out = volume_links(z, meta)
        assert out["counts"].get("matched_states", 0) == expected
        assert not out["unit_verified"]
