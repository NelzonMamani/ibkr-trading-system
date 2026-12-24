from concurrent.futures import Future
import hashlib
import json
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.strategies.ross_momentum import observer_enrichment as worker


class EnrichmentTests(unittest.TestCase):
    def setUp(self):
        self.capture = worker.ResearchCapture({}, 71, offline=True)
        self.addCleanup(self.capture.close)
        self.row = dict(symbol="XYZ", con_id=1, rank=1)
        self.api = SimpleNamespace(epoch=71, lock=Lock(), float_results=[self.row],
                                   context={1: dict(self.row, kind="issuer", state="COMPLETE",
                                                    items=[dict(name="XYZ Inc")])})

    def tick(self, now, left=180):
        self.capture.tick(self.api, [self.row], left, clock=lambda: now)

    def test_scheduling_and_sealed_bucket(self):
        late = Future()
        late.set_running_or_notify_cancel()
        failed = Future()
        failed.set_exception(TimeoutError())
        with patch.object(self.capture.pool, "submit", side_effect=[late, failed]) as submit:
            self.tick(0, 20)
            self.api.epoch = 72
            self.tick(1)
            self.assertFalse(submit.called)
            self.api.epoch = 71
            self.tick(2)
            self.tick(16)
            self.assertEqual(submit.call_count, 1)
            self.tick(17)
            self.tick(18)
            self.assertEqual(submit.call_count, 2)
            sealed = self.capture.seal()
            self.capture.rotate()
            late.set_result(("late", []))
            self.assertEqual(self.capture.seal(), [])
            self.assertEqual([r["state"] for r in sealed], ["INCOMPLETE_AT_SEAL", "WORKER_ERROR"])

    def test_cross_source_match_requires_integrity(self):
        name = "{A} * XYZ signs deal"
        item = dict(headline=name, headline_sha256=hashlib.sha256(name.encode()).hexdigest(),
                    article_sha256="a"*64)
        candidate = dict(self.row, ibkr_headlines=[item, dict(item, headline_sha256="bad", article_sha256="b"*64)])
        row = dict(self.row, headlines=[dict(headline="xyz signs deal"), dict(headline="xyz denies deal")])
        worker._join_headlines([candidate], [row])
        self.assertEqual([i["matching_ibkr_ids"] for i in row["headlines"]], [["a"*64], []])

    def test_reject_foreign_contract_or_authority(self):
        bridge = Path(worker.__file__).with_name("observer_news_bridge.py")
        profile = dict(root=str(bridge.parents[3]), python="python",
                       news=hashlib.sha256(bridge.read_bytes()).hexdigest())
        for cid, allowed in [(2, False), (1, True)]:
            output = [dict(self.row, con_id=cid, execution_allowed=allowed, state="REVIEW")]
            with patch.object(worker.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(output))):
                with self.assertRaises(ValueError):
                    worker.invoke(profile, "news", [self.row])


def test_prepared_news_batch_prioritizes_focus_and_requires_issuer():
    api = SimpleNamespace(epoch=1, lock=Lock(), prepared_ids={6}, float_results=[], context={})
    rows = [dict(symbol=f"T{i}", con_id=i, rank=i) for i in (7, 6, 1)]
    for row in rows:
        api.context[row["rank"]] = dict(row, state="COMPLETE", kind="issuer",
                                        items=[dict(name="Issuer")])
    capture = worker.ResearchCapture({}, 1, offline=True)
    try:
        with patch.object(capture.pool, "submit", return_value=Future()) as submit:
            for t in (0, 16, 17):
                capture.tick(api, rows, 100, clock=lambda: t)
            assert submit.call_count == 1
            assert [c["con_id"] for c in submit.call_args.args[2]] == [1, 6]
    finally:
        capture.close()


def test_timeout_retry_is_bounded_and_focus_only():
    row = dict(symbol="XYZ", con_id=1, rank=6)
    api = SimpleNamespace(epoch=1, lock=Lock(), prepared_ids={1}, float_results=[row],
                          context={1: dict(row, kind="issuer", state="COMPLETE",
                                           items=[dict(name="Issuer")])})
    capture = worker.ResearchCapture({}, 1, offline=True)
    failed = Future()
    failed.set_exception(TimeoutError())
    try:
        with patch.object(capture.pool, "submit", return_value=failed) as submit:
            for t in (0, 1, 16, 17, 48):
                capture.tick(api, [row], 100, clock=lambda: t)
            assert submit.call_count == 2
            row["rank"] = 5
            for t in (49, 50, 81, 82):
                capture.tick(api, [row], 100, clock=lambda: t)
            assert submit.call_count == 4
            assert len(capture.retried) == 2 and not capture.timeout_retry
            capture.rotate()
            assert not capture.retried
    finally:
        capture.close()


def test_disabled_bridge_cannot_run_even_on_timeout_retry():
    capture = worker.ResearchCapture(dict(enabled=["news"]), 1, offline=True)
    row = dict(symbol="XYZ", con_id=1, rank=1)
    api = SimpleNamespace(epoch=1, lock=Lock(), float_results=[row],
                          context={1: dict(row, kind="issuer", state="COMPLETE",
                                           items=[dict(name="Issuer")])})
    try:
        with patch.object(capture.pool, "submit", return_value=Future()) as submit:
            capture.tick(api, [row], 100, clock=lambda: 0)
            capture.tick(api, [row], 100, clock=lambda: 16)
            assert submit.call_count == 1 and submit.call_args.args[1] == "news"
        with unittest.TestCase().assertRaises(ValueError):
            worker.invoke(capture.profile, "float", [row])
    finally:
        capture.close()


def test_query_slots_rotate_without_changing_stock_rank():
    from src.strategies.ross_momentum.observer_news_bridge import collect
    from src.news.issuer_rss_queries import operational_queries
    from src.news.news_intelligence_contract import NewsCandidate
    rows = [dict(symbol=f"T{i}", issuer=f"Issuer {i}", con_id=i, rank=i) for i in range(1, 8)]
    history = {}
    for seq, expected in enumerate(([1, 2, 3, 4], [1, 5, 6, 7], [1, 2, 3, 4])):
        worker._schedule_queries(rows, history, seq)
        got = collect(rows, network_allowed=False)
        assert [r["rank"] for r in got] == list(range(1, 8))
        assert all(not r["execution_allowed"] for r in got)
        queries = operational_queries([NewsCandidate(symbol=r["symbol"], company_name=r["issuer"],
                                      priority_rank=r["query_priority"]) for r in got])
        assert [q["query_issuers"][0] for q in queries[:4]] == [f"T{i}" for i in expected]


def test_rotation_preserves_issuer_fairness():
    c = worker.ResearchCapture({}, 71, offline=True)
    rows = [dict(symbol=f"T{i}", con_id=i, rank=i) for i in range(1, 8)]
    api = SimpleNamespace(epoch=71, lock=Lock(), float_results=[], prepared_ids={6, 7},
                          context={i: dict(r, kind="issuer", state="COMPLETE",
                                           items=[dict(name="Issuer")]) for i, r in enumerate(rows)})
    try:
        with patch.object(c.pool, "submit", side_effect=lambda *args: Future()) as submit:
            for n, expected in enumerate(({1,2,3,4}, {1,5,6,7}, {1,2,3,4})):
                c.rotate()
                for t in (0, 16):
                    c.tick(api, rows, 180, clock=lambda: n*900+t)
                assert {r["rank"] for r in submit.call_args.args[2] if r["query_priority"] <= 4} == expected
                c.seal()
    finally:
        c.close()
