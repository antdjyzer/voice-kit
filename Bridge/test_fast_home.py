import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parent.parent / "Shared" / "fast_home.py"
SPEC = importlib.util.spec_from_file_location("fast_home", MODULE_PATH)
fast_home = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = fast_home
SPEC.loader.exec_module(fast_home)


class VerificationTests(unittest.TestCase):
    def test_retries_until_home_assistant_reports_expected_state(self):
        states = iter(({"state": "on"}, {"state": "on"}, {"state": "off"}))
        original_request = fast_home.request
        original_sleep = fast_home.time.sleep
        sleeps = []
        try:
            fast_home.request = lambda *_args: next(states)
            fast_home.time.sleep = lambda duration: sleeps.append(duration)
            result = fast_home.read_until_expected("light.bathroom", "token", "off")
            self.assertEqual(result["state"], "off")
            self.assertEqual(sleeps, [0.3, 0.3])
        finally:
            fast_home.request = original_request
            fast_home.time.sleep = original_sleep


if __name__ == "__main__":
    unittest.main()
