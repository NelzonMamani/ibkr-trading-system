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
                        analysis=status, trigger_summary=dict(trigger_count=0))))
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
                        version="5.0", execution_allowed=False, run="run", ny_date="2026-12-21",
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
