"""Synthetic checks only. No broker, login or repository history required."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1])]
from research.ross_selection.adv_cache import AdvCache
from research.ross_selection.sessions import prior_sessions
from src.scanner import ross_readonly_rvol as daily
import worker


class Discovery(unittest.TestCase):
    def setUp(self):
        self.t = datetime.fromisoformat('2026-12-29T23:59:59+00:00')
        self.dates = prior_sessions(self.t.date())
        self.book = daily.VolumeBook(prior_sessions)
        self.row = dict(symbol='TEST', con_id=26)
        self.send('request', 1, method='reqMktData')
        self.send('quote', 1, tick=8, value=1_000_200, market_data_type=1, callback='tickSize')

    def send(self, kind, rid, **fields):
        self.book.record(dict(self.row, request_id=rid, utc=self.t.isoformat(), kind=kind, **fields))

    def hist(self, *, dates=None, end=True, accepted=True):
        self.send('request', 2, method='reqHistoricalData', bar_size='1 day', what='TRADES', use_rth=1)
        for day in dates or self.dates:
            self.send('history', 2, bar_time=day, volume=2000)
        if end:
            self.send('history_end', 2, accepted=accepted)

    def read(self, t=None):
        return self.book.measure('TEST',26,t or self.t)

    def test_no_guess_at_five(self):
        self.hist()
        self.assertEqual(self.read()['source'], 'THRESHOLD_UNCERTAIN')
        self.assertIsNone(self.read()['rvol'])

    def test_no_partial_denominator(self):
        self.hist(dates=self.dates[:-1]+['20261229'])
        self.assertEqual(self.read()['source'], 'NO_ADV')

    def test_no_failed_or_duplicate(self):
        self.hist(accepted=False)
        self.assertIsNone(self.read()['rvol'])
        self.send('history_end', 2)
        self.assertIsNone(self.read()['rvol'])

    def test_duplicate_day_invalidates_request(self):
        self.hist(dates=self.dates+self.dates[:1])
        self.assertIsNone(self.read()['rvol'])

    def test_exact_cache_dates_and_unit_conflict(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)/'review'
            folder.mkdir()
            db = AdvCache(folder/'supplements.sqlite')
            try:
                self.book.lookup = worker.volume_book(Path(tmp)/'worker_00001').lookup
                self.hist()
                row = dict(symbol='TEST', con_id=26, requested_utc=self.t.isoformat(),
                           state='COMPLETE', what='TRADES', use_rth=1, bar_size='1 day')
                def record(delta, shares):
                    end = (self.t+timedelta(seconds=delta)).isoformat()
                    row.update(ended_utc=end, items=[dict(date=d, volume=shares, received_utc=end) for d in self.dates])
                    self.assertTrue(db.record(row,self.dates,0))
                record(1,200020)
                self.assertIsNone(self.read()['rvol'])
                point = self.read(self.t+timedelta(seconds=2))
                self.assertEqual(point['source'],'MDC_SHARES')
                self.assertAlmostEqual(point['rvol'],1_000_200/200020)
                self.assertEqual(point['rvol_band'],'STANDARD')
                record(3,2000)
                self.assertEqual(self.read(self.t+timedelta(seconds=4))['source'],'UNIT_CONFLICT')
                self.assertIsNone(self.read(self.t+timedelta(hours=6))['rvol'])
            finally:
                db.close()

    def test_no_late_or_invalid_volume(self):
        self.book.lookup = lambda *args: 200020
        self.assertIsNone(self.read(self.t-timedelta(microseconds=1))['rvol'])
        self.t += timedelta(seconds=10)
        self.send('quote',1,tick=8,value=-1,market_data_type=1,callback='tickSize')
        self.assertEqual(self.read()['age_s'],10)
        self.send('quote',1,tick=8,value=999999,market_data_type=1,callback='tickSize')
        self.assertEqual(self.read()['source'],'THRESHOLD_UNCERTAIN')

    def test_fail_closed_for_other_sdk_and_preserve_authority(self):
        with patch.object(daily, '_active', None):
            daily.install(self.book, lambda t:'AH', sdk='other', endpoint=worker.ENDPOINT)
            context = dict(self.row, rvol=77, rvol_20d=None, rvol_20d_reason='UNVERIFIED',
                           intraday_history_end_received=True, adv20_volume_basis={'unit':'UNKNOWN'})
            daily.project(context, read_only=True, now=self.t)
            self.assertEqual(context['readonly_rvol']['source'],'UNMEASURED_SDK')
            self.assertIsNone(context['rvol'])
            self.assertEqual(context['adv20_volume_basis'],{'unit':'UNKNOWN'})
            self.assertEqual(context['rvol_20d_reason'],'UNVERIFIED')
            self.assertIsNone(context['rvol_20d'])

    def test_no_prep_phase_backfill(self):
        facts=worker.selection_facts(dict(self.row,rvol=99,avg_volume_20d=100,rvol_qualification_usable=True),daily=True)
        self.assertIsNone(facts['rvol'])
        self.assertIsNone(facts['avg_volume_20d'])
        self.assertFalse(facts['rvol_execution_usable'])
        self.assertFalse(facts['rvol_qualification_usable'])


if __name__=='__main__':
    unittest.main()
