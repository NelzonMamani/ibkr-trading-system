"""Exercise the real launcher, guard and event tap without Git, an SDK or TWS."""
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
MODULE = 'src/scanner/ross_readonly_rvol.py'
sys.path[:0] = [str(HERE), str(ROOT)]
import ross73
import worker
from worker_checks import fake_sdk
from research.ross_selection.sessions import prior_sessions
from src.scanner import ross_readonly_rvol as native_rvol


class ArchiveChecks(unittest.TestCase):
    def extract(self, *, wrong_comment=False, altered=False):
        body = (ROOT / MODULE).read_bytes()
        self.assertRegex(ross73.REV, r'^[0-9a-f]{40}$')
        self.assertEqual(worker.REV, ross73.REV)

        def archive(cmd, **kwargs):
            self.assertIn('--no-replace-objects', cmd)
            self.assertEqual(cmd[cmd.index('-o')+2:], [ross73.REV, 'src', 'scripts/certification'])
            with zipfile.ZipFile(cmd[cmd.index('-o')+1], 'w') as z:
                z.comment = b'unrelated' if wrong_comment else ross73.REV.encode()
                z.writestr('src/core/orchestrator.py', '# offline fixture')
                z.writestr(MODULE, body + (b'\n# changed source\n' if altered else b''))
            return NS(returncode=0)

        with patch.object(ross73.subprocess, 'run', side_effect=archive) as git:
            with ross73.source(ROOT) as extracted:
                self.assertEqual((extracted / MODULE).read_bytes(), body)
            git.assert_called_once()

    def test_pinned_module(self):
        self.extract()

    def test_reject_changed_archive_comment(self):
        with self.assertRaises(ross73.Blocked):
            self.extract(wrong_comment=True)

    def test_reject_changed_module_under_matching_revision(self):
        with self.assertRaises(ross73.Blocked):
            self.extract(altered=True)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        # Already the next day in UTC, still 29 December in New York.
        return cls(2026, 12, 30, 0, 10, tzinfo=timezone.utc)


class VolumeChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name) / 'worker_00001'
        folder.mkdir()
        self.guard = guard = worker.Guard(folder)
        guard.expected = 'DUK12345'
        guard.observation = worker.Observation(guard, ross73.calendar()['coverage']['days'])
        self.addCleanup(guard.observation.stream.close)
        self.book = guard.observation.rvol_book = worker.volume_book(folder)
        clock = patch.object(worker, 'datetime', Clock)
        clock.start()
        self.addCleanup(clock.stop)
        sdk, native = fake_sdk()
        guard.install(sdk, native)
        self.client = native()
        self.client._lock = threading.RLock()
        self.client._historical_states = {12: dict(status='COMPLETE_BARS', end_received=True)}
        guard.open = True
        self.client.connect(*ross73.ENDPOINT[:3])
        worker.validate_account(self.client, guard.expected)
        guard.authorized = True
        self.asset = NS(symbol='XYZ', conId=123)

    def daily(self, use_rth=1):
        self.client.reqHistoricalData(12, self.asset, '', '50 D', '1 day', 'TRADES', use_rth, 1, False, [])
        for day in sorted(prior_sessions(date(2026, 12, 29))):
            bar = NS(date=day, open=1, high=2, low=1, close=2, volume=10_000)
            self.client.historicalData(12, bar)

    def market(self):
        self.client.reqMktData(13, self.asset)
        self.client.marketDataType(13, 1)
        self.client.tickSize(13, 5, Decimal(6_000_000))

    def value(self, cid=123):
        return self.book.measure('XYZ', cid, Clock.now(timezone.utc))

    def test_after_hours_live_volume_and_completed_daily_lots(self):
        self.daily()
        self.market()
        self.client.tickSize(13, 8, Decimal(6_000_000))
        self.assertIsNone(self.value()['rvol'])
        self.client.historicalDataEnd(12, '', '')
        value = self.value()
        self.assertGreater(float(value['rvol']), 5.99)
        self.assertAlmostEqual(float(value['rvol_upper']), 6.0)
        self.assertEqual(value['source'], 'ROSS73_LOT_BOUND')
        self.assertFalse((self.guard.run.parent / 'review').exists())
        self.assertIsNone(self.value(cid=456)['rvol'])
        rows = [json.loads(s) for s in (self.guard.run / 'events.jsonl').read_text().splitlines()]
        self.assertEqual(rows[0]['use_rth'], 1)
        self.assertEqual(rows[0]['phase'], 'AH')
        self.assertEqual(self.guard.attempts, 0)
        self.assertNotIn(self.guard.expected, str(rows))

    def test_daily_projection_replaces_legacy_phase_only_in_read_only(self):
        self.daily()
        self.client.historicalDataEnd(12, '', '')
        self.market()
        self.client.tickSize(13, 8, Decimal(6_000_000))
        original = dict(symbol='XYZ', con_id=123, instrument_type='STK', currency='USD',
                        rvol=20000, rvol_phase=20000, execution_eligible=True)
        phase = lambda t: worker.observation_phase(t, self.guard.observation.days)
        with patch.object(native_rvol, '_active', None):
            native_rvol.install(self.book, phase, sdk=native_rvol.LEGACY, endpoint=ross73.ENDPOINT)
            row = original.copy()
            native_rvol.project(row, read_only=False, now=Clock.now())
            self.assertEqual(row, original)
            native_rvol.project(row, read_only=True, now=Clock.now())
            self.assertEqual(row['rvol'], self.value()['rvol'])
            self.assertEqual(row['readonly_rvol']['rvol_band'], 'STANDARD')
            self.assertEqual(row['readonly_rvol']['phase'], 'AH')
            self.assertIsNone(row['rvol_phase'])
            self.assertFalse(row['execution_eligible'])
            batch = NS(rows=[row], symbols=['XYZ'], timestamp_utc=Clock.now())
            core = NS(run_once=lambda: None, _trace_event=lambda *a: None,
                      _strategy_cadence_state={'ross_momentum': NS(top_n=batch)})
            self.guard.observation.attach_core(core)
            core.run_once()
            events = (self.guard.run / 'events.jsonl').read_text().splitlines()
            point, = [event for event in map(json.loads, events) if event['kind'] == 'selection']
            self.assertEqual(point['rvol'], self.value()['rvol'])
            self.assertEqual(point['con_id'], self.asset.conId)
            self.assertEqual(point['rvol_source'], 'ROSS73_LOT_BOUND')
            self.assertEqual(point['rvol_band'], 'STANDARD')
            self.assertFalse(point['rvol_execution_usable'])
            self.assertIsNone(point['premarket_volume'])

    def test_only_live_cumulative_tick_eight(self):
        self.daily()
        self.client.historicalDataEnd(12, '', '')
        self.market()
        self.assertIsNone(self.value()['rvol'])
        self.client.tickSize(99, 8, Decimal(6_000_000))
        self.assertIsNone(self.value()['rvol'])
        with self.assertRaisesRegex(worker.Blocked, 'NONLIVE_DATA_TYPE'):
            self.client.marketDataType(13, 3)

    def test_rejected_history_end_cannot_seed_or_reopen_volume(self):
        self.daily()
        self.market()
        self.client.tickSize(13, 8, Decimal(6_000_000))
        state = self.client._historical_states[12]
        state.update(status='TIMEOUT', end_received=False)
        self.client.historicalDataEnd(12, '', '')
        self.assertIsNone(self.value()['rvol'])
        rows = (self.guard.run / 'events.jsonl').read_text().splitlines()
        self.assertIs(json.loads(rows[-1])['accepted'], False)
        state.update(status='COMPLETE_BARS', end_received=True)
        self.client.historicalDataEnd(12, '', '')
        self.assertIsNone(self.value()['rvol'])

    def test_reject_non_rth_history(self):
        self.daily(use_rth=0)
        self.client.historicalDataEnd(12, '', '')
        self.market()
        self.client.tickSize(13, 8, Decimal(6_000_000))
        self.assertIsNone(self.value()['rvol'])


if __name__ == '__main__':
    unittest.main()
