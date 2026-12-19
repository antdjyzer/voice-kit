"""Written Family acceptance cases. Only fictional events and a frozen London clock."""
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import jarvis_voice_bridge as bridge
from voice.family import CalendarSession, LONDON
from voice.query_schema import FIELDS

TOOLS = frozenset({'family_calendar'})
NOW = datetime(2027, 3, 10, 15, 10, tzinfo=LONDON)


def entry(uid, title, start, end, location='', **extra):
    def bound(value):
        return {'dateTime': value + '+00:00'} if 'T' in value else {'date': value}
    return dict(uid=uid, summary=title, start=bound(start), end=bound(end),
                location=location, description='private notes', **extra)


def fixture():
    return [
        entry('a', 'School meeting', '2027-03-08T09:00', '2027-03-08T09:30', 'School'),
        entry('b', 'Book day', '2027-03-10', '2027-03-11'),
        entry('c', 'Piano', '2027-03-10T15:00', '2027-03-10T15:30', 'Studio'),
        entry('d', 'Library visit', '2027-03-10T15:30', '2027-03-10T16:00', 'Town Library'),
        entry('e', 'Dinner', '2027-03-12T18:00', '2027-03-12T19:00'),
        entry('f', 'Swimming', '2027-03-13T10:00', '2027-03-13T11:00', 'West Pool'),
        entry('g', 'Birthday party', '2027-03-13T10:30', '2027-03-13T12:00', 'Oak Hall'),
        entry('h', 'Dentist – Sam', '2027-03-17T09:15', '2027-03-17T09:45', 'High Street Clinic'),
        entry('i', 'Dentist – Jo', '2027-03-24T14:00', '2027-03-24T14:30', 'Park Road Clinic'),
    ]


def args(view='agenda', start='', **fields):
    return {**dict.fromkeys(FIELDS, ''), 'view': view, 'start': start, **fields}


def titles(answer):
    return [event['title'] for event in answer['events']]


class FamilyTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.now = NOW.timestamp()
        self.events = fixture()
        self.fetches = []
        self.session = CalendarSession(cache_dir=self.root, clock=lambda: self.now, fetch=self.fetch)

    def fetch(self, start, days):
        self.fetches.append((str(start), days))
        return self.events

    def ask(self, *pos, **kw):
        return self.session.query(args(*pos, **kw), TOOLS)

    def test_A1_what_have_i_got_on_tomorrow(self):
        worker = bridge.calendar_today.prefetch(TOOLS, self.root, clock=lambda: self.now, fetch=self.fetch)
        worker.join(3)
        result = self.ask(start='tomorrow')
        self.assertEqual((result['source'], result['from'], titles(result)), ('family', '2027-03-11', []))
        self.assertTrue(result['cache_hit'])
        today = self.ask(start='today')
        self.assertTrue(today['cache_hit'])
        self.assertEqual(titles(today), ['Book day', 'Piano', 'Library visit'])
        self.assertEqual(self.ask('detail', ref=today['events'][1]['ref'])['events'][0]['location'], 'Studio')
        self.assertEqual(self.fetches, [('2027-03-10', 2)])

    def test_daily_cache_rejects_missing_extra_and_duplicate_keys(self):
        self.ask(start='today')
        path = self.root / 'family-2027-03-10.json'
        record = json.loads(path.read_text())
        keys = record['keys']
        for invalid in (keys[:-1], keys + ['extra'], [keys[0]] * len(keys)):
            with self.subTest(count=len(invalid)):
                path.write_text(json.dumps({**record, 'keys': invalid}))
                with self.assertRaises(ValueError):
                    self.ask(start='today')

    def test_A2_what_is_next(self):
        r = self.ask('next')
        self.assertEqual(titles(r), ['Book day', 'Piano', 'Library visit'])
        self.assertEqual([i['state'] for i in r['events']], ['ongoing', 'ongoing', 'upcoming'])
        self.assertEqual(r['overlaps'], [])

    def test_A3_rest_of_this_week(self):
        r = self.ask(start='rest_of_week')
        self.assertEqual(titles(r), ['Book day', 'Piano', 'Library visit', 'Dinner', 'Swimming', 'Birthday party'])
        self.assertEqual(r['through'], '2027-03-14')

    def test_A4_weekend_clash(self):
        r = self.ask(start='this weekend')
        self.assertEqual(titles(r), ['Swimming', 'Birthday party'])
        self.assertEqual((r['from'], r['through']), ('2027-03-13', '2027-03-14'))
        self.assertEqual(r['overlaps'][0]['minutes'], 30)
        self.assertIn('10:30', r['overlaps'][0]['start'])

    def test_A5_friday_through_sunday(self):
        self.events.extend([entry('late', 'Late', '2027-03-14T23:30', '2027-03-15T00:30'),
                            entry('next', 'Monday', '2027-03-15T00:00', '2027-03-15T00:30')])
        r = self.ask(start='Friday', end='Sunday')
        self.assertEqual(titles(r), ['Dinner', 'Swimming', 'Birthday party', 'Late'])
        self.assertEqual(self.fetches, [('2027-03-12', 3)])

    def test_A6_next_weekend_then_second_option(self):
        question = self.ask(start='next_weekend')['question']
        self.assertIn('13 March', question)
        self.assertIn('20 March', question)
        self.assertFalse(self.fetches)
        r = self.ask(start='following_weekend')
        self.assertEqual((r['from'], r['through'], titles(r)), ('2027-03-20', '2027-03-21', []))

    def test_A7_after_school_then_four(self):
        self.assertIn('school', self.ask(start='friday', after='after_school')['question'])
        self.assertFalse(self.fetches)
        self.assertEqual(titles(self.ask(start='friday', after='16:00')), ['Dinner'])

    def test_A8_this_week_then_go_on(self):
        r = self.ask(start='this_week')
        self.assertEqual(r['events'][0]['state'], 'finished')
        self.assertEqual((r['from'], r['through'], r['total']), ('2027-03-08', '2027-03-14', 7))
        self.assertEqual(len(set(titles(r))), 7)

    def test_A9_tied_starts(self):
        self.events[5]['start']['dateTime'] = '2027-03-13T10:30+00:00'
        r = self.ask('next', 'saturday')
        self.assertEqual(set(titles(r)), {'Birthday party', 'Swimming'})
        self.assertEqual(r['overlaps'][0]['minutes'], 30)

    def test_B1_next_dentist_then_where_then_moved_and_removed(self):
        r = self.ask('next', title='DENTIST?')
        self.assertEqual(titles(r), ['Dentist – Sam'])
        self.assertEqual(self.fetches, [('2027-03-10', 90)])
        ref = r['events'][0]['ref']
        event = self.ask('detail', ref=ref)['events'][0]
        self.assertEqual(event['location'], 'High Street Clinic')
        self.assertIn('03-17T09:15', event['start'])
        self.events[7] = entry('h', 'Dentist – Sam', '2027-03-18T09:15', '2027-03-18T09:45')
        self.now += 301
        self.assertIn('03-18', self.ask('detail', ref=ref)['events'][0]['start'])
        del self.events[7]
        self.now += 301
        self.assertEqual(self.ask('detail', ref=ref)['status'], 'needs_clarification')

    def test_B2_dentist_then_jo(self):
        r = self.ask('find', title='dentist')
        self.assertEqual(titles(r), ['Dentist – Sam', 'Dentist – Jo'])
        detail = self.ask('detail', ref=r['events'][1]['ref'])
        self.assertIn('03-24T14:00', detail['events'][0]['start'])

    def test_B3_saturday_then_where_then_party(self):
        r = self.ask(start='saturday')
        self.assertEqual(self.ask('detail')['status'], 'needs_clarification')
        detail = self.ask('detail', ref=r['events'][1]['ref'])
        self.assertEqual(detail['events'][0]['location'], 'Oak Hall')

    def test_B4_missing_dinner_venue(self):
        self.assertEqual(self.ask(start='friday')['events'][0]['location'], '')

    def test_B5_title_is_not_attendance(self):
        r = self.ask('next', title='dentist')
        self.assertFalse(r['attendees_available'])
        for private in ('uid', 'description', 'private notes', 'recurrence_id'):
            self.assertNotIn(private, json.dumps(r))

    def test_B6_no_optician_within_horizon(self):
        r = self.ask('next', title='optician')
        self.assertEqual((r['total'], r['through']), (0, '2027-06-07'))
        self.assertIn('90 days', r['no_match'])

    def test_B7_new_session_cannot_use_old_ref(self):
        ref = self.ask(start='friday')['events'][0]['ref']
        other = CalendarSession(cache_dir=self.root, clock=lambda: self.now, fetch=self.fail)
        self.assertEqual(other.query(args('detail', ref=ref), TOOLS)['status'], 'needs_clarification')

    def test_C1_recurring_swim_moved(self):
        self.events[5]['recurrence_id'] = '2027-03-13T09:00:00Z'
        r = self.ask('agenda', 'this_weekend')
        self.assertIn('09:00', r['events'][0]['original_start'])
        self.assertEqual(len(r['overlaps']), 1)
        self.assertEqual(titles(r).count('Swimming'), 1)

    def test_daily_exceptions_and_followups_use_current_source_only(self):
        self.events[2]['recurrence_id'] = '2027-03-10T14:00:00Z'
        result = self.ask(start='today')
        piano = result['events'][1]
        self.assertIn('14:00', piano['original_start'])
        self.assertNotIn('_key', piano)
        self.events[2]['location'] = 'New studio'
        self.now += 301
        result = self.ask('detail', ref=piano['ref'])
        self.assertEqual(result['events'][0]['location'], 'New studio')
        self.assertNotIn('previous_location', json.dumps(result))
        self.assertNotIn('Studio', json.dumps(result))

    def test_C2_expired_cache_is_not_change_history(self):
        self.events[5]['location'] = 'East Pool'
        self.ask(start='this_weekend')
        self.now += 301
        self.events[5]['location'] = 'West Pool'
        r = self.ask('agenda', 'this_weekend')
        self.assertNotIn('East Pool', json.dumps(r))
        self.assertFalse(r['change_history_available'])
        self.assertNotIn('East Pool', next((self.root / 'ranges').glob('*.json')).read_text())
        self.assertEqual(r['events'][0]['location'], 'West Pool')

    def test_C3_no_baseline(self):
        r = self.ask('agenda', 'this_weekend')
        self.assertFalse(r['change_history_available'])
        self.assertNotIn('original_start', json.dumps(r))
        self.assertEqual(self.ask('changes', 'this_weekend')['status'], 'needs_clarification')
        self.assertEqual(len(r['overlaps']), 1)

    def test_bounds_permissions_and_no_source_override(self):
        for query in [args(start='2027-03-01', end='2027-04-01'), args(start='2027-02-29'),
                      args(start='today', calendar='InvalidScope'), args(start='today', after='25:00'),
                      args(start='today', action='create'), args(view='delete'), {}, [], args(start='2050-01-01')]:
            self.assertEqual(self.session.query(query, TOOLS)['status'], 'needs_clarification')
        for start in ('today', 'tomorrow', 'this_week', 'friday'):
            with self.assertRaises(PermissionError):
                self.session.query(args(start=start), set())
        self.assertFalse(self.fetches)
        self.ask(start='2027-03-01', end='2027-03-31')
        self.assertEqual(self.fetches, [('2027-03-01', 31)])

    def test_shared_cold_cache_and_failure_at_expiry(self):
        second = CalendarSession(cache_dir=self.root, clock=lambda: self.now, fetch=self.fetch)
        barrier = threading.Barrier(2)
        def read(session):
            barrier.wait(timeout=3)
            return session.query(args(start='this_weekend'), TOOLS)
        with ThreadPoolExecutor(2) as pool:
            reads = list(pool.map(read, [self.session, second]))
        self.assertEqual(sorted(r['cache_hit'] for r in reads), [False, True])
        self.assertEqual(len(self.fetches), 1)
        self.now += 300
        self.session.fetch = lambda *_: (_ for _ in ()).throw(TimeoutError())
        with self.assertRaises(TimeoutError):
            self.ask(start='this_weekend')
        self.events += [{'summary': 'incomplete'}]
        with self.assertRaises(ValueError):
            second.query(args(start='this_weekend'), TOOLS)

    def test_dst_overnight_cancelled_and_midnight(self):
        self.events = [entry('x', 'Trip', '2027-03-27T22:00', '2027-03-28T08:00'),
                       entry('y', 'Cancelled', '2027-03-28', '2027-03-29', status='CANCELLED')]
        r = self.ask(start='2027-03-27', end='2027-03-28')
        self.assertEqual(titles(r), ['Trip'])
        self.assertIn('09:00:00+01:00', r['events'][0]['end'])
        self.now = datetime(2027, 3, 28, 22, 59, tzinfo=LONDON).timestamp()
        self.assertEqual(self.ask(start='this_weekend')['from'], '2027-03-27')
        self.now += 3700
        self.assertEqual(self.ask(start='this_weekend')['from'], '2027-04-03')

    def test_overnight_entry_covers_each_day_and_is_counted_once(self):
        self.events = [entry('trip', 'Trip', '2027-03-12T23:00', '2027-03-14T00:00')]
        self.assertEqual(titles(self.ask(start='this_week')), ['Trip'])
        self.assertEqual(titles(self.ask(start='saturday')), ['Trip'])
        self.assertEqual(titles(self.ask(start='sunday')), [])

    def test_rejected_when_date_rolls_during_fetch(self):
        self.now = datetime(2027, 3, 10, 23, 59, tzinfo=LONDON).timestamp()
        def delayed(*_):
            self.now += 61
            return self.events
        self.session.fetch = delayed
        self.assertEqual(self.ask(start='tomorrow')['status'], 'needs_clarification')

    def test_duration_and_search_do_not_change_source_scope(self):
        result = self.ask('find', start='2027-03-17', title='sam DENTIST!')
        self.assertEqual(titles(result), ['Dentist – Sam'])
        self.assertEqual(self.fetches, [('2027-03-17', 1)])
        self.assertEqual(self.ask(start='friday', before='18:00')['total'], 0)

    def test_only_permitted_session_can_follow_a_reference(self):
        state = bridge.BridgeState('fixture', self.root / 'audit')
        from voice.access import Identity
        original = Identity('desk', 'owner', 'Office', TOOLS)
        for who in (Identity('kitchen', 'owner', 'Kitchen', TOOLS),
                    Identity('desk', 'household', 'Office', TOOLS)):
            self.assertIsNot(state.family_session(original, 'same-id'),
                             state.family_session(who, 'same-id'))
