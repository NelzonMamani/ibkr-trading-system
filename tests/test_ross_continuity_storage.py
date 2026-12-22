"""Off-hours preparation must outlive temporary file locks."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from src.strategies.ross_momentum import session_preparation as prep


class ContinuityStorageTest(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "watch.json"
        self.p = prep.RossPreparation(self.path)
        self.fri = datetime(2026, 12, 18, 15, 59, tzinfo=prep.NY)
        self.p.observe(self.fri, ["A"], [], [])

    @patch.object(prep, "monotonic")
    def test_locked_file_retries_unchanged_latest_rankings_with_backoff(self, clock):
        clock.return_value = 10
        with patch.object(Path, "replace", side_effect=PermissionError) as publish:
            self.p.observe(self.fri, ["B"], [], ["B"])
            self.p.observe(self.fri, ["C"], ["C"], [])
            self.assertEqual(publish.call_count, 1)
            self.assertEqual(list(prep.RossPreparation(self.path)._rows), ["A"])
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            clock.return_value = 11
            self.p.observe(self.fri, ["C"], ["C"], [])
            clock.return_value = 12
            self.p.observe(self.fri, ["C"], ["C"], [])
            self.assertEqual(publish.call_count, 2)
        clock.return_value = 13
        self.p.observe(self.fri, ["C"], ["C"], [])
        self.assertEqual(list(prep.RossPreparation(self.path)._rows), ["B", "C", "A"])
        with patch.object(Path, "replace") as publish:
            self.p.observe(self.fri, ["C"], ["C"], [])
            publish.assert_not_called()

    @patch.object(prep, "monotonic")
    def test_weekend_flush_after_last_scan_and_cleanup_failure(self, clock):
        clock.return_value = 10
        with patch.object(Path, "replace", side_effect=PermissionError), \
                patch.object(Path, "unlink", side_effect=PermissionError):
            self.p.observe(self.fri, ["B"], [], ["B"])
        clock.return_value = 15
        worker = Mock()
        self.assertEqual(self.p.prepare(self.fri + timedelta(days=1), [], lambda: worker), ["B"])
        self.assertEqual(list(prep.RossPreparation(self.path)._rows), ["B", "A"])
