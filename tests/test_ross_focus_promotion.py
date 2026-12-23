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
