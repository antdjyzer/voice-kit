import asyncio,tempfile,time,unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock
from adapter import Adapter,Connection,PROMPT
from durable_jobs import speech_context

from voice.access import Identity
from voice import HANDLERS
OWNER = Identity("test-office", "owner", "Office", HANDLERS)


class SpeechFidelityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.app=Adapter(Namespace(state=Path(self.temp.name),voice='cedar',idle_seconds=180,max_session=1800))
        self.c=Connection(self.app, AsyncMock(), OWNER);self.c.ready=True;self.c.send_live=AsyncMock(return_value=True);self.app.active=self.c
        self.app.ledger.begin('job','Weather question',session_id=self.c.session_id,read_only=True)
    async def asyncTearDown(self):
        self.app.audit.file.close();self.app.ledger.db.close();self.temp.cleanup()
    async def test_queued_to_waiting_silent_transition_without_repetition(self):
        await self.app.sync_active_state();self.assertEqual(self.c.send_live.await_count,1)
        self.assertIn('job 1: queued',self.c.send_live.call_args.args[0]['content'])
        self.app.ledger.update('job',status='waiting');await self.app.sync_active_state()
        self.assertEqual(self.c.send_live.await_count,2);self.assertIn('job 1: waiting',self.c.send_live.call_args.args[0]['content'])
        self.app.ledger.update('job',status='waiting');await self.app.sync_active_state()
        self.assertEqual(self.c.send_live.await_count,2)
        self.assertTrue(all(call.args[0]['type']=='session.thinking.append' for call in self.c.send_live.call_args_list))
        self.assertEqual(self.app.ledger.get('job')['delivery'],'pending')
    async def test_muted_closed_and_not_ready_defer_silent_state_until_ready(self):
        for attr in ('muted','closing'):
            setattr(self.c,attr,True);await self.app.sync_active_state();setattr(self.c,attr,False)
        self.c.ready=False;await self.app.sync_active_state();self.c.send_live.assert_not_called()
        self.c.ready=True;await self.app.sync_active_state();self.assertEqual(self.c.send_live.await_count,1)
    async def test_reconnect_reports_pending_from_previous_voice_session(self):
        self.app.ledger.update('job',status='waiting')
        new=Connection(self.app, AsyncMock(), OWNER);new.ready=True;new.send_live=AsyncMock(return_value=True);self.app.active=new
        await self.app.sync_active_state();self.assertIn('job 1: waiting',new.send_live.call_args.args[0]['content'])
    async def test_concurrent_sync_deduplicates_and_delivery_transition_refreshes(self):
        await asyncio.gather(self.app.sync_active_state(),self.app.sync_active_state())
        self.assertEqual(self.c.send_live.await_count,1)
        self.app.ledger.finish('job','completed','exact verified result')
        await self.app.sync_active_state();self.assertIn('1 completed result(s)',self.c.send_live.call_args.args[0]['content'])
        self.app.ledger.update('job',delivery='accepted');await self.app.sync_active_state()
        self.assertIn('0 completed result(s)',self.c.send_live.call_args.args[0]['content'])
        self.assertEqual(self.app.ledger.get('job')['reply'],'exact verified result')
    async def test_silent_failure_never_changes_job_or_prevents_retry(self):
        self.c.send_live=AsyncMock(side_effect=ConnectionError('offline'))
        await self.app.sync_active_state();self.assertEqual(self.app.ledger.get('job')['status'],'queued')
        self.c.send_live=AsyncMock(return_value=True);await self.app.sync_active_state();self.c.send_live.assert_awaited_once()
    def test_exact_speech_preserves_uncertainty_numbers_date_and_place(self):
        text='Monday 16 November at 08:45 in LAB1. Reading and handwriting were not checked, so total homework time is unknown.'
        wrapped=speech_context(text);self.assertIn(text,wrapped);self.assertNotIn('<say>',wrapped);self.assertNotIn('verbatim',wrapped)
        self.assertIn('NEVER not done',PROMPT);self.assertLessEqual(len(speech_context('detail '*1000)),1100)
