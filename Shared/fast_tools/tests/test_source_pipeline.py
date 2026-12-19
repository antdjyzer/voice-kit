"""Real exporters -> child merger -> refresh -> public tools, no live accounts."""
import tempfile
from pathlib import Path
import unittest
from fast_tools.core import Store, Tools, Policy
from fast_tools.providers import ChildSources
from fast_tools.refresh import Refresher
from fast_tools.student_source import export_homework
from fast_tools.guest_source import maths_projection, observation, school_projection

NOW = observation('2026-11-21T12:00:00Z').timestamp()

class SourcePipelineTests(unittest.TestCase):
    def test_partial_source_failure_and_child_freshness_through_query(self):
        now = [NOW]
        def offline(_):
            raise OSError('fixture outage')
        raw = {'schema_version':1, 'source':'sparx_maths', 'verified':True,
               'checked_at':'2026-11-21T12:00:00Z', 'student':'Fixture',
               'school':'Example School', 'homework':[]}
        sources = ChildSources({
            'student':lambda:export_homework('/fixture',run=offline,clock=lambda:now[0]),
            'guest':lambda:maths_projection(raw,'Fixture')})
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'cache',clock=lambda:now[0])
            refresh = Refresher(store,{'homework':sources})
            tools = Tools(store,Policy(frozenset(['homework']),frozenset(['student','guest'])))
            self.assertTrue(refresh.refresh('homework'))
            student = tools.call('homework.get_status',{'child':'student'})
            self.assertEqual(student['data']['ttrs']['status'],'unavailable')
            self.assertEqual(student['data']['reading']['completion'],'unknown')
            self.assertEqual(tools.call('homework.get_status',{'child':'guest'})['data']['assignments'],[])
            now[0] += 301
            self.assertTrue(refresh.refresh('homework'))
            stale = tools.call('homework.get_status',{'child':'guest'})
            self.assertEqual(stale['status'],'stale')
            self.assertIsNone(stale['data'])
            self.assertEqual(tools.call('homework.get_status',{'child':'student'})['status'],'fresh')

    def test_dated_timetable_through_refresh_and_missing_day(self):
        ics = ('BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART:20261123T090000Z\n'
               'DTEND:20261123T100000Z\nSUMMARY:Maths\nLOCATION:R2\n'
               'END:VEVENT\nEND:VCALENDAR\n')
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'cache',clock=lambda:NOW)
            source = ChildSources({'guest':lambda:school_projection(ics,observation('2026-11-21T12:00:00Z'))})
            self.assertTrue(Refresher(store,{'school':source}).refresh('school'))
            tools = Tools(store,Policy(frozenset(['school']),frozenset(['guest'])))
            result = tools.call('school.get_day',{'child':'guest','day':'2026-11-23'})
            self.assertEqual(result['data']['first_lesson_room'],'R2')
            self.assertEqual(tools.call('school.get_day',{'child':'guest','day':'tomorrow'})['status'],'unavailable')
