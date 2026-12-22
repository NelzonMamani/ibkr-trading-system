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

    def test_preparation_does_not_hide_one_current_retry(self):
        self.meta["capture_start_utc"] = self.ago(180).isoformat()
        self.daily[0]["requested_utc"] = self.ago(125).isoformat()
        prep = dict(self.daily[0], request_id=9, requested_utc=self.ago(190).isoformat(),
                    ended_utc=self.ago(170).isoformat())
        old = dict(prep, request_id=8, requested_utc=self.ago(1000).isoformat())
        self.daily.extend([prep, old])
        self.schedule()
        self.assertEqual(self.queue.pop(0)[0], "daily")
        self.assertEqual(self.meta["volume_rechecks"]["1"]["previous_request_id"], 10)
        self.schedule()
        self.assertEqual(len(self.queue), 1)
        self.assertEqual(self.meta["calibrations"], {})

    def test_preparation_alone_or_ambiguous_current_requests_cannot_retry(self):
        for variant in ("old", "pending", "duplicate", "missing", "future", "inverted"):
            with self.subTest(variant=variant):
                self.setUp()
                self.meta["capture_start_utc"] = self.ago(180).isoformat()
                row = self.daily[0]
                if variant != "missing":
                    row["requested_utc"] = self.ago(125).isoformat()
                if variant == "old":
                    row["requested_utc"] = self.ago(190).isoformat()
                elif variant == "pending":
                    self.daily.append(dict(row, request_id=9, state="PENDING",
                                           requested_utc=self.ago(190).isoformat()))
                elif variant == "duplicate":
                    self.daily.append(dict(row, request_id=11))
                elif variant == "future":
                    row["ended_utc"] = self.ago(-2).isoformat()
                elif variant == "inverted":
                    row["requested_utc"] = self.ago(100).isoformat()
                self.schedule()
                self.assertEqual(len(self.queue), 1)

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


