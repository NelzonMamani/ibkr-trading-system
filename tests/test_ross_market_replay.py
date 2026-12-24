import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from zipfile import ZipFile

import pytest

from tools.ross.market_replay import database, replay, save


def capture(path, start=0, epoch=1798027323616478300, allowed=False):
    with ZipFile(path, "w") as z:
        z.writestr("metadata.json", json.dumps(dict(
            execution_allowed=allowed, connection_epoch=epoch, ny_date="2026-12-23",
            capture_start_utc=f"2026-12-23T14:{start:02}:00+00:00",
            capture_end_utc=f"2026-12-23T14:{start+1:02}:00+00:00")))
        z.writestr("context.json", "[]")
        z.writestr("p01_evidence.jsonl", "")
        z.writestr("seconds.csv", "symbol,con_id,time_utc,rank\n")
        z.writestr("focus_bars.jsonl", '{"kind":"CHART_REVIEW","triggers":[{"event_id":"fake"}]}\n')
        z.writestr("engine2_triggers.csv", "should never be read")
    return path


def test_untrusted_decisions_and_rotation(tmp_path):
    a, b, c = [capture(tmp_path / str(i), i) for i in (0, 1, 4)]
    r = replay([c, b, a, b], "20261222")
    assert r == replay([a, b, c], "20261222")
    assert len(r["recordings"]) == 3 and r["segments"] == 2
    assert r["rows"] == [] and r["execution_allowed"] is False


def test_reject_execution_and_overlaps(tmp_path):
    a = capture(tmp_path / "a")
    with pytest.raises(ValueError, match="invalid recording"):
        replay([capture(tmp_path / "b", allowed=True)], "20261222")
    with pytest.raises(ValueError, match="overlapping"):
        replay([a, capture(tmp_path / "c", epoch=1798027323616478301)], "20261222")


def test_ledger(tmp_path):
    db = tmp_path / "db"
    report = dict(execution_allowed=False, rows=[])
    key = save(db, "baseline", report)
    assert save(db, "baseline", report) == key
    assert save(db, "variant", report) != key
    with closing(database(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ross_replay_v1").fetchone() == (2,)
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM ross_replay_v1")
    with pytest.raises(ValueError):
        save(db, "x", {"execution_allowed": True})


def test_refuses_other_database(tmp_path):
    db = tmp_path / "existing"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE inventory (id INTEGER)")
    original = db.read_bytes()
    with pytest.raises(ValueError):
        save(db, "x", {"execution_allowed": False})
    assert db.read_bytes() == original


def test_offline_child():
    source = """from tools.ross.market_replay import isolate
import os, socket
isolate()
assert os.environ['RUN_MODE'] == 'SIM'
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise AssertionError('network guard absent')
"""
    subprocess.run([sys.executable, "-c", source], check=True)


def test_stable_folder_and_retry(tmp_path):
    from tools.ross.market_replay import monitor
    from zipfile import BadZipFile
    seen = []
    first = capture(tmp_path / "1.zip")
    second = tmp_path / "2.zip"
    clock = iter(range(9))

    def sleep(_):
        if next(clock) == 5:
            capture(second, 1)

    def run(paths):
        seen.append(paths)
        if len(seen) == 1:
            raise BadZipFile

    with pytest.raises(StopIteration):
        monitor(tmp_path, 1, run, sleep)
    assert seen == [[first], [first], [first, second]]


@pytest.mark.parametrize("entry,bids,state", [
    (100, [(0.2, 99), (0.4, 98)], "CONFIRMED_FAILURE"),
    (99, [(1, 99), (2, 98), (3, 90)], "INITIAL_STOP"),
    (100, [(1, 99), (1, 98), (2, 100), (3, 121)], "TARGET"),
    (100, [(1, 99), (3.1, 98)], "COVERAGE_LOST"),
    (100, [(1, 99), (2, 90)], "INITIAL_STOP"),
    (100, [], "INSUFFICIENT_COVERAGE"),
    (99, [(n, 99) for n in range(2, 11, 2)], "NEVER_CONFIRMED"),
    (100, [(n, 100) for n in range(2, 11, 2)], "NO_FAILURE"),
])
def test_opening_probe(entry, bids, state):
    from datetime import datetime, timezone, timedelta
    from tools.ross.protection_study import opening_probe
    start = datetime.now(timezone.utc)
    result = opening_probe(start, entry, 100, 90, 100,
                           [(start+timedelta(seconds=s), price) for s, price in bids])
    assert result["state"] == state
    assert result["execution_allowed"] is False
    if state in ("COVERAGE_LOST", "INSUFFICIENT_COVERAGE"):
        assert result["exit_bid_cents"] is None
