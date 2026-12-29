"""Round-trip the actual CSV field encodings through quote and volume decisions."""
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from research.ross_selection import sessions
from research.ross_selection.action_news import ingest
from research.ross_selection.review import FloatReceipts, News, evaluate_row, events, settings, stamp

TIME = '2026-12-29T16:00:00+00:00'
EPOCH = 73
FROZEN = stamp(TIME)
KEY = ('XYZ', 123, EPOCH, '15')


def sample(conflict, error, *, market='1', fresh=True):
    f = io.StringIO()
    writer = csv.writer(f)
    for field, raw in [('raw_volume',500), ('rt_volume',json.dumps(
            dict(volume_raw=500, market_ms=FROZEN//1000, fresh=fresh)))]:
        writer.writerow([1,TIME,EPOCH,'15','XYZ',123,TIME,field,raw,market,conflict,error])
    return events(f.getvalue().encode().splitlines(),EPOCH,{'XYZ'})


def decision(conflict, error, *, market='1', missing=False):
    dates, _, core = settings('2026-12-29',sessions.prior_sessions,sessions.session)
    q=dict(time_utc=TIME, market_data_type=market,feed_conflict=conflict,broker_error=error,
           stream_id='15',raw_volume='500',raw_volume_received_utc=TIME,state='LIVE',
           bid=1.25,ask=1.26,last_trade_epoch=FROZEN//1000000,
           last_trade_epoch_received_utc=TIME,bid_received_utc=TIME,ask_received_utc=TIME)
    if missing:
        q.update(raw_volume='',raw_volume_received_utc='')
    e=dict(symbol='XYZ',con_id=123,connection_epoch=EPOCH,execution_allowed=False,
           frozen_utc=TIME,volume_status='MISSING' if missing else 'UNCALIBRATED')
    cache=Mock()
    cache.lookup.return_value=(FROZEN,Decimal(100))
    return evaluate_row(1,dict(decision_uk=TIME),'RTH',e,q,dict(connection_epoch=EPOCH,
        ny_date='2026-12-29'),dates,core,cache,sample(conflict,error,market=market),FloatReceipts(),News())


class Flags(unittest.TestCase):
    def test_repeated_publication_keeps_first_available_clock(self):
        cache = FloatReceipts(require_receipts=True)
        cache.add(dict(symbol="XYZ", con_id=123, provider="FINVIZ", shares=1500000, received_utc=TIME))
        def action(at, ident):
            headline = dict(headline="XYZ announces offering", article_sha256=ident,
                            published_raw="2026-12-29T14:00:00+00:00")
            ingest(cache, {"batch": [dict(symbol="XYZ", con_id=123, received_utc=at,
                                           headlines=[headline])]})
        action("2026-12-29T16:01:00+00:00", "same")
        action("2026-12-29T15:00:00+00:00", "same")
        self.assertEqual(cache.resolve("XYZ", 123, FROZEN+60000000)[0], "STANDARD")
        action("2026-12-29T16:02:00+00:00", "new")
        self.assertEqual(cache.resolve("XYZ", 123, FROZEN+60000000)[0], "STANDARD")
        self.assertEqual(cache.resolve("XYZ", 123, FROZEN+120000000)[1], "ACTION_REVIEW")

    def test_explicit_false_is_not_a_conflict(self):
        for clear in (None, '', 'False', 'false', 'FALSE', '0', 0, False):
            with self.subTest(clear=clear):
                history=sample(clear,clear)
                self.assertEqual(history.last(KEY,FROZEN,0),(FROZEN,500))
                self.assertTrue(history.agrees(KEY,0,FROZEN,FROZEN,500))
                for missing in (True,False):
                    row=decision(clear,clear,missing=missing)
                    self.assertTrue(row['quote_valid'])
                    self.assertEqual((row['volume'],row['rvol']),(500,5))
                    self.assertFalse(row['execution_allowed'])

    def test_conflict_error_or_nonlive_remains_blocked(self):
        for conflict,error,market in [(True,'','1'),('1','','1'),('unknown','','1'),
                                      ('','162','1'),('','False','3'),('',True,'1')]:
            history=sample(conflict,error,market=market)
            self.assertFalse(history.events or history.rt)
            row=decision(conflict,error,market=market)
            self.assertFalse(row['quote_valid'])
            self.assertIsNone(row['volume'])
            self.assertIsNone(row['rvol'])

    def test_rt_freshness_requires_a_boolean(self):
        for flag in ('False',False,'true',1):
            self.assertFalse(sample('False','',fresh=flag).rt)


if __name__ == '__main__':
    unittest.main()
