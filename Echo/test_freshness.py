import json
import importlib.util
import subprocess
import sys
import unittest
from datetime import datetime
from unittest.mock import patch, Mock
from zoneinfo import ZoneInfo
import freshness
import relay

NOW = datetime(2026,11,16,8,tzinfo=ZoneInfo('Europe/London'))
class FreshnessTests(unittest.TestCase):
    def test_ttrs_curfew_boundary_and_unverified_result(self):
        script = freshness.SCRIPTS['ttrs']
        spec = importlib.util.spec_from_file_location('jarvis_ttrs_curfew_test', script)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        with patch.dict(sys.modules, {'requests': Mock()}):
            spec.loader.exec_module(module)
        error = module.TTRSError('TTRS authentication failed (HTTP 403)')
        london = ZoneInfo('Europe/London')
        self.assertFalse(module.expected_overnight_403(error, datetime(2026, 11, 22, 20, 29, tzinfo=london)))
        self.assertTrue(module.expected_overnight_403(error, datetime(2026, 11, 22, 20, 30, tzinfo=london)))
        self.assertTrue(module.expected_overnight_403(error, datetime(2026, 11, 23, 6, 59, tzinfo=london)))
        self.assertFalse(module.expected_overnight_403(error, datetime(2026, 11, 23, 7, tzinfo=london)))
        process = Mock(returncode=0)
        process.communicate.return_value = (json.dumps({
            'status': 'expected_unavailable', 'reason': 'overnight_http_403', 'verified': False,
            'message': 'private provider message'}), '')
        with patch('freshness.subprocess.Popen', return_value=process):
            evidence = freshness._fetch('ttrs', '2026-11-22')
        self.assertFalse(evidence['verified'])
        self.assertEqual(evidence['error'], 'source_overnight_unavailable')
        self.assertNotIn('private provider message', json.dumps(evidence))

    def test_readers_are_repo_owned(self):
        for script in freshness.SCRIPTS.values():
            self.assertTrue(script.is_file(), script)
            self.assertEqual(script.parent, freshness.READERS)
        self.assertTrue((freshness.READERS / 'words.ts').is_file())

    def test_requested_day_not_stale_history(self):
        self.assertEqual(freshness.requested_date('How much homework did Student do yesterday?',NOW),'2026-11-15')
        self.assertEqual(freshness.requested_date('Student spelling today?',NOW),'2026-11-16')
        self.assertEqual(freshness.requested_date('Student homework 2026-11-14?',NOW),'2026-11-14')
        self.assertEqual(freshness.requested_date('Student homework status?',NOW),'2026-11-16')
    def test_ambiguous_ranges_and_unrelated_not_defaulted(self):
        for q in ['Student homework this week?','Student homework 15 November?','Student homework yesterday and today?', 'Student homework 2026-11-14 to 2026-11-15?', 'Student homework next week?', 'Guest homework today?', 'turn on lights', 'Student homework 2026-11-17?', 'Student homework since 2026-11-14?', 'Student homework 15/11?', 'Student homework day before yesterday?', 'Student homework after yesterday?', 'Student homework from 2026-11-14?', 'Student homework past couple of days?']:
            self.assertIsNone(freshness.requested_date(q,NOW),q)
    def test_explicit_date_and_private_projection(self):
        p=Mock(returncode=0)
        p.communicate.return_value=(json.dumps({'date':'2026-11-15','attemptsToday':56,'correctToday':49,'wrongToday':7,'secret':'do not expose'}),'')
        with patch('freshness.subprocess.Popen',return_value=p) as call:
            evidence=freshness._fetch('spelling','2026-11-15')
        self.assertTrue(evidence['verified'])
        self.assertEqual(evidence['summary']['attemptsToday'],56)
        self.assertNotIn('secret',json.dumps(evidence))
        self.assertEqual(call.call_args.args[0][-3:],['--date','2026-11-15','--json'])
    def test_wrong_source_date_rejected(self):
        p=Mock(returncode=0)
        p.communicate.return_value=(json.dumps({'date':'2026-11-16','attemptsToday':0}),'')
        with patch('freshness.subprocess.Popen',return_value=p):
            self.assertEqual(freshness._fetch('spelling','2026-11-15')['error'],'source_date_mismatch')
    def test_failure_not_zero_or_raw_credential_error(self):
        p=Mock(returncode=1)
        p.communicate.return_value=('secret','secret')
        with patch('freshness.subprocess.Popen',return_value=p):
            evidence=freshness._fetch('ttrs','2026-11-15')
        self.assertFalse(evidence['verified'])
        self.assertNotIn('summary',evidence)
        self.assertNotIn('secret',json.dumps(evidence))
    def test_prompt_overrides_stale_context_no_action_fetch(self):
        with patch('freshness.context_for',return_value='fresh verified 56') as get:
            result=relay.prompt('Student homework yesterday?','','old41',read_only=True)
            self.assertIn('fresh verified 56',result)
            self.assertIn('Fresh evidence for this request:',result)
            relay.prompt('Mark Student homework done','','',read_only=False)
            self.assertEqual(get.call_count,1)
    def test_two_sources_parallel_no_cache(self):
        with patch('freshness._fetch',side_effect=lambda kind,day:{'source':kind,'date':day,'verified':kind=='spelling'}) as get:
            data=freshness.evidence_for('Student homework yesterday?',NOW)
            self.assertEqual(get.call_count,2)
            self.assertEqual(data['requested_date'],'2026-11-15')
            self.assertEqual(len(data['sources']),2)
            freshness.evidence_for('Student homework yesterday?',NOW)
            self.assertEqual(get.call_count,4)

    def test_malformed_source_types_cannot_escape_or_be_verified(self):
        fixtures = [('spelling', []), ('spelling', {'date':'2026-11-15','attemptsToday':True}),
                    ('spelling', {'date':'2026-11-15','attemptsToday':-1}),
                    ('spelling', {'date':'2026-11-15','attemptsToday':56,'greenWordsToday':'secret'}),
                    ('ttrs', {'days':None}), ('ttrs', {'days':['bad']}),
                    ('ttrs', {'days':[{'date':'2026-11-15','summary':None}]}),
                    ('ttrs', {'days':[{'date':'2026-11-15','summary':{'secondsPlayed':True}}]}),
                    ('ttrs', {'days':[{'date':'2026-11-15','summary':{'secondsPlayed':float('nan')}}]})]
        for kind, data in fixtures:
            p=Mock(returncode=0); p.communicate.return_value=(json.dumps(data),'')
            with patch('freshness.subprocess.Popen',return_value=p):
                evidence=freshness._fetch(kind,'2026-11-15')
            self.assertFalse(evidence['verified'], data)
            self.assertEqual(evidence['error'],'source_schema_mismatch')
            self.assertIn('duration_seconds', evidence)

    def test_spelling_word_lists_preserved_with_correct_types(self):
        p=Mock(returncode=0)
        p.communicate.return_value=(json.dumps({'date':'2026-11-15','attemptsToday':56,'greenWordsToday':['because'],'miniTestsToday':[],'remasteredToday':[]}), '')
        with patch('freshness.subprocess.Popen',return_value=p):
            evidence=freshness._fetch('spelling','2026-11-15')
        self.assertTrue(evidence['verified'])
        self.assertEqual(evidence['summary']['greenWordsToday'], ['because'])

    def test_timeout_cleanup_is_bounded_and_private(self):
        p=Mock(pid=123)
        p.communicate.side_effect=subprocess.TimeoutExpired('private source',22)
        with patch('freshness.subprocess.Popen',return_value=p), patch('os.killpg') as kill:
            evidence=freshness._fetch('spelling','2026-11-15',timeout=.1)
        self.assertEqual(evidence['error'],'source_timeout')
        self.assertEqual(p.communicate.call_args_list[-1].kwargs['timeout'],2)
        p.stdout.close.assert_called_once(); p.stderr.close.assert_called_once()
        kill.assert_called_once()

if __name__=='__main__':unittest.main()
