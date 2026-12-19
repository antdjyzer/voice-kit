"""Projection contract for the separate house-controls calendar display."""
from datetime import datetime
import unittest
from zoneinfo import ZoneInfo

from publish_tablets_calendar import project


class PublisherTests(unittest.TestCase):
    def test_projects_only_current_family_titles_and_times(self):
        now = datetime(2026, 11, 22, 12, 0, tzinfo=ZoneInfo('Europe/London'))
        events = [
            {'summary': '  Guitar   lesson ', 'start': {'dateTime': '2026-11-23T16:00:00+00:00'},
             'end': {'dateTime': '2026-11-23T16:30:00+00:00'}},
            {'summary': 'Holiday', 'start': {'date': '2026-11-24'},
             'end': {'date': '2026-11-26'}},
            {'summary': 'Old', 'start': {'date': '2026-11-20'},
             'end': {'date': '2026-11-21'}},
            {'summary': 'Cancelled', 'status': 'CANCELLED',
             'start': {'date': '2026-11-25'}, 'end': {'date': '2026-11-26'}},
        ]
        result = project(events, now)
        self.assertEqual('2026-12-19', result['through'])
        self.assertEqual(['Guitar lesson', 'Holiday'], [row['title'] for row in result['events']])
        self.assertEqual([False, True], [row['allDay'] for row in result['events']])
        self.assertNotIn('description', result['events'][0])


if __name__ == '__main__':
    unittest.main()
