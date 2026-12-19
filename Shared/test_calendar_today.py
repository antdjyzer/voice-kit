import os
import runpy
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import calendar_today


LONDON = ZoneInfo("Europe/London")


def event(title, start, end, **extra):
    return {"summary": title, "start": start, "end": end, **extra}


class FamilyReaderTests(unittest.TestCase):
    def setUp(self):
        self.read = runpy.run_path(str(calendar_today.READER))['read']
        self.client = Mock()
        self.family = Mock()
        self.family.get_display_name.return_value = 'Family'
        self.sources = self.client.DAVClient.return_value.principal.return_value.calendars
        self.sources.return_value = [self.family]
        patches = [
            patch.dict(sys.modules, {'caldav': self.client}),
            patch.dict(os.environ, {'JARVIS_CALDAV_USERNAME': 'reader@example.invalid',
                                    'APPLE_APPLICATION_PASSWORD_OWNER': 'fixture'}),
        ]
        for context in patches:
            context.start()
            self.addCleanup(context.stop)

    def test_invalid_input_rejected_before_connection(self):
        for args in ([], ['invalid', 'Family', '1', '2027-03-10'],
                     ['json', 'InvalidScope', '1', '2027-03-10'],
                     ['json', 'Family', '0', '2027-03-10'],
                     ['json', 'Family', '91', '2027-03-10']):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.read(args)
        self.client.DAVClient.assert_not_called()

    def test_ambiguous_or_missing_source_fails_closed(self):
        for sources in ([], [self.family, self.family]):
            self.sources.return_value = sources
            with self.assertRaises(RuntimeError):
                self.read(['json', 'Family', '1', '2027-03-10'])
        self.family.search.assert_not_called()

    def test_only_family_is_queried_and_private_notes_stay_out(self):
        unused = Mock()
        unused.get_display_name.return_value = 'InvalidScope'
        self.sources.return_value = [unused, self.family]
        class Item(dict):
            def decoded(self, key):
                return self[key]
        item = Item(summary='Fixture', dtstart=date(2027, 3, 10), dtend=date(2027, 3, 11),
                    description='private', **{'RECURRENCE-ID': date(2027, 3, 9)})
        self.family.search.return_value = [Mock(icalendar_component=item),
                                          Mock(icalendar_component=Item(item, status='CANCELLED'))]
        rows = self.read(['json', 'Family', '90', '2027-03-10'])
        self.assertEqual(len(rows), 1)
        self.assertNotIn('description', rows[0])
        self.assertEqual(rows[0]['recurrence_id'], '2027-03-09')
        unused.search.assert_not_called()
        self.family.search.assert_called_once_with(start=datetime(2027, 3, 10, tzinfo=LONDON),
            end=datetime(2027, 6, 8, tzinfo=LONDON), event=True, expand=True)


