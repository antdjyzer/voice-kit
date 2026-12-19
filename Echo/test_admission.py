"""Responses-owned admission: transcripts alone never start durable work."""
import asyncio
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock, patch

from adapter import Adapter, Connection, live_clock_context


from voice.access import Identity
from voice import HANDLERS
OWNER = Identity("test-office", "owner", "Office", HANDLERS)


class AdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.adapter = Adapter(Namespace(state=Path(self.tmp.name), voice='cedar',
                                         idle_seconds=180, max_session=1800))
        self.conn = Connection(self.adapter, AsyncMock(closed=False), OWNER)
        self.conn.send_live = AsyncMock(return_value=True)
        self.conn.ready = True
        self.conn.last_activity -= 5
        self.adapter.active = self.conn

    async def asyncTearDown(self):
        await self.adapter.stop_jobs()
        await self.adapter.finish_submissions()
        if self.adapter.jobs:
            await asyncio.gather(*self.adapter.jobs, return_exceptions=True)
        self.adapter.audit.file.close()
        self.adapter.ledger.db.close()
        self.tmp.cleanup()

    def utterance(self, text, start=1000, end=2000, role='You'):
        self.conn.fragments.append({'role': role, 'delta': text,
                                    'start_ms': start, 'end_ms': end})

    async def ask_henry(self, identity, lower, upper, call_id=None):
        await self.conn.on_delegation_created(identity, lower, upper, 'response-'+identity)
        return await self.conn.responses_tool(identity, {'name': 'ask_henry',
            'call_id': call_id or 'call-'+identity, 'arguments': '{}'})

    def rows(self):
        return self.adapter.ledger.rows()

    async def test_transcript_and_delegation_without_function_call_start_no_job(self):
        self.utterance('Turn off the office lights')
        await self.conn.refresh_clock()
        await self.conn.on_delegation_created('handoff', -1, 2000, 'response-1')
        self.assertEqual(self.rows(), [])
        self.assertEqual([call.args[0]['type'] for call in self.conn.send_live.call_args_list],
                         ['session.thinking.append'])

    async def test_london_clock_refreshes_without_admitting_work(self):
        with patch('adapter.live_clock_context', side_effect=['minute one', 'minute one', 'minute two']):
            await self.conn.refresh_clock()
            await self.conn.refresh_clock()
            await self.conn.refresh_clock()
        self.assertEqual(self.conn.send_live.await_count, 2)
        self.assertEqual(self.rows(), [])

    async def test_clock_rollover_during_a_turn_waits_for_quiet_and_coalesces(self):
        self.conn.clock_stamp = 'previous minute'
        self.conn.last_activity = 10.0
        with patch('adapter.live_clock_context', return_value='new minute'), \
             patch('adapter.time.monotonic', return_value=11.2):
            await self.conn.refresh_clock()
            self.conn.send_live.assert_not_called()
        self.conn.last_activity = 11.5  # The final transcript fragment arrived.
        with patch('adapter.live_clock_context', return_value='latest minute'), \
             patch('adapter.time.monotonic', return_value=13.0) as clock:
            await self.conn.refresh_clock()
            self.conn.send_live.assert_not_called()
            self.conn.output_active = True
            clock.return_value = 14.0
            await self.conn.refresh_clock()
            self.conn.send_live.assert_not_called()
            self.conn.output_active = False
            await self.conn.refresh_clock()
            await self.conn.refresh_clock()
        self.conn.send_live.assert_awaited_once()
        self.assertIn('latest minute', self.conn.send_live.await_args.args[0]['content'])
        self.assertEqual(self.rows(), [])

    def test_london_clock_includes_date_zone_and_dst(self):
        from datetime import datetime, timezone
        self.assertIn('2026-07-01 13:05 BST', live_clock_context(
            datetime(2026, 7, 1, 12, 5, tzinfo=timezone.utc)))
        self.assertIn('2026-11-16 12:05 GMT', live_clock_context(
            datetime(2026, 11, 16, 12, 5, tzinfo=timezone.utc)))

    async def test_overlapping_request_needs_its_own_responses_call(self):
        self.utterance("And what is Guest's first class tomorrow", 19000, 21600)
        first = await self.ask_henry('guest', -1, 21600)
        self.assertEqual(first['status'], 'pending')
        self.utterance('Checking that now.', 21800, 22600, 'Henry')
        self.utterance('And how much homework did Student do today', 32200, 34600)
        await self.conn.refresh_clock()
        self.assertEqual(len(self.rows()), 1)
        second = await self.ask_henry('student', 21600, 34600)
        self.assertEqual(second['status'], 'pending')
        self.assertEqual({row['latest'] for row in self.rows()}, {
            "And what is Guest's first class tomorrow",
            'And how much homework did Student do today'})
        self.assertEqual(len({row['relay_id'] for row in self.rows()}), 2)

    async def test_duplicate_calls_for_one_spoken_span_admit_one_job(self):
        self.utterance('How much homework did Student do today?')
        first = await self.ask_henry('first', -1, 2000)
        second = await self.ask_henry('duplicate', -1, 2000)
        self.assertEqual(first['job_id'], second['job_id'])
        self.assertEqual(len(self.rows()), 1)

    async def test_concurrent_calls_for_one_span_admit_one_job(self):
        self.utterance('How much homework did Student do today?')
        first, second = await asyncio.gather(
            self.ask_henry('first', -1, 2000),
            self.ask_henry('duplicate', -1, 2000))
        self.assertEqual(first['job_id'], second['job_id'])
        self.assertEqual(len(self.rows()), 1)

    async def test_same_words_at_later_span_are_distinct_requests(self):
        self.utterance('What is my next delivery?')
        await self.ask_henry('first', -1, 2000)
        self.utterance('Your delivery is tomorrow.', 2200, 2600, 'Henry')
        self.utterance('What is my next delivery?', 7000, 8000)
        await self.ask_henry('second', 2000, 8000)
        self.assertEqual(len(self.rows()), 2)

    async def test_earlier_action_is_not_replayed_for_later_read(self):
        self.utterance('Turn off the office lights')
        await self.ask_henry('action', -1, 2000)
        self.utterance('I have that request.', 2200, 2600, 'Henry')
        self.utterance('How much homework did Student do today?', 7000, 8000)
        await self.ask_henry('read', 2000, 8000)
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(sum(not row['read_only'] for row in self.rows()), 1)
        self.assertEqual(sum('homework' in row['latest'] for row in self.rows()), 1)

    async def test_model_handoff_keeps_transcript_tail_after_acknowledgment(self):
        self.utterance('And how much homework did Student do', 32200, 34000)
        self.utterance("I'll check that", 33800, 34400, 'Henry')
        self.utterance(' today', 34400, 34600)
        await self.ask_henry('student', 32200, 34600)
        self.assertEqual(self.rows()[0]['latest'], 'And how much homework did Student do today')

    async def test_failed_persistence_can_retry_without_claiming_success(self):
        self.utterance('How much homework did Student do today?')
        with patch.object(self.adapter.ledger, 'begin', side_effect=RuntimeError('private storage error')):
            first = await self.ask_henry('student', -1, 2000)
        self.assertEqual(first['status'], 'unavailable')
        self.assertNotIn('private storage error', str(first))
        self.assertEqual(self.rows(), [])
        second = await self.ask_henry('student', -1, 2000)
        self.assertEqual(second['status'], 'pending')
        self.assertEqual(len(self.rows()), 1)

    async def test_admission_supplies_silent_state_without_scripted_receipt(self):
        self.utterance('What is on my shopping list?')
        await self.ask_henry('shopping', -1, 2000)
        events = [call.args[0] for call in self.conn.send_live.call_args_list]
        self.assertTrue(any(event['type'] == 'session.thinking.append'
                            and 'queued' in event['content'] for event in events))
        self.assertFalse(any(event['type'] == 'session.commentary.append' for event in events))

    async def test_mixed_action_is_admitted_to_serialized_lane(self):
        self.utterance('What is on my list and delete the first item?')
        result = await self.ask_henry('mixed', -1, 2000)
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(len(self.rows()), 1)
        self.assertFalse(self.rows()[0]['read_only'])


if __name__ == '__main__':
    unittest.main()
