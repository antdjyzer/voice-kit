import json
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fast_tools import student_source

DAY = "2026-11-21"
NOW = datetime(2026, 11, 21, 12, tzinfo=timezone.utc).timestamp()


def ttrs_fixture(day=DAY):
    return {
        "student": {"id": "private-fixture-id"},
        "days": [{
            "date": day,
            "raw": {"source": "gameLog", "games": ["private-fixture-game"]},
            "summary": {"secondsPlayed": 301, "correctAnswers": 8, "wrongAnswers": 1},
        }],
    }


def spelling_fixture():
    return {
        "date": DAY, "attemptsToday": 4, "correctToday": 3, "wrongToday": 1,
        "greenWordsToday": ["private-fixture-word", "other", "third"],
    }


class StudentSourceTests(unittest.TestCase):
    def export(self, ttrs=None, spelling=None, *, now=NOW):
        def fixture(argv):
            if argv[1].endswith(student_source.TTRS_SCRIPT):
                self.assertEqual(argv[2:], ["--date", DAY, "--json"])
                return ttrs
            self.assertEqual(argv[2:4], ["--spelling-day", DAY])
            if isinstance(spelling, Exception):
                raise spelling
            return spelling

        result = student_source.export_homework("/fixture", run=fixture, clock=lambda: now)
        self.assertEqual(result["observed_at"], now)
        self.assertEqual(set(result["data"]["children"]), {"student"})
        return result

    def test_verified_activity_is_minimized_and_not_completion(self):
        result = self.export(ttrs_fixture(), spelling_fixture())
        row = result["data"]["children"]["student"][DAY]
        for provider in ("ttrs", "spelling"):
            self.assertTrue(row[provider]["verified"])
            self.assertEqual(row[provider]["observed_at"], NOW)
            self.assertEqual(row[provider]["completion"], "unknown")
        self.assertEqual(row["ttrs"]["activity"]["seconds_played"], 301)
        self.assertTrue(row["spelling"]["activity"]["met_three_green_target"])
        self.assertEqual(row["spelling"]["date_basis"], "UTC")
        self.assertEqual(row["reading"]["completion"], "unknown")
        self.assertEqual(row["handwriting"]["completion"], "unknown")
        self.assertEqual(row["assignments"]["status"], "unavailable")
        self.assertNotIn("private-fixture", json.dumps(result))

    def test_partial_failure_and_stale_day_do_not_publish_old_data_as_verified(self):
        result = self.export(ttrs_fixture("2026-11-20"), spelling_fixture())
        row = result["data"]["children"]["student"][DAY]
        self.assertFalse(row["ttrs"]["verified"])
        self.assertIsNone(row["ttrs"]["observed_at"])
        self.assertIsNone(row["ttrs"]["activity"])
        self.assertTrue(row["spelling"]["verified"])

    def test_expected_overnight_and_timeout_remain_unknown(self):
        result = self.export(
            {"status": "expected_unavailable", "verified": False, "message": "private-fixture"},
            subprocess.TimeoutExpired("private-fixture-command", 15),
        )
        row = result["data"]["children"]["student"][DAY]
        self.assertEqual(row["ttrs"]["status"], "expected_unavailable")
        self.assertEqual(row["spelling"]["status"], "unavailable")
        self.assertIsNone(row["spelling"]["activity"])
        self.assertNotIn("private-fixture", json.dumps(result))

    def test_missing_ttrs_row_is_not_zero_activity(self):
        payload = ttrs_fixture()
        payload["days"][0]["raw"] = {}
        result = self.export(payload, spelling_fixture())
        self.assertIsNone(result["data"]["children"]["student"][DAY]["ttrs"]["activity"])

    def test_verified_zero_is_distinct_from_no_data(self):
        spelling = {**spelling_fixture(), "attemptsToday": 0, "correctToday": 0,
                    "wrongToday": 0, "greenWordsToday": []}
        result = self.export(ttrs_fixture(), spelling)
        row = result["data"]["children"]["student"][DAY]["spelling"]
        self.assertTrue(row["verified"])
        self.assertEqual(row["activity"]["attempts"], 0)

    def test_spelling_does_not_refresh_or_write_owner_credentials(self):
        module = Mock(DEFAULT_CREDS="/fixture/creds")
        module.load_creds.return_value = {"access_token": "fixture-token"}
        module.token_expired.return_value = False
        module.fetch_progress.return_value = []
        module.summarise.return_value = spelling_fixture()
        spec = SimpleNamespace(loader=Mock())
        with patch.object(student_source.importlib.util, "spec_from_file_location", return_value=spec), \
             patch.object(student_source.importlib.util, "module_from_spec", return_value=module):
            self.assertEqual(student_source._spelling_summary("/fixture/script", DAY), spelling_fixture())
            module.fetch_progress.assert_called_once_with("fixture-token")
            module.summarise.assert_called_once_with([], DAY)
            module.fetch_progress.reset_mock()
            module.token_expired.return_value = True
            with self.assertRaises(ValueError):
                student_source._spelling_summary("/fixture/script", DAY)
        module.fetch_progress.assert_not_called()
        module.refresh_access_token.assert_not_called()
        module.save_creds.assert_not_called()


if __name__ == "__main__":
    unittest.main()