class ContextTimingTest(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        self.stock = SimpleNamespace(symbol="ABC", conId=42)
        self.pending = [("daily", self.stock, 1, "scan")]
        self.queued = {}
        self.sample = dict(symbol="ABC", con_id=42, raw_volume_received_utc=self.at.isoformat())

    def pick(self, elapsed, sample=None, ready=()):
        from src.strategies.ross_momentum.observer_volume import next_context_index
        witnesses = {42: [dict(first_complete=sample)]} if sample else {}
        return next_context_index(self.pending, witnesses, ready, elapsed, self.at, self.queued)

    def test_late_addition_does_not_stall_news_or_candles(self):
        for kind in ("news", "minute", "ten_second", "issuer"):
            self.pending[1:] = [(kind, self.stock, 1, "scan")]
            self.assertEqual(self.pick(295), 1)
        self.assertEqual(self.pick(296, self.sample), 0)
        self.assertEqual(self.pick(325), 0)

    def test_deadline_and_segment_end(self):
        for begin, deadline in ((0, 95), (295, 325), (590, 620), (810, 820)):
            self.queued.clear()
            self.assertIsNone(self.pick(begin))
            self.assertIsNone(self.pick(deadline - 1))
            self.assertEqual(self.pick(deadline), 0)

    def test_wrong_or_stale_tick_cannot_jump_queue(self):
        self.pending.append(("minute", self.stock, 1, "scan"))
        for change in (dict(con_id=41), dict(symbol="BAD"), dict(raw_volume_received_utc="bad"),
                       *(dict(raw_volume_received_utc=(self.at + timedelta(seconds=i)).isoformat())
                         for i in (-3, 1))):
            self.assertEqual(self.pick(295, dict(self.sample, **change), {42}), 1)
        self.pending.pop()
        self.assertEqual(self.pick(295, ready={42}), 0)


class ArchiveTimingTest(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from runpy import run_path
        script = Path(__file__).resolve().parents[1] / "tools/ross/Ross_V5_Summary.py"
        module = run_path(str(script))
        self.check, self.align = module["_volume_clock"], module["_daily_alignment"]
        self.at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        self.row = dict(state="LIVE", raw_volume="100.0", market_data_type="1",
                        requested_utc=self.at.isoformat(), time_utc=self.at.isoformat(),
                        last_trade_epoch=str(int(self.at.timestamp())),
                        raw_volume_received_utc=self.at.isoformat(),
                        last_trade_epoch_received_utc=self.at.isoformat())

    def test_reject_inconsistent_clocks(self):
        self.assertEqual(self.check(self.row), ("TIMING_ELIGIBLE", self.at))
        for key, value, reason in (
                ("last_trade_epoch", "broken", "INVALID_CLOCK"),
                ("raw_volume", "100.5", "NOT_POSITIVE_WHOLE"),
                ("market_data_type", "3", "FEED_UNUSABLE"),
                ("time_utc", self.at.replace(tzinfo=None).isoformat(), "INVALID_CLOCK"),
                ("time_utc", (self.at + timedelta(seconds=3)).isoformat(), "TRADE_TOO_OLD")):
            self.assertEqual(self.check(dict(self.row, **{key: value})), (reason, None))
        earlier = (self.at - timedelta(milliseconds=1)).isoformat()
        self.assertEqual(self.check(dict(self.row, requested_utc=earlier, raw_volume_received_utc=earlier)),
                         ("VOLUME_BEFORE_TRADE", None))

    def test_no_cross_contract_or_future_evidence(self):
        record = dict(symbol="XYZ", con_id=42, requested_utc=self.at.isoformat(), ended_utc=self.at.isoformat())
        clocks = {("XYZ", "43"): [self.at], ("ABC", "42"): [self.at]}
        self.assertEqual(self.align(record, clocks), "NO_TIMING_ELIGIBLE_SAMPLE")
        clocks["XYZ", "42"] = [(self.at + timedelta(milliseconds=1))]
        self.assertEqual(self.align(record, clocks), "ONLY_AFTER_COMPLETION")
        for age, status in ((31, "PRECEDING_OVER_30S"), (30, "PRECEDING_2_TO_30S"),
                            (2, "PRECEDING_WITHIN_2S")):
            clocks["XYZ", "42"].append(self.at - timedelta(seconds=age))
            self.assertEqual(self.align(record, clocks), status)


class CalibrationSourceTest(unittest.TestCase):
    def test_daily_receipt_must_be_for_this_connection_and_basis(self):
        from src.strategies.ross_momentum.observer_volume import calibration_history_valid
        at = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
        epoch = int(at.timestamp()) * 10**9
        stamp = at.isoformat()
        history = dict(kind="daily", state="COMPLETE", duration="35 D", bar_size="1 day",
                       what="TRADES", use_rth=1, format_date=1, requested_utc=stamp,
                       ended_utc=stamp, items=[dict(received_utc=stamp)])
        self.assertTrue(calibration_history_valid(history, epoch))
        self.assertTrue(calibration_history_valid(dict(history, connection_epoch=epoch), epoch))
        for key, bad in (("kind", "minute"), ("bar_size", "1 min"), ("use_rth", True),
                         ("use_rth", 0), ("format_date", 2), ("what", "MIDPOINT"),
                         ("duration", "1 D"), ("connection_epoch", epoch-1),
                         ("requested_utc", (at-timedelta(seconds=1)).isoformat()),
                         ("ended_utc", "invalid"), ("state", "PENDING"), ("items", []),
                         ("items", [dict(received_utc=(at+timedelta(milliseconds=1)).isoformat())])):
            with self.subTest(key=key, value=bad):
                self.assertFalse(calibration_history_valid(dict(history, **{key: bad}), epoch))

    def test_live_share_units_are_exact_and_bounded(self):
        from src.strategies.ross_momentum.observer_volume import whole_live_shares
        for value in (True, False, 123.0, None, "0", "-1", "1e3", "0.99", "1.001", 10**18):
            self.assertIsNone(whole_live_shares(value))
        for value in (1, 12345, 10**18-1):
            self.assertEqual(whole_live_shares(value), value)
            self.assertEqual(whole_live_shares(f"{value}.000"), value)
