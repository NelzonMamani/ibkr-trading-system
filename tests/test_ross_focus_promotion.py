from threading import RLock
from types import SimpleNamespace

from tools.ross.build_mdc7_focus import FOCUS_CONTEXT, PROMOTION


def test_promotion_is_paced_and_respects_fallback():
    scope = {}
    exec(PROMOTION, scope)
    refresh = scope["refresh_focus"]
    cancelled = []
    api = SimpleNamespace(active={11: dict(bid=1), 12: dict(rt_requested=True),
                                  13: dict(broker_error=354), 14: dict(ask=2)},
                          lock=RLock(), cancelMktData=cancelled.append)
    streams = SimpleNamespace(api=api, ids={i: i+10 for i in range(1, 5)},
                              rt_disabled=set(), cool={})
    group = {1: (27, None), 2: (1, None), 3: (2, None), 4: (28, None)}
    assert not refresh(streams, group, 1)
    group.update({1: (3, None), 4: (4, None)})
    assert refresh(streams, group, 2)
    assert cancelled == [11] and streams.next_send == 2.06
    assert 11 not in api.active and 1 not in streams.ids
    assert not refresh(streams, group, 3)
    streams.rt_disabled.add(1)
    assert refresh(streams, group, 4)
    assert cancelled == [11, 14]
    assert set(api.active) == {12, 13}


def test_project_check_distinguishes_unavailable_workers(tmp_path):
    import hashlib
    from pathlib import Path
    from tools.ross.build_mdc7_focus import PROJECT_CHECK

    scope = dict(hashlib=hashlib, Path=Path)
    exec(PROJECT_CHECK, scope)
    check = scope["project_issue"]
    profile = dict.fromkeys(("news", "float"), hashlib.sha256(b"ok\n").hexdigest())
    assert check("", profile) == "PROJECT_NOT_SUPPLIED"
    assert check("relative", profile) == "PROJECT_NOT_ABSOLUTE"
    assert check(tmp_path, profile) == "PROJECT_PYTHON_MISSING"
    python = tmp_path / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    folder = tmp_path / "src/strategies/ross_momentum"
    folder.mkdir(parents=True)
    for lane in profile:
        assert check(tmp_path, profile) == lane.upper() + "_BRIDGE_MISSING"
        worker = folder / f"observer_{lane}_bridge.py"
        worker.write_bytes(b"changed")
        assert check(tmp_path, profile) == lane.upper() + "_BRIDGE_MISMATCH"
        worker.write_bytes(b"ok\r\n")
    assert check(tmp_path, profile) is None


def test_promotions_share_bounded_context_and_never_duplicate():

    requests = []
    scope = dict(start_float=lambda api, contract: requests.append(contract.conId))
    exec(FOCUS_CONTEXT, scope)
    queue = scope["queue_focus_context"]
    api = SimpleNamespace(targets={}, display_symbols={8}, pending=[])
    stock = SimpleNamespace(symbol="XYZ", conId=8)
    for rank in (None, True, 0, 6):
        assert not queue(api, rank, stock, "scan")
    assert queue(api, 5, stock, "scan")
    assert not queue(api, 1, stock, "later")
    assert not queue(api, 1, SimpleNamespace(symbol="ABC", conId=8), "later")
    assert [item[0] for item in api.pending] == ["issuer", "news"]
    assert requests == [8]
    for cid in range(10, 21):
        assert queue(api, 2, SimpleNamespace(symbol="A"+str(cid), conId=cid), "scan")
    assert len(requests) == 12 and len(api.pending) == 35
    assert not queue(api, 1, SimpleNamespace(symbol="EXTRA", conId=99), "scan")


def test_context_preparation_reserves_budget_for_focus():
    scope = dict(start_float=lambda api, contract: None)
    exec(FOCUS_CONTEXT, scope)
    queue = scope["queue_focus_context"]
    api = SimpleNamespace(targets={}, display_symbols=set(), pending=[], prepared_ids=set())
    stock = lambda n: SimpleNamespace(symbol=f"T{n}", conId=n)
    assert queue(api, 6, stock(1), "scan", standby=True)
    assert not queue(api, 7, stock(2), "scan", standby=True)
    api.pending.clear()
    assert queue(api, 7, stock(2), "scan", standby=True)
    api.pending.clear()
    assert not queue(api, 6, stock(3), "scan", standby=True)
    assert not queue(api, 1, stock(1), "scan")
    assert queue(api, 1, stock(3), "scan")


