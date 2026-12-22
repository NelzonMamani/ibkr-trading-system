"""Exercise the live pipeline selection branch offline without booting TWS."""
import ast
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from src.strategies.ross_momentum.session_preparation import NY, RossPreparation


class ActiveScannerContinuityTest(TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "src/core/orchestrator.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        manager = next(node for node in tree.body
                       if isinstance(node, ast.ClassDef) and node.name == "CoreOrchestrator")
        pipeline = next(node for node in manager.body
                        if isinstance(node, ast.FunctionDef) and node.name == "_run_manager_pipeline")
        loop = next(node for node in pipeline.body if isinstance(node, ast.For)
                    and isinstance(node.target, ast.Name) and node.target.id == "active_strategy")
        branch = next(node for node in loop.body if isinstance(node, ast.If)
                      and ast.unparse(node.test) == "active_strategy == strategy_key")
        cls.select = compile(ast.Module(body=[branch], type_ignores=[]), str(source), "exec")

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ross_continuity.json"
        self.when = datetime(2026, 12, 18, 15, 59, tzinfo=NY)
        self.manager = SimpleNamespace(_ross_prep=RossPreparation(self.path),
                                       run_mode="READ_ONLY", _mock_scanner_mode_enabled=lambda: False)
        self.cadence = SimpleNamespace(
            top_n=SimpleNamespace(symbols=["OTHER", "WATCH", "LEAD"], timestamp_utc=self.when),
            watchlist=SimpleNamespace(symbols=["STALE", "WATCH"], rows=[]),
            focus=SimpleNamespace(symbols=["LEAD"], rows=[]),
        )

    def scan(self, **overrides):
        scope = dict(self=self.manager, RunMode=SimpleNamespace(READ_ONLY="READ_ONLY"),
                     active_strategy="ross_momentum", strategy_key="ross_momentum",
                     strategy_payload={}, observations=[], selected_candidates=[],
                     scanner_payload_fresh=True, cycle_started_at=self.when, cadence=self.cadence)
        scope.update(overrides)
        exec(self.select, scope)

    def test_fresh_selected_scan_survives_restart(self):
        self.scan()
        restored = RossPreparation(self.path)
        self.assertEqual(list(restored._rows), ["LEAD", "WATCH", "OTHER"])
        self.assertEqual([row[1] for row in restored._rows.values()], [0, 1, 2])

    def test_no_mock_stale_unselected_or_non_read_only_observations(self):
        self.scan(scanner_payload_fresh=False)
        self.scan(cycle_started_at=self.when + timedelta(seconds=1))
        self.scan(active_strategy="other")
        self.scan(active_strategy="other", strategy_key="other")
        self.manager.run_mode = "PAPER"
        self.scan()
        self.manager.run_mode = "READ_ONLY"
        self.manager._mock_scanner_mode_enabled = lambda: True
        self.scan()
        self.assertFalse(self.path.exists())
