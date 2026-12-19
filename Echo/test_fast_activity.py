"""Verified deterministic activity read; all sources and relay mocked here."""
import asyncio
import json
import tempfile
import threading
import time
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock,patch
from zoneinfo import ZoneInfo

from adapter import Adapter,Connection
from durable_jobs import Ledger,activity_reply,is_fast_activity_request


def evidence(spelling=56,seconds=None):
    return {'requested_date':'2026-11-15','checked_at':'2026-11-16T08:00:00+00:00','duration_seconds':.8,
            'sources':[{'source':'spelling','date':'2026-11-15','verified':spelling is not None,'summary':{'attemptsToday':spelling}},
                       {'source':'ttrs','date':'2026-11-15','verified':seconds is not None,'summary':{'secondsPlayed':seconds},'error':'source_fetch_failed'}]}


from voice.access import Identity
from voice import HANDLERS
OWNER = Identity("test-office", "owner", "Office", HANDLERS)


class FastActivityGrammarTests(unittest.TestCase):
    def test_only_exact_date_specific_activity_queries_qualify(self):
        for text in ('How much homework did Student do yesterday?', 'Hey Jarvis, how much homework has Student done today?', 'And how much homework did Student do on 2026-11-15?'):
            with self.subTest(text=text):self.assertTrue(is_fast_activity_request(text))
        for text in ('How much homework did Student do yesterday and send Example Contact a message?', 'How much homework did Student do this week?', 'What homework does Student have today?', 'How much homework did Guest do yesterday?', 'How much homework did Student do?', 'How much homework did Student do tomorrow?', 'How much homework did Student do today and yesterday?', 'How much homework did Student do on 2026-99-99?', 'How much homework did Student do on 2999-01-01?', 'Turn on office lights'):
            with self.subTest(text=text):self.assertFalse(is_fast_activity_request(text))

    def test_verified_count_with_source_failure_never_invents_zero_or_total(self):
        reply=activity_reply(evidence())
        self.assertIn('Sunday 15 November',reply)
        self.assertIn('56 spelling attempts',reply)
        self.assertIn('could not verify Times Tables Rock Stars',reply)
        self.assertIn('Reading and handwriting were not checked',reply)
        self.assertIn('total homework time is unknown',reply)
        self.assertNotIn('41',reply)

    def test_verified_zero_and_ttrs_seconds_remain_exact(self):
        reply=activity_reply(evidence(0,322))
        self.assertIn('0 spelling attempts',reply)
        self.assertIn('5 minutes and 22 seconds',reply)
        self.assertIn('total homework time is unknown',reply)

    def test_malformed_wrong_date_or_duplicate_source_cannot_be_spoken_as_verified(self):
        for malformed in ('wrong_date','duplicate','string_count','bool_count','nan_seconds'):
            ev=evidence(56,322)
            if malformed=='wrong_date':ev['sources'][0]['date']='2026-11-14'
            elif malformed=='duplicate':ev['sources'].append(ev['sources'][0])
            elif malformed=='string_count':ev['sources'][0]['summary']['attemptsToday']='56'
            elif malformed=='bool_count':ev['sources'][0]['summary']['attemptsToday']=True
            else:ev['sources'][1]['summary']['secondsPlayed']=float('nan')
            reply=activity_reply(ev)
            if malformed=='nan_seconds':self.assertIn('could not verify Times Tables Rock Stars',reply)
            else:self.assertNotIn('56 spelling',reply)


class FastActivityDurabilityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.state=Path(self.tmp.name)
        self.app=Adapter(Namespace(state=self.state,voice='cedar',idle_seconds=180,max_session=1800,delivery_gap_seconds=0))
        self.conn=Connection(self.app, AsyncMock(), OWNER);self.conn.send_live=AsyncMock(return_value=True)
        self.fetch=patch('durable_jobs.freshness.evidence_for',return_value=evidence());self.fetch_mock=self.fetch.start()
        self.submit=patch('durable_jobs.relay.submit_delegate',return_value='relay');self.submit_mock=self.submit.start()
    async def asyncTearDown(self):
        await self.app.stop_jobs();await self.app.finish_submissions()
        self.fetch.stop();self.submit.stop();self.app.audit.file.close();self.app.ledger.db.close();self.tmp.cleanup()
    async def add(self,identity,text='How much homework did Student do yesterday?'):
        await self.app.delegate(self.conn,identity,text,'context')
        return f'{self.conn.session_id}:{identity}'
    async def tick(self):
        await self.app.process_jobs()
        if self.app.submissions:await asyncio.gather(*self.app.submissions)

    async def test_one_fresh_fetch_no_owner_admission_and_original_result_delivery(self):
        job=await self.add('homework');await self.tick();await self.tick()
        row=self.app.ledger.get(job)
        self.assertEqual(self.fetch_mock.call_count,1)
        self.submit_mock.assert_not_called()
        self.assertEqual(row['execution'],'student_activity');self.assertEqual(row['status'],'completed')
        self.assertEqual(json.loads(row['source_evidence'])['sources'][0]['summary']['attemptsToday'],56)
        self.assertEqual(row['delivery'],'pending')
        self.conn.ready=True;self.app.active=self.conn
        await self.app.deliver_active();row=self.app.ledger.get(job)
        self.assertEqual(row['delivery'],'submitted')
        self.app.provider_delivery_event({'type':'session.commentary.appended','client_event_id':row['delivery_id']})
        self.assertEqual(self.app.ledger.get(job)['delivery'],'accepted')
        await self.tick();self.assertEqual(self.fetch_mock.call_count,1)

    async def test_pending_local_read_recovers_same_job_after_adapter_restart(self):
        job=await self.add('recover');self.app.ledger.update(job,status='waiting',worker='agent:codex:voice-echo-office-read-1',execution='student_activity',dispatched=time.time())
        identity=self.app.ledger.get(job)['relay_id']
        self.app.ledger.db.close();self.app.ledger=Ledger(self.state/'delegations.sqlite3')
        await self.tick()
        self.assertEqual(self.app.ledger.get(job)['relay_id'],identity)
        self.assertEqual(self.app.ledger.get(job)['status'],'completed')
        self.assertEqual(self.fetch_mock.call_count,1);self.submit_mock.assert_not_called()
        self.app.ledger.db.close();self.app.ledger=Ledger(self.state/'delegations.sqlite3')
        await self.tick();self.assertEqual(self.fetch_mock.call_count,1)

    async def test_concurrent_monitor_ticks_do_not_fetch_twice(self):
        entered=threading.Event();release=threading.Event()
        def blocking(text,**kwargs):entered.set();release.wait(3);return evidence()
        self.fetch_mock.side_effect=blocking
        job=await self.add('slow');await self.app.process_jobs()
        await asyncio.to_thread(entered.wait,2)
        try:
            await self.app.process_jobs();await self.app.process_jobs()
            self.assertEqual(self.fetch_mock.call_count,1)
            self.assertEqual(len(self.app.local_reads),1)
            self.assertEqual(self.app.ledger.get(job)['status'],'waiting')
        finally:
            release.set();await asyncio.gather(*self.app.submissions)
        self.assertEqual(self.app.ledger.get(job)['status'],'completed')

    async def test_source_exception_finishes_truthfully_without_model_retry_or_raw_error(self):
        self.fetch_mock.side_effect=RuntimeError('raw credential must not leak')
        job=await self.add('failure');await self.tick();await self.tick()
        row=self.app.ledger.get(job)
        self.assertEqual(row['status'],'failed');self.assertEqual(row['delivery'],'pending')
        self.assertIn('could not verify',row['reply']);self.assertNotIn('credential',row['reply'])
        self.assertEqual(row['error'],'RuntimeError');self.assertEqual(self.fetch_mock.call_count,1)
        self.submit_mock.assert_not_called()

    async def test_mixed_mutation_and_broader_queries_keep_original_owner_route(self):
        action=await self.add('action','How much homework did Student do yesterday and turn on the lights?')
        broad=await self.add('broad','What homework does Student have today?')
        await self.tick()
        self.fetch_mock.assert_not_called();self.assertEqual(self.submit_mock.call_count,2)
        self.assertFalse(self.app.ledger.get(action)['read_only'])
        self.assertEqual(self.app.ledger.get(action)['execution'],'relay')
        self.assertEqual(self.app.ledger.get(broad)['execution'],'relay')

    async def test_local_reads_stay_bounded_by_existing_three_read_lanes(self):
        entered=threading.Event();release=threading.Event()
        def blocking(text,**kwargs):entered.set();release.wait(3);return evidence()
        self.fetch_mock.side_effect=blocking
        jobs=[await self.add(str(n)) for n in range(4)]
        await self.app.process_jobs();await asyncio.to_thread(entered.wait,2)
        try:
            self.assertEqual(len(self.app.local_reads),3)
            self.assertEqual(self.app.ledger.get(jobs[3])['status'],'queued')
        finally:
            release.set();await asyncio.gather(*self.app.submissions)
        await self.tick();self.assertEqual(self.fetch_mock.call_count,4)
        self.submit_mock.assert_not_called()

    async def test_relative_date_is_pinned_to_admission_across_midnight_restart(self):
        job=await self.add('midnight')
        requested=datetime(2026,11,15,23,59,tzinfo=ZoneInfo('Europe/London'))
        self.app.ledger.db.execute('UPDATE jobs SET created=? WHERE id=?',(requested.timestamp(),job));self.app.ledger.db.commit()
        self.app.ledger.update(job,status='waiting',worker='agent:codex:voice-echo-office-read-1',execution='student_activity',dispatched=requested.timestamp())
        self.app.ledger.db.close();self.app.ledger=Ledger(self.state/'delegations.sqlite3')
        await self.tick()
        self.assertEqual(self.fetch_mock.call_args.kwargs['now'],requested)
        from freshness import requested_date
        self.assertEqual(requested_date('How much homework did Student do yesterday?',self.fetch_mock.call_args.kwargs['now']),'2026-11-14')


if __name__=='__main__':unittest.main()
