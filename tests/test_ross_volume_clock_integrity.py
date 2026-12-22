from datetime import datetime, timedelta, timezone
from pathlib import Path
from runpy import run_path
from unittest import TestCase

replay = run_path(str(Path(__file__).resolve().parents[1] / "tools/ross/replay_mdc_evidence.py"))
opening = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)


def at(seconds):
    return opening + timedelta(seconds=seconds)


def history():
    return dict(symbol="ABC", con_id=1, kind="minute", state="COMPLETE", what="TRADES",
                bar_size="1 min", format_date=2, use_rth=0, requested_utc=at(181).isoformat(),
                ended_utc=at(183).isoformat(),
                items=[dict(date=str(int(at(s).timestamp())), volume="12", received_utc=at(182).isoformat())
                       for s in (0, 60, 120)])


class VolumeClocks(TestCase):
    def intervals(self, *updates):
        ticks = {("ABC", 1, 2): [(at(t), raw) for t, raw in updates]}
        return replay["tick_intervals"](ticks, [history()])

    def test_reset_inside_minute_then_recovery(self):
        clean, = self.intervals((59, 100), (90, 3), (119, 112), (179, 124))
        self.assertEqual(clean["start"], at(120).timestamp())
        self.assertEqual(clean["raw_delta"], "12")

    def test_reversed_and_conflicting_callbacks(self):
        self.assertFalse(self.intervals((119, 112), (59, 100)))
        self.assertFalse(self.intervals((59, 100), (59, 101), (119, 112)))
        self.assertTrue(self.intervals((59, 100), (59, 100), (119, 112)))

    def test_receipt_and_epoch_bounds(self):
        bars = [dict(symbol="ABC", con_id=1, kind="TRADES_5S", connection_epoch=3, request_id=2,
                     volume=1, start=int(at(i).timestamp()), received_utc=at(i+5).isoformat())
                for i in range(0, 60, 5)]
        h = history()
        units = replay["bar_units"]
        self.assertEqual(units(bars, [h], 3)["ABC/1"]["equal"], 1)
        self.assertFalse(units(bars, [dict(h, connection_epoch=2)], 3))
        h["items"][0]["received_utc"] = at(184).isoformat()
        self.assertFalse(units(bars, [h], 3))

    def test_session_dates_and_cutoff(self):
        h = history()
        d = dict(h, kind="daily", use_rth=1, format_date=1, bar_size="1 day",
                 items=[dict(date=at(-86400*i).strftime("%Y%m%d"), volume="100",
                             received_utc=at(182).isoformat()) for i in range(35)
                        if at(-86400*i).weekday() < 5])
        point = replay["volume_point"]
        result = point(d, h, "20261221")
        self.assertEqual(result["closed_through_utc"], at(180).isoformat())
        self.assertEqual(result["minute_request_lag_s"], 1)
        self.assertIsNone(point(d, dict(h, ended_utc=at(86400).isoformat()), "20261221"))
        d["items"].append(dict(d["items"][0], date="20261223"))
        self.assertIsNone(point(d, h, "20261221"))
