from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

from src.strategies.ross_momentum.observer_volume import prioritize_daily, record_volume_coverage


class VolumeSchedulingTest(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        self.contract = SimpleNamespace(symbol="XYZ", conId=1)
        self.leaders = [(2, self.contract)]
        self.meta = {"calibrations": {}}
        self.queue = [("news", self.contract, 2, "scan")]
        self.daily = [dict(kind="daily", request_id=10, symbol="XYZ", con_id=1,
                           state="COMPLETE", ended_utc=self.ago(120).isoformat())]
        self.frames = [(self.ago(i), {"XYZ": 1200}, ("XYZ", "20261218", 2000)) for i in (1, 0)]
        self.witnesses = {1: [dict(first_complete=dict(symbol="XYZ", con_id=1,
                               raw_volume_received_utc=self.ago(1).isoformat()))]}

    def ago(self, seconds):
        return self.at - timedelta(seconds=seconds)

    def schedule(self):
        prioritize_daily(self.leaders, self.queue, self.daily, self.witnesses,
                         self.frames, self.meta, self.at, "scan")

    def test_recheck_once_without_granting_calibration(self):
        self.schedule()
        self.schedule()
        self.assertEqual(self.queue.pop(0), ("daily", self.contract, 2, "scan"))
        self.schedule()
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(self.meta["calibrations"], {})
        self.assertEqual(self.meta["volume_rechecks"]["1"]["previous_request_id"], 10)

    def test_promote_existing_daily_without_duplication(self):
        self.daily.clear()
        self.queue.append(("daily", self.contract, 2, "old"))
        self.schedule()
        self.assertEqual(self.queue[0][-1], "old")
        self.assertEqual(len(self.queue), 2)
        self.assertNotIn("volume_rechecks", self.meta)

    def test_skip_ambiguous_stale_or_unsupported(self):
        for change in (lambda: self.leaders.append((1, self.contract)),
                       lambda: self.daily[0].update(state="PENDING"),
                       lambda: self.daily[0].update(ended_utc=self.ago(30).isoformat()),
                       lambda: self.frames[0][1].update(XYZ=1201),
                       lambda: self.witnesses.clear(),
                       lambda: self.witnesses[1][0]["first_complete"].update(con_id=99),
                       lambda: self.meta["calibrations"].update({"1": {}}),
                       lambda: self.meta.update(volume_rechecks=dict.fromkeys(range(5))),
                       lambda: setattr(self, "at", self.at + timedelta(seconds=5))):
            self.setUp()
            change()
            self.schedule()
            self.assertEqual(len(self.queue), 1)

    def test_coverage_preserves_missing_comparison(self):
        record_volume_coverage(self.meta, self.daily, self.witnesses, False)
        self.assertEqual(self.meta["volume_coverage"]["1"]["state"], "NO_VALID_LOCAL_COMPARISON")
        self.assertFalse(self.meta["volume_coverage"]["1"]["execution_allowed"])
        record_volume_coverage(self.meta, self.daily, {}, True)
        self.assertEqual(self.meta["volume_coverage"]["1"]["state"], "NO_FRESH_NATIVE_SAMPLE")


class CalibrationBarsTest(unittest.TestCase):
    def test_unrelated_fraction_kept_without_rounding(self):
        from src.strategies.ross_momentum.observer_volume import calibration_bars
        self.assertEqual(calibration_bars([dict(date="20261217", volume="6851.716204"),
                                           dict(date="20261218", volume="3500.00")]),
                         [["20261217", "6851.716204"], ["20261218", 3500]])

    def test_no_duplicate_or_damaged_history(self):
        from src.strategies.ross_momentum.observer_volume import calibration_bars
        first = dict(date="20261217", volume=500)
        for bad in (dict(first, volume="500.1"), dict(date="20260230", volume=2),
                    *(dict(date="20261218", volume=v) for v in ("NaN", True, "-1", "1e24", "1.0.1"))):
            with self.assertRaises(ValueError):
                calibration_bars([first, bad])
