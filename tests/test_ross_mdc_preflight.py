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
    def test_broken_chart_bundle_blocks_release_offline(self):
        verify = preflight.__globals__["verify_chart_bundle"]
        with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "probe")) as run:
            with self.assertRaisesRegex(ValueError, "Engine 2"):
                verify(Path("bundle"))
        command = run.call_args.args[0]
        self.assertEqual(command[1:3], ["-I", "-c"])
        self.assertIn("sys.addaudithook", command[3])
        self.assertEqual(Path(command[4]), Path("bundle/FocusBars.zip").resolve())
        self.assertTrue(run.call_args.kwargs["check"])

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


class WindowsLaunchTest(unittest.TestCase):
    def test_sdk_call_shapes_verified_without_constructing_a_client(self):
        verify = preflight.__globals__["verify_stream_sdk"]

        class Feed:
            def __init__(self):
                raise AssertionError("client construction is forbidden during preflight")

            def reqRealTimeBars(self, request, contract, seconds, data, rth, options):
                raise AssertionError("no requests")

            def cancelRealTimeBars(self, request):
                raise AssertionError("no cancels")

            def realtimeBar(self, request, start, o, h, l, c, volume, wap, count):
                raise AssertionError("no callbacks")

        with redirect_stdout(io.StringIO()):
            verify(lambda: Feed)
        Feed.reqRealTimeBars = lambda self, request: None
        with self.assertRaisesRegex(SystemExit, "No connection"):
            verify(lambda: Feed)
        with self.assertRaisesRegex(SystemExit, "No connection"):
            verify(lambda: object)

    def test_check_only_precedes_prompts_and_uses_launch_interpreter(self):
        shell = (b"#Requires -Version 5.1\r\n& {\r\n"
                 b"    Write-Host 'Ross P01 Observer V5 - READ ONLY'\r\n"
                 b"    Read-Host 'Trading days'\r\n}")
        result = preflight.__globals__["prepare_launcher"](shell)
        check = b"& $python -I -u $observer @checks"
        self.assertIn(b"$checks = @('--sdk-self-test')", result)
        self.assertIn(b"if ($CheckOnly) { $checks += '--self-test' }", result)
        self.assertIn(b"param([switch]$CheckOnly)\r\n& {", result)
        self.assertLess(result.index(check), result.index(b"if ($CheckOnly) { return }"))
        self.assertLess(result.index(b"if ($CheckOnly) { return }"), result.index(b"Read-Host"))
        self.assertNotIn(b"$account", result)


class PackageTests(unittest.TestCase):
    def test_archive_requires_unique_pinned_source_before_writing(self):
        import tempfile
        import zipfile
        build = preflight.__globals__["build"]
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp)/"source.zip", Path(tmp)/"new"
            for count in (0, 1, 2):
                with zipfile.ZipFile(source, "w") as archive:
                    for index in range(count):
                        archive.writestr(f"folder{index}/Ross_Observer_v5.py", "changed")
                        archive.writestr(f"folder{index}/Start_Ross_Observer_v5.ps1", "changed")
                with self.assertRaises(ValueError):
                    build(source, output)
                self.assertFalse(output.exists())
