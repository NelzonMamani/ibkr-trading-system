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
