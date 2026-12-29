"""Test the current checkout's inventory offline. Never call TWS or the OS process census."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.certification.pr1090_terminal_observation_supervisor import is_observation_controller


class InventoryChecks(unittest.TestCase):
    def test_ross_diagnostic_and_child(self):
        for folder in ("Ross_M2516", "ross_readonly73"):
            prefix = ["python.exe", "-I", "-B"]
            script = "C:/example/" + folder + "/"
            self.assertTrue(is_observation_controller(prefix + [script + "ross73.py", "--observe"]))
            self.assertTrue(is_observation_controller(prefix + [script + "worker.py", "observe"]))
            self.assertTrue(is_observation_controller(prefix + [script + "ross73.py", "--continuous"]))
            self.assertTrue(is_observation_controller(prefix + [script + "worker.py", "continuous"]))
            self.assertFalse(is_observation_controller(prefix + [script + "worker.py", "check"]))
            self.assertFalse(is_observation_controller(prefix + [script + "ross73.py", "--paper-check"]))

    def test_existing_controller_and_unrelated_workers(self):
        self.assertTrue(is_observation_controller(["python", "ross_paper_release_operator.py"]))
        self.assertFalse(is_observation_controller(["python", "tools/worker.py", "observe"]))


if __name__ == "__main__":
    unittest.main()
