from collections import deque
from types import SimpleNamespace
from threading import RLock
from tools.ross.build_mdc7_focus import HEALTH


def test_offline_farm_notices_include_recovery_without_raw_message():
    scope = dict(stamp=lambda: "2026-12-22T22:00:00+00:00")
    exec(HEALTH, scope)
    send, drain = scope["record_feed_notice"], scope["drain_feed_notices"]
    api = SimpleNamespace(
        lock=RLock(),
        epoch=99,
        feed_notices=deque(maxlen=3),
        notice_overflow=0,
        active={42: dict(stream_id=42, con_id=100, symbol="VBIO")},
    )
    send(api, -1, 2103, (2103, "disconnected:usfarm"), {})
    send(api, -1, 2104, (123, 2104, "restored:usfarm"), {})
    send(api, 42, 354, (), dict(errorString="private"))
    rows = drain(api)
    assert rows["dropped"] == 0 and [r["code"] for r in rows["events"]] == [2103, 2104, 354]
    assert [r["farm"] for r in rows["events"]] == ["usfarm", "usfarm", None]
    assert rows["events"][0]["symbol"] is None and rows["events"][2]["symbol"] == "VBIO"
    assert "private" not in str(rows)
    assert drain(api) == dict(events=[], dropped=0)
    for _ in range(5):
        send(api, -1, 2103, (), dict(errorString="unavailable:DUK12345"))
    assert api.notice_overflow == 2 and all(x["farm"] is None for x in api.feed_notices)
    assert drain(api)["dropped"] == 2 and drain(api)["dropped"] == 0
