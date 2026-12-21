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