class CalendarTodayTests(unittest.TestCase):
    def test_username_loads_from_private_file(self):
        with tempfile.TemporaryDirectory() as directory:
            username_file = Path(directory) / 'icloud-username'
            username_file.write_text('example@invalid.test\n')
            with patch.object(calendar_today, 'USERNAME_FILE', username_file), \
                 patch.dict('os.environ', {'APPLE_APPLICATION_PASSWORD_OWNER': 'test-password'}, clear=True):
                env = calendar_today.calendar_environment()
        self.assertEqual(env['JARVIS_CALDAV_USERNAME'], 'example@invalid.test')

    def test_family_reader_uses_repo_copy_and_runtime_python(self):
        self.assertTrue(calendar_today.READER.is_file())
        with patch('calendar_today.calendar_environment', return_value={'TEST': 'only'}), \
             patch('calendar_today.subprocess.run') as run:
            run.return_value.stdout = '[]'
            self.assertEqual(calendar_today.read_family(date(2026, 11, 22)), [])
        command = run.call_args.args[0]
        self.assertEqual(command[1:], [str(calendar_today.READER), 'json', 'Family', '1', '2026-11-22'])
        self.assertEqual(command[0], str(calendar_today.READER_PYTHON if calendar_today.READER_PYTHON.is_file() else __import__('sys').executable))
        self.assertEqual(run.call_args.kwargs['env'], {'TEST': 'only'})

    def test_calendar_credential_uses_gateway_then_login_keychain(self):
        with patch.dict('os.environ', {'APPLE_APPLICATION_PASSWORD_OWNER': 'gateway-value',
                                    'JARVIS_CALDAV_USERNAME': 'example@invalid.test'}, clear=True):
            with patch('calendar_today.subprocess.check_output') as keychain:
                self.assertEqual(calendar_today.calendar_environment()['APPLE_APPLICATION_PASSWORD_OWNER'], 'gateway-value')
                keychain.assert_not_called()
        with patch.dict('os.environ', {'JARVIS_CALDAV_USERNAME': 'example@invalid.test'}, clear=True):
            with patch('calendar_today.subprocess.check_output', return_value='local-value\n') as keychain:
                self.assertEqual(calendar_today.calendar_environment()['APPLE_APPLICATION_PASSWORD_OWNER'], 'local-value')
                self.assertEqual(keychain.call_args.kwargs['timeout'], 10)

    def test_projection_filters_to_london_day_and_omits_cancelled(self):
        day = date(2026, 11, 22)
        records = [
            event("Tomorrow", {"date": "2026-11-23"}, {"date": "2026-11-24"}),
            event("Today all day", {"date": "2026-11-22"}, {"date": "2026-11-23"}),
            event("Overnight", {"dateTime": "2026-11-21T23:30:00+00:00"},
                  {"dateTime": "2026-11-22T00:30:00+00:00"}),
            event("Cancelled", {"date": "2026-11-22"}, {"date": "2026-11-23"}, status="CANCELLED"),
            event("Ended at midnight", {"dateTime": "2026-11-21T23:00:00+00:00"},
                  {"dateTime": "2026-11-22T00:00:00+00:00"}),
        ]
        projected = calendar_today.project(records, day)
        self.assertEqual([item["title"] for item in projected], ["Overnight", "Today all day"])
        self.assertTrue(projected[1]["all_day"])
        self.assertNotIn("description", projected[0])

    def test_cache_hit_and_five_minute_expiry(self):
        now = [datetime(2026, 11, 22, 12, tzinfo=LONDON).timestamp()]
        fetches = []

        def fetch(day):
            fetches.append(day)
            return [event("Appointment", {"date": day.isoformat()},
                          {"date": "2026-11-23"})]

        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            first = calendar_today.today(cache, clock=lambda: now[0], fetch=fetch)
            second = calendar_today.today(cache, clock=lambda: now[0] + 299, fetch=fetch)
            now[0] += 300
            third = calendar_today.today(cache, clock=lambda: now[0], fetch=fetch)
            self.assertEqual([first["cache_hit"], second["cache_hit"], third["cache_hit"]],
                             [False, True, False])
            self.assertEqual(len(fetches), 2)
            self.assertEqual((cache / "family-2026-11-22.json").stat().st_mode & 0o077, 0)

    def test_repeated_clock_hour_is_sorted_by_instant(self):
        day = date(2026, 10, 25)
        records = [
            event("Later", {"dateTime": "2026-10-25T01:15:00+00:00"},
                  {"dateTime": "2026-10-25T02:00:00+00:00"}),
            event("Earlier", {"dateTime": "2026-10-25T01:30:00+01:00"},
                  {"dateTime": "2026-10-25T01:45:00+01:00"}),
        ]
        self.assertEqual([item["title"] for item in calendar_today.project(records, day)],
                         ["Earlier", "Later"])

    def test_cache_does_not_cross_london_midnight(self):
        now = [datetime(2026, 11, 22, 23, 59, 59, tzinfo=LONDON).timestamp()]
        fetches = []

        def fetch(day):
            fetches.append(day)
            return []

        with tempfile.TemporaryDirectory() as temporary:
            first = calendar_today.today(Path(temporary), clock=lambda: now[0], fetch=fetch)
            now[0] += 2
            second = calendar_today.today(Path(temporary), clock=lambda: now[0], fetch=fetch)
        self.assertEqual(first["date"], "2026-11-22")
        self.assertEqual(second["date"], "2026-11-23")
        self.assertFalse(second["cache_hit"])
        self.assertEqual(fetches, [date(2026, 11, 22), date(2026, 11, 23)])

    def test_tomorrow_uses_next_london_date_and_separate_cache(self):
        now = [datetime(2026, 11, 22, 23, 59, 59, tzinfo=LONDON).timestamp()]
        fetches = []

        def fetch(day):
            fetches.append(day)
            return [event("On target day", {"date": day.isoformat()},
                          {"date": (day + timedelta(days=1)).isoformat()})]

        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            first = calendar_today.tomorrow(cache, clock=lambda: now[0], fetch=fetch)
            second = calendar_today.tomorrow(cache, clock=lambda: now[0], fetch=fetch)
            today = calendar_today.today(cache, clock=lambda: now[0], fetch=fetch)
            now[0] += 2
            rolled = calendar_today.tomorrow(cache, clock=lambda: now[0], fetch=fetch)
        self.assertEqual([first['date'], second['date'], today['date'], rolled['date']],
                         ['2026-11-23', '2026-11-23', '2026-11-22', '2026-11-24'])
        self.assertEqual([first['cache_hit'], second['cache_hit'], today['cache_hit'], rolled['cache_hit']],
                         [False, True, False, False])
        self.assertEqual(fetches, [date(2026, 11, 23), date(2026, 11, 22), date(2026, 11, 24)])

    def test_session_prefetch_only_reads_enabled_days_and_skips_cache_hits(self):
        clock = lambda: datetime(2026, 11, 22, 12, tzinfo=LONDON).timestamp()
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            calls = []
            def warm(tools):
                worker = calendar_today.prefetch(tools, cache, clock=clock,
                    fetch=lambda day, days: calls.append((day, days)) or [])
                if worker:
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
            warm({"ask_henry"})
            self.assertEqual(calls, [])
            warm({"family_calendar"})
            warm({"family_calendar"})
            self.assertEqual(calls, [(date(2026, 11, 22), 2)])

    def test_overlapping_sessions_and_foreground_share_one_two_day_fetch(self):
        clock = lambda: datetime(2026, 11, 22, 12, tzinfo=LONDON).timestamp()
        started, release = threading.Event(), threading.Event()
        calls = []
        def fetch(day, days):
            calls.append((day, days))
            started.set()
            release.wait(3)
            return [event("Tomorrow", {"date": "2026-11-23"}, {"date": "2026-11-24"})]
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            tools = {"family_calendar"}
            worker = calendar_today.prefetch(tools, cache, clock=clock, fetch=fetch)
            self.assertTrue(started.wait(2))
            other = calendar_today.prefetch(tools, cache, clock=clock, fetch=fetch)
            other.join(1)
            release.set()
            result = calendar_today.tomorrow(cache, clock=clock, fetch=self.fail)
            worker.join(2)
            self.assertTrue(result["cache_hit"])
            self.assertEqual(result["events"][0]["title"], "Tomorrow")
            self.assertEqual(calendar_today.today(cache, clock=clock, fetch=self.fail)["events"], [])
            self.assertEqual(calls, [(date(2026, 11, 22), 2)])

    def test_refresh_prunes_expired_day_files_only(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory)
            old = cache / "family-2026-11-21.json"
            unrelated = cache / "other.json"
            for file in (old, unrelated):
                file.write_text("{}")
                os.utime(file, (0, 0))
            now = datetime(2026, 11, 22, 12, tzinfo=LONDON).timestamp()
            calendar_today.today(cache, clock=lambda: now, fetch=lambda day: [])
            self.assertFalse(old.exists())
            self.assertTrue(unrelated.exists())
            self.assertTrue((cache / "family-2026-11-22.json").exists())

    def test_expired_cache_is_not_presented_as_fresh_after_failed_refresh(self):
        now = [datetime(2026, 11, 22, 12, tzinfo=LONDON).timestamp()]
        with tempfile.TemporaryDirectory() as temporary:
            cache = Path(temporary)
            calendar_today.today(cache, clock=lambda: now[0], fetch=lambda day: [])
            now[0] += 301

            def failed(_day):
                raise RuntimeError("source unavailable")

            with self.assertRaisesRegex(RuntimeError, "source unavailable"):
                calendar_today.today(cache, clock=lambda: now[0], fetch=failed)


if __name__ == "__main__":
    unittest.main()
