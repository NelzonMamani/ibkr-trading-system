"""Insert a real, private Core run with no Unix password database or TWS access."""
from contextlib import closing, redirect_stdout
import io
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parents[1])]
from ross73 import Blocked, calendar, profile
from worker import Guard, check_storage


def verify():
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        guard = Guard(folder)
        sys.addaudithook(guard.audit)
        with patch.dict(os.environ, profile(folder, calendar()), clear=True), patch.dict(sys.modules, pwd=None):
            with redirect_stdout(io.StringIO()):
                from scripts.certification import pr1040_real_readonly_runtime_observation_adapter as adapter
                adapter.apply_readonly_runtime_overrides(adapter.build_safe_readonly_env())
                check_storage(folder)
            with closing(sqlite3.connect(folder/'runtime.sqlite3')) as db:
                records = db.execute('SELECT user, run_mode, effective_run_mode FROM runs').fetchall()
                if records != [('RossReadOnly73', 'READ_ONLY', 'READ_ONLY')]:
                    raise AssertionError('Expected exactly one isolated observation')
                if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise AssertionError('Storage integrity check failed')
            try:
                check_storage(folder)
            except Blocked as exc:
                if str(exc) != 'UNSAFE_STORAGE_PATH':
                    raise
            else:
                raise AssertionError('Existing database accepted')
            if guard.native_count or guard.attempts or guard.failed:
                raise AssertionError('Network or write path used during storage check')


if __name__ == '__main__':
    verify()
