"""Offline contract checks for Echo's Responses tool loop."""
import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from adapter import ALLOWED_TOOLS, Adapter, Connection, RESPONSES_TOOLS, parse_args


from voice.access import Identity
from voice import HANDLERS
from voice.family import CalendarSession
from voice.query_schema import FIELDS
OWNER = Identity("test-office", "owner", "Office", HANDLERS)


class ResponsesDelegationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.args = SimpleNamespace(state=Path(self.temp.name), voice='cedar',
                                    delegation_mode='responses')
        self.app = Adapter(self.args)
        self.conn = Connection(self.app, AsyncMock(closed=False), OWNER)
        self.conn.send_live = AsyncMock(return_value=True)

    async def asyncTearDown(self):
        if self.app.jobs:
            await asyncio.gather(*self.app.jobs, return_exceptions=True)
        self.app.ledger.db.close()
        self.app.audit.file.close()
        self.temp.cleanup()

    async def test_non_owner_has_no_private_context_delivery_or_henry_admission(self):
        self.app.ledger.begin('private', 'Private request', session_id='prior')
        self.app.ledger.finish('private', 'completed', 'Private answer')
        self.app.active = self.conn
        self.conn.ready = True
        for profile in ('guest', 'household'):
            self.conn.who = Identity('shared', profile, 'Kitchen', frozenset({'family_calendar'}))
            with patch.object(self.app, 'can_speak', return_value=True):
                await self.app.sync_active_state()
                await self.app.deliver_active()
                await self.conn.admission_context()
                self.conn.send_live.assert_not_called()
            result = await self.conn.responses_tool('fake', {'name':'ask_henry','call_id':'fake'})
            self.assertEqual(result['status'], 'unavailable')
            with self.assertRaises(PermissionError):
                await self.app.delegate(self.conn, 'fake', 'Test request', '')
            self.assertEqual(self.app.ledger.get('private')['delivery'], 'pending')

    async def test_shared_startup_excludes_owner_ledger_and_fast_context(self):
        self.conn.who = Identity('shared', 'household', 'Kitchen', frozenset({'family_calendar'}))
        self.app.access.policy['profiles']['household'] = ['family_calendar']
        self.conn.receive = AsyncMock()
        self.conn.watchdog = AsyncMock()
        self.conn.ready = True
        self.conn.start_event.set()
        with patch('adapter.read_api_key', return_value='test'), \
             patch('adapter.ClientSession', return_value=AsyncMock()), \
             patch('adapter.fast_context') as fast, patch.object(self.app.ledger, 'context') as context:
            self.args.prefetch_calendar = True
            with patch('adapter.prefetch_calendar') as warm:
                await self.conn.start({'sample_rate':16000})
                warm.assert_called_once_with({'family_calendar'})
            session = self.conn.send_live.call_args.args[0]['session']
            # Even after the opening turn, the startup minute needs no refresh.
            self.conn.last_activity -= 5
            with patch('adapter.live_clock_context', return_value=self.conn.clock_stamp):
                await self.conn.refresh_clock()
            self.conn.send_live.assert_awaited_once()
            fast.assert_not_called()
            context.assert_not_called()
            self.assertNotIn('ask_henry', json.dumps(session))
            self.assertIn('Kitchen', session['instructions'])
        await asyncio.gather(self.conn.receiver, self.conn.timer)

    async def test_disabled_tools_never_dispatch(self):
        with patch.object(self.conn.calendar, 'query') as read, patch.object(self.conn, 'ask_henry') as send:
            for name in ('ask_henry', 'family_calendar'):
                with patch.object(self.conn, 'who', Identity('test', 'household', '', frozenset())):
                    result = await self.conn.responses_tool('id', {'call_id': 'call', 'name': name})
                    self.assertEqual(result['status'], 'unavailable')
            read.assert_not_called()
            send.assert_not_called()

    async def test_calendar_result_uses_completed_item_and_resumes_once(self):
        self.assertEqual({tool['name'] for tool in RESPONSES_TOOLS},
                         ALLOWED_TOOLS)
        delegation = 'item_1'
        self.conn.responses_delegations[delegation] = {'lower': -1, 'upper': 1000,
                                                       'response_id': 'resp_1'}
        result = {'source': 'family', 'date': '2026-11-22', 'events': [],
                  'cache_hit': True, 'elapsed_ms': 0.2}
        with patch.object(self.conn.calendar, 'query', return_value=result) as read:
            await self.conn.handle_responses_event({'delegation_id': delegation,
                'event': {'type': 'response.created', 'response': {'id': 'resp_1'}}})
            await self.conn.handle_responses_event({'delegation_id': delegation,
                'event': {'type': 'response.output_item.done', 'item': {
                    'type': 'function_call', 'name': 'family_calendar',
                    'call_id': 'call_1', 'arguments': '{}'}}})
            completed = {'delegation_id': delegation,
                         'event': {'type': 'response.completed',
                                   'response': {'id': 'resp_1', 'output': []}}}
            await self.conn.handle_responses_event(completed)
            await self.conn.handle_responses_event(completed)
            await asyncio.gather(*self.app.jobs)
        read.assert_called_once()
        sent = [call.args[0] for call in self.conn.send_live.call_args_list]
        self.assertEqual([event['type'] for event in sent],
                         ['response.item.create', 'response.create'])
        item = sent[0]['item']
        self.assertEqual(item['call_id'], 'call_1')
        self.assertEqual(json.loads(item['output'])['source'], 'family')

    async def test_range_read_and_detail_stay_in_this_session_without_a_job(self):
        now = datetime(2027, 3, 10, 15, tzinfo=ZoneInfo("Europe/London"))
        self.conn.calendar = CalendarSession(cache_dir=Path(self.temp.name) / 'cache',
            clock=now.timestamp, fetch=lambda *_: [
                {'uid': 'fixture', 'summary': 'Trip', 'location': 'Beach',
                 'start': {'date': '2027-03-13'}, 'end': {'date': '2027-03-14'}}])
        def call(identity, **fields):
            return {'type': 'function_call', 'name': 'family_calendar', 'call_id': identity,
                    'arguments': json.dumps({**dict.fromkeys(FIELDS, ''), **fields})}
        self.conn.responses_delegations['q'] = {'response_id': 'r'}
        await self.conn.handle_responses_event({'delegation_id': 'q', 'event': {
            'type': 'response.output_item.done', 'item': call('c', view='agenda', start='this_weekend')}})
        completed = {'delegation_id': 'q', 'event': {
            'type': 'response.completed', 'response': {'id': 'r'}}}
        await self.conn.handle_responses_event(completed)
        await self.conn.handle_responses_event(completed)
        await asyncio.gather(*self.app.jobs)
        sent = [c.args[0] for c in self.conn.send_live.call_args_list]
        self.assertEqual([e['type'] for e in sent], ['response.item.create', 'response.create'])
        event = json.loads(sent[0]['item']['output'])['events'][0]
        detail = call('c2', view='detail', ref=event['ref'])
        result = await self.conn.responses_tool('q', detail)
        self.assertEqual(result['events'][0]['location'], 'Beach')
        self.assertTrue(result['cache_hit'])
        self.assertEqual(self.app.ledger.rows(), [])
        with patch.object(self.conn.calendar, 'query', side_effect=TimeoutError('private')):
            failure = await self.conn.responses_tool('q', detail)
            self.assertEqual(failure['status'], 'unavailable')
            self.assertNotIn('private', json.dumps(failure))

    async def test_both_days_use_one_permission_and_cached_reader(self):
        now = [datetime(2026, 11, 22, 12, tzinfo=ZoneInfo('Europe/London')).timestamp()]
        fetched = []
        self.conn.calendar = CalendarSession(cache_dir=Path(self.temp.name) / 'cache',
            clock=lambda: now[0], fetch=lambda d, n: fetched.append((str(d), n)) or [])
        for day, date in [('today', '2026-11-22'), ('tomorrow', '2026-11-23')]:
            item = {'name': 'family_calendar', 'call_id': day, 'arguments': json.dumps(
                dict(dict.fromkeys(FIELDS, ''), view='agenda', start=day))}
            first = await self.conn.responses_tool('item_1', item)
            second = await self.conn.responses_tool('item_1', item)
            now[0] += 301
            expired = await self.conn.responses_tool('item_1', item)
            self.assertEqual([r['cache_hit'] for r in (first, second, expired)], [False, True, False])
            self.assertEqual(first['from'], date)
            self.assertEqual(fetched[-2:], [(date, 1)] * 2)
        self.assertEqual(self.app.ledger.rows(), [])
        self.conn.who = Identity('shared', 'household', 'Kitchen', frozenset())
        with patch.object(self.conn.calendar, 'query') as disabled:
            result = await self.conn.responses_tool('item_1', item)
            disabled.assert_not_called()
            self.assertEqual(result['status'], 'unavailable')

    async def test_calendar_rejects_source_override_without_reading(self):
        with patch.object(self.conn.calendar, 'fetch') as read:
            result = await self.conn.responses_tool('item_1', {
                'name': 'family_calendar', 'call_id': 'calendar-1',
                'arguments': '{"calendar":"InvalidScope"}'})
        read.assert_not_called()
        self.assertEqual(result['status'], 'needs_clarification')

    async def test_henry_fallback_admits_original_turn_only_once(self):
        self.conn.responses_delegations['item_1'] = {'lower': -1, 'upper': 1000,
                                                      'response_id': 'resp_1'}
        self.conn.fragments = [{'role': 'You', 'delta': 'Turn off the office lights',
                                'start_ms': 0, 'end_ms': 500}]
        first = await self.conn.responses_tool('item_1', {'name': 'ask_henry',
                                                          'call_id': 'call_1',
                                                          'arguments': '{}'})
        second = await self.conn.responses_tool('item_1', {'name': 'ask_henry',
                                                           'call_id': 'call_2',
                                                           'arguments': '{}'})
        self.assertEqual(first['status'], 'pending')
        self.assertEqual(set(first), {'status', 'job_id'})
        self.assertEqual(second, first)
        rows = self.app.ledger.rows("session_id=?", (self.conn.session_id,))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['latest'], 'Turn off the office lights')

    async def test_calendar_failure_returns_unavailable_for_fallback(self):
        with patch.object(self.conn.calendar, 'query', side_effect=RuntimeError('secret')):
            result = await self.conn.responses_tool('item_1', {'name': 'family_calendar',
                                                               'call_id': 'call_1',
                                                               'arguments': '{}'})
        self.assertEqual(result['status'], 'unavailable')
        self.assertNotIn('secret', json.dumps(result))
        self.assertEqual(self.app.ledger.rows(), [])

    async def test_office_session_declares_responses_and_narrow_calendar_tool(self):
        self.app.ledger.begin('previous', 'What have I got on tomorrow?', session_id='old')
        self.app.ledger.finish('previous', 'completed', 'Stale appointment from the previous day')
        self.app.ledger.update('previous', delivery='accepted')
        provider = AsyncMock()
        provider.closed = False
        http = AsyncMock()
        http.ws_connect.return_value = provider
        self.conn.receive = AsyncMock()
        self.conn.watchdog = AsyncMock()
        self.conn.ready = True
        self.conn.start_event.set()
        with patch('adapter.read_api_key', return_value='test-key'), \
             patch('adapter.ClientSession', return_value=http):
            await self.conn.start({'sample_rate': 16000})
        session = self.conn.send_live.call_args.args[0]['session']
        self.assertNotIn('Stale appointment', session['instructions'])
        self.assertNotIn(str(self.app.ledger.path), session['instructions'])
        self.assertIn('Stale appointment', self.app.ledger.context('old'))
        if not ALLOWED_TOOLS:
            self.assertNotIn('delegation', session)
            await asyncio.gather(self.conn.receiver, self.conn.timer)
            return
        self.assertEqual(session['delegation']['type'], 'responses')
        self.assertEqual({tool['name'] for tool in session['delegation']['responses']['tools']},
                         ALLOWED_TOOLS)
        for tool in session['delegation']['responses']['tools']:
            self.assertTrue(tool['strict'])
            self.assertEqual(bool(tool['parameters']['properties']), tool['name'] == 'family_calendar')
        await asyncio.gather(self.conn.receiver, self.conn.timer)

    async def test_saved_henry_result_uses_general_commentary_in_responses_mode(self):
        self.app.active = self.conn
        self.app.ledger.begin('saved-job', 'Check the lights', session_id=self.conn.session_id,
                              delegation_id='call_1')
        self.app.ledger.finish('saved-job', 'completed', 'The lights are off.')
        with patch.object(self.app, 'can_speak', return_value=True):
            await self.app.deliver_active()
        event = self.conn.send_live.call_args.args[0]
        self.assertEqual(event['type'], 'session.commentary.append')
        self.assertIsNone(event['delegation_id'])


class DelegationModeTests(unittest.TestCase):
    def test_office_adapter_rejects_client_delegation(self):
        with patch('sys.argv', ['adapter.py', '--delegation-mode', 'client']), \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                parse_args()
        self.assertEqual(error.exception.code, 2)


if __name__ == '__main__':
    unittest.main()
