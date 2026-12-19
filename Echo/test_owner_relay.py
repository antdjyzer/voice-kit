import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
import owner_relay
import relay


class OwnerRelayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        _, self.spool = relay.prepare(self.state)
        self.identity = str(uuid.uuid4())
        self.request = {'version': 2, 'id': self.identity, 'created': time.time(),
                        'expires': time.time()+3600, 'sessionKey': relay.TARGET,
                        'message': relay.correlated_message('Read-only smoke', self.identity)}
        relay.write_once(self.spool / (self.identity+'.request.json'), self.request)
        self.calls = []
        self.history = {'messages': []}

    def tearDown(self): self.temp.cleanup()

    async def rpc(self, method, params):
        self.calls.append((method, params))
        if method == 'chat.send': return {'status': 'started', 'runId': 'test-run'}
        return self.history

    async def test_staging_never_sends_or_reads_the_live_conversation(self):
        self.request['resultContract'] = 5
        (self.spool/(self.identity+'.request.json')).write_text(json.dumps(self.request))
        worker = owner_relay.OwnerRelay(self.state, self.rpc, staging=True)
        self.history = {'messages': [dict(self.message('Step 3 of 10', 'pending'), channel='commentary')]}
        await worker.cycle()
        self.assertEqual(relay.progress_counts(relay.get_job_state(self.identity, self.state), self.identity),
                         (3, 10))
        self.history['messages'].append(self.message('Verified.', 'completed'))
        await worker.cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Verified.')
        self.assertEqual([method for method, _ in self.calls], ['chat.send', 'chat.history', 'chat.history'])
        self.assertEqual({params['sessionKey'] for _, params in self.calls}, {relay.TARGET + '-staging'})
        stage = {worker.session_key(key) for key in owner_relay.TARGETS}
        self.assertEqual(len(stage), 4)
        self.assertTrue(stage.isdisjoint(owner_relay.TARGETS))

    async def test_single_owner_admission_and_restart_observation(self):
        first = owner_relay.OwnerRelay(self.state, self.rpc)
        await first.cycle()
        second = owner_relay.OwnerRelay(self.state, self.rpc)
        self.history = {'messages': [{'role': 'assistant', 'channel': 'final',
                         'content': f'<voice-result id="{self.identity}">Verified</voice-result>'}]}
        await second.cycle()
        sends = [params for method, params in self.calls if method == 'chat.send']
        self.assertEqual(len(sends), 1)
        self.assertEqual(sends[0]['idempotencyKey'], self.identity)
        self.assertFalse(sends[0]['deliver'])
        self.assertGreaterEqual(sends[0]['timeoutMs'], 3599000)
        self.assertTrue(sends[0]['suppressCommandInterpretation'])
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Verified')

    async def test_uncertain_admission_is_never_replayed(self):
        async def lost_ack(method, params):
            if method == 'chat.send':
                self.calls.append((method, params))
                raise TimeoutError()
            return {'messages': []}
        await owner_relay.OwnerRelay(self.state, lost_ack).cycle()
        await owner_relay.OwnerRelay(self.state, lost_ack).cycle()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(relay.get_job_state(self.identity, self.state)['status'], 'uncertain')
        self.assertIsNone(relay.get_result(self.identity, self.state))

    async def test_foreign_target_not_admitted(self):
        self.request['sessionKey'] = 'agent:other:main'
        (self.spool/(self.identity+'.request.json')).write_text(json.dumps(self.request))
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertFalse(self.calls)

    async def test_expired_unclaimed_not_admitted(self):
        self.request['expires'] = time.time()-1
        (self.spool/(self.identity+'.request.json')).write_text(json.dumps(self.request))
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertFalse(self.calls)

    async def test_delayed_final_on_older_page(self):
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        async def older(method, params):
            self.assertEqual(method, 'chat.history')
            if params.get('offset') == 100:
                return {'messages': [{'role':'assistant', 'content':f'<voice-result id="{self.identity}">Late result</voice-result>'}]}
            return {'messages': [], 'hasMore': True}
        await owner_relay.OwnerRelay(self.state, older).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Late result')

    def test_not_agent_shell(self):
        with patch.dict(os.environ, {'OPENCLAW_SHELL': 'exec'}):
            with self.assertRaises(RuntimeError): owner_relay.owner_process_guard()

    def test_only_correlated_terminal_assistant_reply(self):
        good = {'role':'assistant', 'channel':'final', 'content': f'<voice-result id="{self.identity}">Good</voice-result>'}
        for bad in [dict(good, role='user'), dict(good, channel='commentary'),
                    dict(good, stopReason='toolUse'), dict(good, provenance={'kind':'inter_session'}),
                    dict(good, content=f'Example: {good["content"]}'),
                    dict(good, content=f'<voice-result id="{uuid.uuid4()}">Other</voice-result>')]:
            self.assertIsNone(owner_relay.final_reply({'messages':[bad]}, self.identity))
        self.assertEqual(owner_relay.final_reply({'messages':[good]}, self.identity), 'Good')

    def message(self, text, status=None):
        marker = f' status="{status}"' if status else ''
        return {'role': 'assistant', 'channel': 'final', 'timestamp': time.time()*1000,
                'content': f'<voice-result id="{self.identity}"{marker}>{text}</voice-result>'}

    def use_contract_three(self):
        self.request['resultContract'] = 3
        (self.spool/(self.identity+'.request.json')).write_text(json.dumps(self.request))

    async def test_exact_late_lights_failure_stays_pending_then_completes_after_restart(self):
        # Historical wording, but a fresh isolated request: never replay a light action.
        pending = 'The office-light request was sent to Home Agent, but I don’t yet have confirmation that the lights are on.'
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.history = {'messages': [self.message(pending)]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))
        self.assertEqual(relay.get_job_state(self.identity, self.state)['pendingReason'], 'provisional_reply')
        self.assertIn(self.identity, relay.recovery_ids(self.state))
        self.history['messages'].append(self.message('All six office lights are now on, verified.'))
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'All six office lights are now on, verified.')
        self.assertEqual(len([x for x in self.calls if x[0] == 'chat.send']), 1)
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(len([x for x in self.calls if x[0] == 'chat.send']), 1)

    async def test_interim_step_then_final_after_restart(self):
        self.request['resultContract'] = 5
        (self.spool/(self.identity+'.request.json')).write_text(json.dumps(self.request))
        worker = owner_relay.OwnerRelay(self.state, self.rpc)
        await worker.cycle()
        step = dict(self.message('Step 3 of 10', 'pending'), channel='commentary')
        for bad in (dict(step, role='user'), dict(step, provenance={'kind':'inter_session'}),
                    dict(self.message('Done', 'completed'), channel='commentary'),
                    dict(self.message('Waiting', 'pending'), channel='commentary')):
            self.assertIsNone(owner_relay.result_observation({'messages':[bad]}, self.identity, contract=5))
        self.history = {'messages': [step]}
        await worker.cycle()
        state = relay.get_job_state(self.identity, self.state)
        self.assertEqual(relay.progress_counts(state, self.identity), (3, 10))
        self.assertIsNone(relay.get_result(self.identity, self.state))
        self.history['messages'].append(self.message('Verified.', 'completed'))
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Verified.')
        self.assertEqual(sum(method == 'chat.send' for method, _ in self.calls), 1)

    async def test_structured_pending_and_wrongly_labelled_provisional_do_not_complete(self):
        self.use_contract_three()
        worker = owner_relay.OwnerRelay(self.state, self.rpc)
        await worker.cycle()
        for status, text, reason in [
            ('pending', 'Step 3 of 10', 'explicit_pending'),
            ('completed', 'Step 3/10 done, still working.', 'provisional_reply'),
            ('pending', 'Specialist is checking the bulbs.', 'explicit_pending'),
            ('completed', 'The request was sent, without confirmation.', 'provisional_reply'),
            ('failed', 'I sent the request to Home Agent; I do not yet have confirmation.', 'provisional_reply'),
            (None, 'Done.', 'missing_terminal_status'),
        ]:
            self.history = {'messages': [self.message(text, status)]}
            await worker.cycle()
            self.assertIsNone(relay.get_result(self.identity, self.state))
            self.assertEqual(relay.get_job_state(self.identity, self.state)['pendingReason'], reason)
        self.history = {'messages': [self.message('The lookup returned 56 attempts, checked today.', 'completed')]}
        await worker.cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['outcome'], 'completed')

    async def test_verified_terminal_failure_can_complete(self):
        self.use_contract_three()
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.history = {'messages': [self.message('The API rejected the command: device unavailable. No command ran.', 'failed')]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['outcome'], 'failed')

    async def test_recent_pending_does_not_seal_older_final_on_another_page(self):
        self.use_contract_three()
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        async def paged(method, params):
            self.assertNotIn('offset', params, 'A current pending observation must take precedence over older pages')
            return {'messages': [self.message('Still checking.', 'pending')], 'hasMore': True}
        await owner_relay.OwnerRelay(self.state, paged).cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))

    async def test_pending_on_older_page_fences_even_older_terminal_after_restart(self):
        self.use_contract_three()
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        old = dict(self.message('Premature old answer.', 'completed'), timestamp=1000)
        pending = dict(self.message('Still checking.', 'pending'), timestamp=2000)
        later = dict(self.message('Verified actual result.', 'completed'), timestamp=3000)
        async def first_pages(method, params):
            if params.get('offset') == 100:
                return {'messages': [pending], 'hasMore': True}
            if params.get('offset') == 200:
                return {'messages': [old]}
            return {'messages': [], 'hasMore': True}
        worker = owner_relay.OwnerRelay(self.state, first_pages)
        await worker.cycle()
        await worker.cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))
        # Reopening also retains the ordering fence, independent of page cursor.
        async def after_restart(method, params):
            return {'messages': [old]}
        await owner_relay.OwnerRelay(self.state, after_restart).cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))
        self.history = {'messages': [later]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Verified actual result.')
        self.assertEqual(len([x for x in self.calls if x[0] == 'chat.send']), 1)

    async def test_missing_timestamp_requires_same_page_order_evidence(self):
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        pending = self.message('Still checking.', 'pending'); pending.pop('timestamp')
        later = self.message('Verified.', 'completed'); later.pop('timestamp')
        self.history = {'messages': [pending]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.history = {'messages': [later]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))
        self.history = {'messages': [pending, later]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], 'Verified.')

    async def test_repeated_pending_text_advances_order_fence(self):
        self.use_contract_three()
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        for timestamp in (1000, 3000):
            self.history = {'messages': [dict(self.message('Checking.', 'pending'), timestamp=timestamp)]}
            await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_job_state(self.identity, self.state)['pendingOrder']['timestamp'], 3000)
        self.history = {'messages': [dict(self.message('Premature.', 'completed'), timestamp=2000)]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertIsNone(relay.get_result(self.identity, self.state))

    def test_malformed_or_foreign_status_cannot_complete(self):
        for content in [
            f'<voice-result id="{self.identity}" status="success">Done</voice-result>',
            f'<voice-result id="{self.identity}" status="completed" verified="yes">Done</voice-result>',
            f'<voice-result id="{self.identity}" status="completed"><voice-result>Nested</voice-result></voice-result>',
        ]:
            self.assertIsNone(owner_relay.final_reply({'messages':[{'role':'assistant','content':content}]}, self.identity, contract=3))

    def test_pending_guard_does_not_reject_completed_or_actual_failed_answers(self):
        for text in ['All six lights are on, verified.', 'There are no pending tasks.',
                     'No lighting command was sent: the API rejected authorization.',
                     "I don't yet have confirmation of TTRS; spelling 56 verified. TTRS authentication failed.",
                     "I could not access the source. The source returned unauthorized; no verified TTRS figure is available.",
                     'The report includes an unconfirmed rumour, which I excluded.']:
            self.assertFalse(owner_relay.provisional_reply(text), text)

    async def test_partial_verified_read_with_unavailable_source_is_terminal(self):
        self.use_contract_three()
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        text = "Spelling: 56 attempts verified. I don't yet have confirmation of TTRS because its API rejected authentication."
        self.history = {'messages': [self.message(text, 'completed')]}
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity, self.state)['reply'], text)


if __name__ == '__main__': unittest.main()
