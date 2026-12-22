import io
import unittest
from zipfile import ZipFile

from src.strategies.ross_momentum.observation_callbacks import callback_quality


HEADER = ("sequence,received_utc,connection_epoch,stream_id,symbol,con_id,requested_utc,"
          "field,value,market_data_type,feed_conflict,broker_error\n")
BASE = "2026-12-21T09:00:"
EPOCH = 1797843599000000000


def event(n, sec, field="bid", stream=1, ticker="ABC", feed=1):
    return (f"{n},{BASE}{sec}+00:00,{EPOCH},{stream},{ticker},10,{BASE}00+00:00,"
            f"{field},10,{feed},,\n")


def measure(*rows, **kwargs):
    meta = dict(connection_epoch=EPOCH, capture_start_utc=BASE+"00Z", capture_end_utc=BASE+"10Z",
                quote_events=len(rows), quote_events_dropped=0, execution_allowed=False)
    meta.update(kwargs)
    with ZipFile(io.BytesIO(), "w") as z:
        z.writestr("quote_events.csv", HEADER+"".join(rows))
        return callback_quality(z, meta, "ABC", 10)


class CallbackTests(unittest.TestCase):
    def test_side_gaps_exclude_resubscription(self):
        d = measure(event(1,"01"), event(2,"02","ask"), event(3,"03.5"),
                    event(4,"09",stream=2), event(5,"10.000123","ask",stream=2))
        self.assertEqual(d["status"], "RECORDED")
        self.assertFalse(d["execution_allowed"])
        self.assertEqual(d["sides"]["bid"], dict(updates=3, max_gap_s=2.5, gaps_over_2s=1))
        self.assertIsNone(d["sides"]["ask"]["max_gap_s"])

    def test_segment_drops(self):
        d = measure(event(2,"01"), event(4,"02"), quote_events_dropped=3)
        self.assertEqual((d["status"], d["trailing_drops"]), ("DROPPED", 1))
        self.assertEqual(measure(event(1,"01"), quote_events=2)["status"], "INVALID")

    def test_integrity_across_symbols(self):
        for bad in (event(1,"02"), event(3,"02"), event(2,"00"), event(2,"11"),
                    event(2,"02",ticker="OTHER"), event(2,"02",stream=2,ticker="OTHER").replace(str(EPOCH),"9"),
                    event(2,"02").replace("02+00:00","02"), "junk"):
            with self.subTest(bad=bad):
                self.assertEqual(measure(event(1,"01"),bad)["status"], "INVALID")

    def test_missing_and_non_live(self):
        with ZipFile(io.BytesIO(), "w") as z:
            self.assertEqual(callback_quality(z, {}, "ABC", 10)["status"], "UNAVAILABLE")
            self.assertEqual(callback_quality(z, {"quote_events":0}, "ABC", 10)["status"], "MISSING")
        self.assertEqual(measure(event(1,"01",ticker="XYZ"))["status"], "NO_TARGET_QUOTES")
        d = measure(event(1,"01",feed=3))
        self.assertEqual((d["status"], d["rejected_quotes"]), ("DEGRADED", 1))