def test_project_lane_failure_is_isolated(tmp_path):
    import hashlib
    from pathlib import Path
    from tools.ross.build_mdc7_focus import PROJECT_CHECK
    ns = dict(hashlib=hashlib, Path=Path)
    exec(PROJECT_CHECK, ns)
    python = tmp_path / ".venv/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.touch()
    folder = tmp_path / "src/strategies/ross_momentum"
    folder.mkdir(parents=True)
    profile = dict.fromkeys(("float", "news"), hashlib.sha256(b"ok\n").hexdigest())
    (folder / "observer_float_bridge.py").write_bytes(b"ok\r\n")
    (folder / "observer_news_bridge.py").write_bytes(b"wrong")
    assert ns["worker_status"](tmp_path, profile) == dict(float="VERIFIED", news="NEWS_BRIDGE_MISMATCH")


def test_daily_exports_use_actual_uk_interval(tmp_path):
    import shutil
    import zipfile
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from tools.ross.build_mdc7_focus import DAILY_OUTPUT

    scope = dict(datetime=datetime, UK=ZoneInfo("Europe/London"), zipfile=zipfile, shutil=shutil)
    exec(DAILY_OUTPUT, scope)
    scope["daily_event"] = lambda *a, **kw: None
    for i, (start, end, reason, expected) in enumerate([
        ("12-23T15:00:00", "12-23T15:00:35.682", "LOW_SPACE",
         "20261223_15-00-00_to_15-00-35_LOW_SPACE"),
        ("06-23T22:58:01", "06-23T23:00:00", "ROTATE",
         "20260623_23-58-01_to_20260624_00-00-00")
    ]):
        target = tmp_path / f"archive_{i}.zip"
        member = "engine3_management.csv"
        with zipfile.ZipFile(target, "w") as z:
            z.writestr(member, b"symbol\r\nTEST\r\n")
        scope["daily_reports"](target, dict(run="run", capture_start_utc=f"2026-{start}+00:00",
                                           capture_end_utc=f"2026-{end}+00:00", end_reason=reason))
        path = tmp_path / "Engine3_SIM" / f"{expected}_UK_run_{i}_{member}"
        assert path.read_bytes() == b"symbol\r\nTEST\r\n"


def test_subscription_audit_tracks_intent_and_bounds_metadata():
    from datetime import datetime, timezone
    clock = datetime(2026, 12, 23, tzinfo=timezone.utc)
    scope = dict(now=lambda: clock)
    exec(PROMOTION, scope)
    audit = dict(events=[], dropped=0)
    row = dict(stream_id=12, con_id=7, symbol="XYZ", rt_requested=False, secret="omit")
    api = SimpleNamespace(active={12: row}, lock=RLock(), stream_audit=audit,
                          cancelMktData=lambda i: None)
    streams = SimpleNamespace(api=api, ids={7: 12}, rt_disabled=set(), cool={})
    assert scope["refresh_focus"](streams, {7: (1, None)}, 1)
    event, = audit["events"]
    assert event["action"] == "PROMOTE_RT" and event["stream_id"] == 12
    assert event["rank"] == 1 and "secret" not in event
    audit["events"] *= 1024
    scope["stream_event"](api, row, "REQUEST")
    assert audit["dropped"] == 1 and len(audit["events"]) == 1024


def test_standby_minute_uses_only_idle_slots_outside_scheduled_rounds():
    ns = {}
    exec(FOCUS_CONTEXT, ns)
    api = SimpleNamespace(prepared_ids={6, 7}, targets={6: "X", 7: "Y"},
                          pending=[], context={}, round=1)
    leaders = [(7, SimpleNamespace(symbol="Y", conId=7)), (6, SimpleNamespace(symbol="X", conId=6))]

    def tick(elapsed=120):
        ns["standby_minute"](api, leaders, elapsed, "scan")

    for elapsed in (0, 265, 290, 295, 720):
        tick(elapsed)
        assert not api.pending
    api.pending.append(("daily", None, 1, "scan"))
    tick()
    assert len(api.pending) == 1
    api.pending.clear()
    api.context[1] = dict(kind="issuer", state="PENDING")
    tick()
    assert not api.pending
    api.context.clear()
    for cid in (6, 7):
        tick()
        kind, contract, rank, _ = api.pending.pop()
        assert kind == "minute" and contract.conId == rank == cid
        api.context[cid] = dict(kind=kind, con_id=cid, state="COMPLETE")
    tick()
    assert not api.pending
