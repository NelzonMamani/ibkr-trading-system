import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
import runpy

# Load the standalone script even when another package owns the tools namespace.
report = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "ross" / "Ross_V5_Summary.py"))["report"]


class SummaryTest(unittest.TestCase):
    def test_missing_analysis_is_not_zero_and_pins_do_not_inflate_top50(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for i, status in enumerate(("COMPLETED", "INCOMPLETE")):
                with ZipFile(folder/f"{i}.zip", "w") as z:
                    z.writestr("observation.json", json.dumps(dict(version="5.0",
                        execution_allowed=False, window_start="09:00", recorded_seconds=1,
                        analysis=status, trigger_summary=dict(trigger_count=0), connection_epoch=71,
                        collector_version="6.0", research_imports={"yfinance": "MISSING"},
                        external_evidence=[dict(lane="news", state="RETURNED", connection_epoch=71, offline=False,
                            execution_allowed=False, rows=[dict(state="UNAVAILABLE", execution_allowed=False,
                            batch=dict(source_failures={"a":"DEPENDENCY_MISSING"}))]*2)])))
                    z.writestr("seconds.csv", "rank,con_id,state,quote_updates,last_updates\n"
                               "1,2,STALE,2,0\n,3,LIVE,2,1\n")
                    z.writestr("context.json", "[]")
                    z.writestr("ross_tests.jsonl", json.dumps(dict(lane="E2_COVERAGE",
                               state="MEASURED", evaluated_closes=4, failed_attempts=1)))
            (folder/"bad.zip").write_bytes(b"")
            result = report(folder.glob("*.zip"))
            self.assertIn("INCOMPLETE | unknown | 0 / 1", result)
            self.assertIn("Trigger counts available for 1", result)
            self.assertIn("skipped BadZipFile", result)
            self.assertIn("evaluated closes = 8", result)
            self.assertIn("DEPENDENCY_MISSING = 2", result)
            self.assertIn("UNAVAILABLE = 4", result)
            self.assertIn("yfinance / MISSING = 2", result)
            self.assertIn("float / NO_ONLINE_ATTEMPT = 2", result)
            self.assertNotIn("news / NO_ONLINE_ATTEMPT", result)

    def test_incomplete_replay_overrides_completed_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for i in range(3):
                with ZipFile(folder/f"{i}.zip", "w") as z:
                    z.writestr("observation.json", json.dumps(dict(
                        version="5.0", execution_allowed=False, window_start=f"09:0{i}",
                        analysis="COMPLETED", trigger_summary=dict(trigger_count=i),
                        replay_issues=["TimeoutExpired"] if i else [])))
                    z.writestr("seconds.csv", "rank,con_id,state\n")
                    z.writestr("context.json", "[]")
                    if i < 2:
                        z.writestr("ross_tests.jsonl", json.dumps(dict(
                            lane="E2_COVERAGE", state="INCOMPLETE", issue="TimeoutExpired")))
            result = report(folder.glob("*.zip"))
            self.assertEqual(result.count("INCOMPLETE_REPLAY | unknown"), 3)
            self.assertIn("TimeoutExpired = 3", result)
            self.assertIn("Trigger counts available for 0", result)

    def test_float_misses_are_deduplicated_and_review_only(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            start, end = "2026-12-21T09:00:00+00:00", "2026-12-21T09:15:00+00:00"
            common = dict(symbol="XYZ", con_id=42, requested_utc=start, received_utc=end)
            a = dict(common, provider="FINVIZ", issue="HTTPError", url="https://finviz.com/quote.ashx?t=XYZ")
            b = dict(common, provider="STOCKANALYSIS", shares=20_000_000, page_sha256="a"*64,
                     url="https://stockanalysis.com/stocks/xyz/statistics/")

            def write(index, rows):
                with ZipFile(folder/f"{index}.zip", "w") as z:
                    z.writestr("observation.json", json.dumps(dict(
                        version="5.0", execution_allowed=False, part=index, run="run", ny_date="2026-12-21",
                        capture_start_utc=start, capture_end_utc=end, window_start=start, float_receipts=rows)))
                    z.writestr("seconds.csv", "rank,con_id,state\n")
                    z.writestr("context.json", "[]")

            write(1, [a, b])
            write(2, [a, b])
            paths = sorted(folder.glob("*.zip"))
            offline = report(paths)
            self.assertIn("FINVIZ/HTTPError = 2", offline)
            self.assertEqual(offline.count("YAHOO=NOT_REQUESTED"), 1)
            provider = Mock()
            for value, expected in ((20_000_000, "AGREE"), (20_000_001, "CONFLICT"),
                                    (18_000_000, "CONFLICT"), (True, "UNAVAILABLE")):
                provider.reset_mock()
                provider.provider_yahoo.return_value = (value, "OK")
                result = report(paths, float_provider=provider)
                self.assertIn(expected, result)
                provider.provider_yahoo.assert_called_once_with("XYZ")
            provider.provider_yahoo.side_effect = TimeoutError()
            self.assertIn("YAHOO=UNAVAILABLE", report(paths, float_provider=provider))
            for bad in ([a, b, b], [a, dict(b, shares=True)], [a, dict(b, received_utc="bad")],
                        [a, dict(b, page_sha256="")], [a, dict(b, shares=19_000_000)],
                        [dict(a, con_id=43), dict(b, con_id=43)]):
                provider.reset_mock()
                write(2, bad)
                report(paths, float_provider=provider)
                provider.provider_yahoo.assert_not_called()

    def test_focus_delay_uses_recorded_clocks_not_historical_counts_or_claimed_lag(self):
        with tempfile.TemporaryDirectory() as tmp:
            common = dict(connection_epoch=71, execution_allowed=False, lag_seconds=0,
                          bar_close_utc="2026-12-21T14:40:00+00:00")
            rows = [
                dict(common, kind="TRADES_5S", start="1797863995", received_utc="2026-12-21T14:40:01+00:00"),
                dict(common, kind="TRADES_5S", start="1797863996", received_utc="2026-12-21T14:40:01+00:00"),
                dict(common, kind="CLOSE_10S", received_utc="2026-12-21T14:40:02+00:00"),
                dict(common, kind="STALE_REVIEW", decision_utc="2026-12-21T14:40:08+00:00",
                     finished_utc="2026-12-21T14:40:10+00:00"),
                dict(common, kind="FRESH_BOOK_STUDY", event_id="42:BULL_FLAG:1m:1797864000",
                     frozen_utc="2026-12-21T14:40:01+00:00"),
                dict(common, kind="CLOSE_10S", received_utc="2026-12-21T14:39:59+00:00"),
                dict(common, kind="REQUEST", connection_epoch=72)]
            for i in (0, 1):
                with ZipFile(Path(tmp)/f"{i}.zip", "w") as z:
                    z.writestr("observation.json", json.dumps(dict(version="5.0", connection_epoch=71,
                        execution_allowed=False, window_start="14:30", calibrations={}, volume_rechecks={"1": {}},
                        volume_coverage={"1": dict(state="NO_VALID_DISPLAY_COMPARISON", execution_allowed=False)},
                        stream_study="V5_FOCUS_TRADES_5S")))
                    z.writestr("seconds.csv", "rank,con_id,state\n")
                    z.writestr("context.json", "[]")
                    z.writestr("p01_evidence.jsonl", json.dumps(dict(volume_status="UNCALIBRATED",
                                                                    rvol_status="UNVERIFIED_UNITS")))
                    if i:
                        z.writestr("focus_bars.jsonl", "\n".join(map(json.dumps, rows)))
            result = report(Path(tmp).glob("*.zip"))
            for line in ("MISSING_JOURNAL = 1", "INVALID_RECEIPT = 3", "5s callback / under 2s = 1",
                         "NO_VALID_DISPLAY_COMPARISON = 2", "queued = 2", "NO_DISPLAY_METADATA = 2", "UNCALIBRATED = 2", "UNVERIFIED_UNITS = 2", "bar arrival / 2 to under 10s = 1",
                         "review completion / 10s or more = 1", "fresh book / under 2s = 1",
                         "Trigger counts available for 0"):
                self.assertIn(line, result)

    def test_renamed_duplicate_and_split_windows_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for part, ticks in enumerate(((0, 1), (1, 3))):
                with ZipFile(folder/f"{part}.zip", "w") as z:
                    z.writestr("observation.json", json.dumps(dict(version="5.0", run="study",
                        window_start="2026-12-21T23:45:00+00:00", window_end="2026-12-22T00:00:00+00:00",
                        execution_allowed=False, recorded_seconds=2)))
                    z.writestr("heartbeat.csv", "time_utc\n"+"".join(
                        f"2026-12-21T23:45:0{t}.210+00:00\n" for t in ticks))
                    z.writestr("seconds.csv", "symbol,rank,con_id,state\nSPY,,1,LIVE\n")
                    z.writestr("context.json", "[]")
            (folder/"copy.zip").write_bytes((folder/"0.zip").read_bytes())
            result = report(folder.glob("*.zip"))
            for value in ("skipped identical ZIP", "Archives read 2.", "3 unique heartbeats",
                          "1 overlapping seconds", "897 missing", "SPY/LIVE = 2",
                          "Gap UTC 2026-12-21 23:45:02 to 2026-12-21 23:45:03"):
                self.assertIn(value, result)
