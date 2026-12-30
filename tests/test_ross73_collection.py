"""Isolate the observer's fake broker from the rest of the repository suite."""
from pathlib import Path
import subprocess
import sys

import unittest


ROOT = Path(__file__).resolve().parents[1]


SCRIPTS = (
    'scripts/ross_readonly73/inventory_checks.py',
    'scripts/ross_readonly73/worker_checks.py',
    'scripts/ross_readonly73/rvol_worker_checks.py',
    'scripts/ross_readonly73/daily_checks.py',
    'scripts/ross_readonly73/storage_checks.py',
    'scripts/ross_readonly73/archive_checks.py',
    'research/ross_selection/checks.py',
    'research/ross_selection/feed_checks.py',
    'research/ross_selection/synthetic_checks.py',
    'research/ross_selection/window_experiment.py',
)


class OfflineCollection(unittest.TestCase):
    def test_collection_offline(self):
        for script in SCRIPTS:
            with self.subTest(script=script):
                outcome = subprocess.run([sys.executable, '-I', '-B', str(ROOT / script)],
                                         cwd=ROOT, timeout=60, capture_output=True, text=True)
                self.assertEqual(outcome.returncode, 0, outcome.stdout + outcome.stderr)


if __name__ == '__main__':
    unittest.main()
