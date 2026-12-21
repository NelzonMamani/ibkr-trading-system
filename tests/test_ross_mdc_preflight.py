import io
from contextlib import redirect_stdout
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch


preflight = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "ross" /
                              "build_focus_observer.py"))["research_preflight"]


class ResearchPreflightTest(unittest.TestCase):
    profile = dict(root="project", python="research-python")

    def test_runs_in_worker_interpreter_and_reports_partial_coverage(self):
        reply = b'{"requests":"IMPORTED","feedparser":"IMPORT_ERROR","yfinance":"MISSING"}'
        with patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=reply)) as run:
            with redirect_stdout(io.StringIO()) as out:
                result = preflight(self.profile)
        self.assertEqual(run.call_args.args[0][:3], ["research-python", "-I", "-c"])
        self.assertEqual(run.call_args.kwargs["cwd"], "project")
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertIn("DEGRADED", out.getvalue())
        self.assertEqual(result["feedparser"], "IMPORT_ERROR")
        self.assertEqual(result["yfinance"], "MISSING")

    def test_bad_response_or_missing_interpreter_keeps_basic_capture(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("probe", 12), None):
            with patch.object(subprocess, "run", side_effect=error, return_value=SimpleNamespace(stdout=b'{}')):
                with redirect_stdout(io.StringIO()) as out:
                    result = preflight(self.profile)
            self.assertEqual(set(result.values()), {"CHECK_FAILED"})
            self.assertIn("Basic capture", out.getvalue())
