import json
import subprocess
import pytest
from scripts.certification import ross_clock_health as clock


def test_stripchart():
    lines = "Tracking host [127.0.0.1:123]\n15:10:39, +01.8026059s\n15:10:41, +01,8021584s\n15:10:43, -00.0003115s"
    assert clock.offsets(lines) == [1802.6059, 1802.1584, -.3115]
    assert not clock.offsets(lines.replace("+01,8021584s", "error"))
    assert not clock.offsets(lines + "\n15:10:45, +00.0000000s")


@pytest.mark.parametrize("a,b,jump,expected", [
    (1802, 1806, 0, "HIGH_OFFSET"), (-.65, 6.28, 0, "LOW_OFFSET"),
    (-250, -249, 0, "HIGH_OFFSET"), (100, 98, 0, "CHECK_OFFSET"),
    (0, 51, 0, "UNSTABLE"), (0, 0, -1800, "CLOCK_JUMP"),
    (float("nan"), 0, 0, "UNKNOWN"), (0, 0, 100, "CLOCK_JUMP")])
def test_limits(a, b, jump, expected):
    assert clock.classify(dict(zip(clock.SERVERS, [[a]*3, [b]*3])), jump) == expected


def test_outlier_missing_and_timeout(monkeypatch):
    x, y = clock.SERVERS
    assert clock.classify({x:[0]*3}, 0) == "UNKNOWN"
    assert clock.classify({x:[0]*3, y:[0,0,500]}, 0) == "UNSTABLE"
    def fail(cmd, **kwargs):
        assert cmd[1] == "/stripchart"
        raise subprocess.TimeoutExpired("probe", 18)
    monkeypatch.setattr(subprocess, "run", fail)
    assert clock.probe(x) == ([], "TIMEOUT")


def test_offline_roundtrip(tmp_path):
    record, last = clock.measure(reader=lambda s: ([1,2,3], "OK"))
    assert record["status"] == "LOW_OFFSET"
    path = clock.save(tmp_path, record)
    late, _ = clock.measure((last[0]-2, last[1]), reader=lambda s: ([1,2,3], "OK"))
    assert late["status"] == "CLOCK_JUMP"
    assert json.loads(path.read_text()) == record
    assert clock.next_delay(0) == 270
    assert clock.next_delay(270) == 300


def test_command_is_measurement_only_and_output_is_bounded(monkeypatch):
    def run(cmd, **kwargs):
        assert cmd[1:] == ["/stripchart", "/computer:time.windows.com", "/dataonly",
                           "/samples:3", "/period:2"]
        assert kwargs["timeout"] == 18
        return subprocess.CompletedProcess(cmd, 0, stdout=b"Private host\n" + b"15:10:39, +00.0010000s\n"*3)
    monkeypatch.setattr(subprocess, "run", run)
    assert clock.probe(clock.SERVERS[0]) == ([1.0, 1.0, 1.0], "OK")
    with pytest.raises(ValueError):
        clock.probe("other")


def test_synthetic_offset_recovery():
    x, y = clock.SERVERS
    before = {x:[1802.6,1802.2,1801.8], y:[1806.2,1805.1,1806.2]}
    after = {x:[-.6,-.3,-2.0], y:[6.6,6.2,5.9]}
    assert clock.classify(before, 0) == "HIGH_OFFSET"
    assert clock.classify(after, 0) == "LOW_OFFSET"
