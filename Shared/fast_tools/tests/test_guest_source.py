import io
import json
from contextlib import redirect_stderr, redirect_stdout
from unittest import TestCase
from unittest.mock import patch

from fast_tools.guest_source import (
    SourceError, fetch_calendar, main, maths_projection, observation, school_projection,
)
from fast_tools.core import validate


OBSERVED = "2026-07-02T10:13:00+01:00"


def event(start, end, title, fields=""):
    return (
        f"BEGIN:VEVENT\r\nDTSTART:{start}\r\nDTEND:{end}\r\n"
        f"SUMMARY:{title}\r\n{fields}END:VEVENT\r\n"
    )


def calendar(*events):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(events) + "END:VCALENDAR\r\n"


def maths(**changes):
    return {
        "schema_version": 1, "source": "sparx_maths", "verified": True,
        "checked_at": OBSERVED, "student": "Fixture Pupil", "school": "Example School",
        "homework": [], **changes,
    }


class GuestSourceTests(TestCase):
    def test_school_uses_explicit_london_day_and_time(self):
        content = calendar(
            event("20260703T080000Z", "20260703T084500Z", "Art"),
            event("20260702T233000Z", "20260703T001000Z", "Physics", "LOCATION:Room 9\r\n"),
            event("20260702T220000Z", "20260702T224500Z", "Cancelled", "STATUS:CANCELLED\r\n"),
        )
        result = school_projection(content, observation(OBSERVED))
        validate("school", result["data"])
        days = result["data"]["children"]["guest"]
        self.assertEqual(set(days), {"2026-07-03"})
        self.assertEqual(days["2026-07-03"]["first_lesson"], "Physics")
        self.assertEqual(days["2026-07-03"]["first_lesson_start"], "2026-07-03T00:30:00+01:00")
        self.assertEqual(days["2026-07-03"]["first_lesson_room"], "Room 9")
        self.assertEqual(result["observed_at"], observation(OBSERVED).timestamp())

    def test_school_never_extrapolates_or_publishes_empty_input(self):
        recurring = event("20260703T080000Z", "20260703T084500Z", "Art", "RRULE:FREQ=WEEKLY\r\n")
        for content in (calendar(recurring), calendar(), "<html>sign in</html>"):
            with self.subTest(content=content), self.assertRaises(SourceError):
                school_projection(content, observation(OBSERVED))

    def test_fetch_uses_original_age_and_does_not_accept_other_hosts(self):
        response = io.BytesIO(calendar().encode())
        observed = observation(OBSERVED)
        response.headers = type("Headers", (dict,), {
            "get_content_type": lambda self: "text/calendar",
        })(Age="120")
        with patch("fast_tools.guest_source.build_opener") as opener, \
                patch("fast_tools.guest_source.datetime") as clock:
            clock.now.return_value = observed
            clock.fromtimestamp.side_effect = type(observed).fromtimestamp
            opener.return_value.open.return_value = response
            _, checked = fetch_calendar("https://www12.edulinkone.com/test")
            self.assertEqual(checked.timestamp(), observed.timestamp() - 120)
            with self.assertRaises(SourceError):
                fetch_calendar("https://www12.edulinkone.com.example.org/test")
            self.assertEqual(opener.return_value.open.call_count, 1)

    def test_maths_does_not_infer_year_or_completion(self):
        data = maths(homework=[
            {"title": "Practice A", "due_label": "Friday 8am", "status": "in_progress",
             "completed": False, "url": "https://example.invalid/private"},
            {"title": "Practice B", "status": "completed", "completed": True},
            {"title": "Practice C", "status": "completed", "completed": None, "progress_percent": 100},
        ])
        result = maths_projection(data, "Fixture Pupil")
        validate("homework", result["data"])
        self.assertEqual(result["observed_at"], observation(OBSERVED).timestamp())
        days = result["data"]["children"]["guest"]
        self.assertEqual(set(days), {"2026-07-02"})
        assignments = days["2026-07-02"]["assignments"]
        self.assertEqual([row["completion"] for row in assignments], ["incomplete", "completed", "unknown"])
        self.assertEqual(assignments[2]["status"], "unknown")
        self.assertEqual(assignments[0]["due_label"], "Friday 8am")
        self.assertNotIn("due", assignments[0])
        self.assertNotIn("example.invalid", json.dumps(result))

    def test_maths_failure_is_not_a_successful_empty_list(self):
        for changes in ({"verified": False}, {"school": "Old School"}, {"student": "Other"},
                        {"source": "another_source"}, {"checked_at": "2026-07-02"}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                maths_projection(maths(**changes), "Fixture Pupil")

    def test_command_failure_is_nonzero_without_evidence_or_secrets_on_stdout(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("fast_tools.guest_source.read_input", side_effect=[
            '{"expected_name":"Fixture Pupil"}',
            '{"source":"sparx_maths","verified":false,"error":"private raw message"}',
        ]), redirect_stdout(stdout), redirect_stderr(stderr):
            status = main(["homework", "--expected-student-file", "private.json"])
        self.assertEqual(status, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "sparx_collection_failed\n")
