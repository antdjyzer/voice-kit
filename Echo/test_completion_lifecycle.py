"""Non-actuating integration across specialist receipt -> owner worker -> spool -> job lane.
Only Gateway RPC and IPC transport are fakes. OwnerRelay, DurableJobs, Ledger and
result publication/harvesting are the production implementations. No HA, provider,
network, microphone, shell actuator or user channel is available to this fixture.
"""
import asyncio, json, os, tempfile, time, unittest, uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import owner_relay, relay
from durable_jobs import DurableJobs, Ledger

class JobHarness(DurableJobs):
    def __init__(self, state):
        self.args=SimpleNamespace(state=state)
        self.ledger=Ledger(state/'delegations.sqlite3')
        self.active=SimpleNamespace(ready=False,who=SimpleNamespace(owner=True))
        self.audit=SimpleNamespace(write=lambda *a, **k: None)
        self.init_jobs()

class CompletionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.state=Path(self.tmp.name)/'state'; self.state.mkdir()
        self.app=JobHarness(self.state)
        _,self.spool=relay.prepare(self.state)
        self.rpc_calls=[]; self.history=[]; self.submitted=[]
        self.sequence=0
        self.owner=owner_relay.OwnerRelay(self.state,self.rpc)
        self.transport=patch('durable_jobs.relay.submit_delegate',side_effect=self.persist_ipc)
        self.transport.start()
    async def asyncTearDown(self):
        await self.app.finish_submissions()
        self.app.ledger.db.close();self.transport.stop();self.tmp.cleanup()
    def persist_ipc(self,latest,transcript,context,worker,*,state,identity,**kwargs):
        # Fake only the Unix socket. Persist exactly the real request contract so
        # the real owner relay claim/admit/observer sees it across restarts.
        self.submitted.append((identity,latest))
        relay.write_once(self.spool/(identity+'.request.json'), {
            'version':2,'resultContract':3,'id':identity,'created':time.time(),
            'expires':time.time()+3600,'sessionKey':worker,
            'message':relay.correlated_message(latest,identity,contract=3)})
        return identity
    def assistant(self,identity,status,reply):
        self.sequence+=1
        self.history.append({'role':'assistant','channel':'final',
            'timestamp':time.time()*1000+self.sequence,
            'content':f'<voice-result id="{identity}" status="{status}">{reply}</voice-result>'})
    async def rpc(self,method,params):
        self.rpc_calls.append((method,params))
        if method=='chat.history':return {'messages':list(self.history)}
        self.assertEqual(method,'chat.send')
        if params['message'].startswith('[Voice completion recovery alert;'):
            return {'status':'started','runId':params['idempotencyKey']}
        if '[Voice completion recovery:' in params['message']:
            identity=params['message'].split('Request ID: ',1)[1].split('\n',1)[0]
            self.assertEqual(params['sessionKey'],relay.TARGET)
            self.assertIn('DO NOT execute or replay',params['message'])
            receipt=self.spool/(identity+'.completion.json')
            if receipt.exists():
                self.assistant(identity,'completed',json.loads(receipt.read_text())['reply'])
            else:
                self.assistant(identity,'pending','Original specialist evidence still unavailable; no replay.')
        else:
            identity=params['idempotencyKey']
            self.assistant(identity,'pending','Awaiting specialist confirmation.')
        return {'status':'started','runId':params['idempotencyKey']}
    async def jobs_tick(self):
        await self.app.process_jobs()
        if self.app.submissions:await asyncio.gather(*self.app.submissions)
    async def begin(self,job):
        self.app.ledger.begin(job,'SYNTHETIC ACTION FIXTURE '+job,
            session_id='cancelled-voice-session',delegation_id=job,read_only=False)
        await self.jobs_tick()
        return self.app.ledger.get(job)['relay_id']
    def receipt(self,identity):
        # Matches specialist's durable completion schema. Baseline code ignores
        # it, yielding assertion RED rather than an absent-API/import failure.
        value={'version':1,'id':identity,'outcome':'completed',
            'reply':'Synthetic result verified; no household actuation.',
            'sourceSession':'agent:home-agent:main','created':time.time(),
            'evidence':'isolated fake specialist proof'}
        if os.environ.get('JARVIS_COMPLETION_BASELINE')=='1':
            relay.write_once(self.spool/(identity+'.completion.json'),value)
        else:
            from completion_recovery import save_receipt
            save_receipt(identity,value,self.state)
    def sends(self,recovery):
        return [p for m,p in self.rpc_calls if m=='chat.send' and
                not p['message'].startswith('[Voice completion recovery alert;') and
                ('[Voice completion recovery:' in p['message'])==recovery]
    async def start_clarification_fixture(self, identity):
        path=self.spool/(identity+'.request.json')
        request=json.loads(path.read_text())
        request['resultContract']=4
        request['message']=relay.correlated_message('Ambiguous loft',identity,contract=4)
        path.write_text(json.dumps(request))
        self.assertTrue(relay.read_request(identity,self.state)['claimed'])
        return request

    async def test_pre_execution_clarification_releases_lane_across_restart(self):
        identity=await self.begin('ambiguous-loft')
        request=await self.start_clarification_fixture(identity)
        self.history.append({'role':'user','content':request['message']})
        self.assistant(identity,'needs_clarification','Which loft device did you mean?')
        await self.owner.cycle()
        await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('ambiguous-loft')['status'],'needs_clarification')
        self.app.ledger.db.close()
        self.app=JobHarness(self.state)
        self.owner=owner_relay.OwnerRelay(self.state,self.rpc)
        fresh=await self.begin('unrelated-forecast')
        await self.owner.cycle()
        self.assertEqual([p['idempotencyKey'] for m,p in self.rpc_calls if m=='chat.send'],[fresh])
        self.assertEqual(len(self.submitted),2)

    async def test_observe_only_contract_never_wakes_a_worker_to_recover(self):
        identity = await self.begin('general-specialist-action')
        path = self.spool / (identity + '.request.json')
        request = json.loads(path.read_text())
        request['resultContract'] = 5
        path.write_text(json.dumps(request))
        await self.owner.cycle()
        self.history[-1]['timestamp'] -= 600_000
        for _ in range(3):
            await self.owner.cycle()
        self.assertEqual(len(self.sends(False)), 1)
        self.assertEqual(len(self.sends(True)), 0)
        self.assertFalse(any(p['sessionKey'].endswith(':main') for m,p in self.rpc_calls if m=='chat.send'))
        self.assistant(identity, 'completed', 'Original worker verified the result.')
        await self.owner.cycle()
        await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('general-specialist-action')['status'], 'completed')

    async def test_display_capped_request_releases_only_its_own_tool_free_turn(self):
        identity = await self.begin('long-request')
        request = await self.start_clarification_fixture(identity)
        request['message'] += 'x' * 7300
        (self.spool / (identity + '.request.json')).write_text(json.dumps(request))
        self.history.append({'role': 'user', 'content': request['message'][:4096] + '…(truncated)…',
                             '__openclaw': {'senderIsOwner': True, 'runId': identity,
                                            'idempotencyKey': identity + ':user', 'truncated': True,
                                            'transcriptPosition': {'source': 'test', 'rawSeq': 404}}})
        self.assistant(identity, 'needs_clarification', 'Which brightness scale?')
        final = self.history[-1]
        final['__openclaw'] = {'runId': identity, 'runTerminal': True,
                               'transcriptPosition': {'source': 'test', 'rawSeq': 405}}
        for field, invalid in [('runId', str(uuid.uuid4())), ('runTerminal', False),
                               ('transcriptPosition', {'source': 'test', 'rawSeq': 406}),
                               ('transcriptPosition', {'source': 'other', 'rawSeq': 405})]:
            with self.subTest(field=field), patch.dict(final['__openclaw'], {field: invalid}):
                await self.owner.cycle()
                self.assertIsNone(relay.get_result(identity, self.state))
        await self.owner.cycle()
        await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('long-request')['status'], 'needs_clarification')
        fresh = await self.begin('fresh-action')
        self.assertEqual([key for key, _ in self.submitted], [identity, fresh])

    async def test_clarification_after_tool_activity_keeps_the_write_guard(self):
        identity=await self.begin('possibly-executed')
        request=await self.start_clarification_fixture(identity)
        self.history.extend([
            {'role':'user','content':request['message']},
            {'role':'tool','content':'Mutation accepted; outcome unknown'},
        ])
        self.assistant(identity,'needs_clarification','Which loft device did you mean?')
        await self.owner.cycle()
        await self.begin('subsequent-action')
        self.assertIsNone(relay.get_result(identity,self.state))
        self.assertEqual(self.app.ledger.get('subsequent-action')['status'],'queued')
        self.assertEqual(len(self.submitted),1)

    async def test_delayed_specialist_completion_after_voice_cancel_releases_original_id_then_fresh_job(self):
        original=await self.begin('original')
        await self.owner.cycle();await self.jobs_tick()
        self.assertNotEqual(self.app.ledger.get('original')['status'],'completed')
        self.app.active=None # Voice cancelled/idle: no voice waiter can wake worker.
        self.receipt(original)
        self.owner=owner_relay.OwnerRelay(self.state,self.rpc) # Supervisor restarted after idle.
        await self.owner.cycle();await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(len(self.sends(True)),1,'durable completion must wake original worker after voice cancellation')
        result=relay.get_result(original,self.state)
        self.assertIsNotNone(result)
        self.assertEqual(result['id'],original)
        self.assertEqual(self.app.ledger.get('original')['status'],'completed')
        self.assertEqual(self.app.ledger.get('original')['reply'],'Synthetic result verified; no household actuation.')
        self.assertEqual(self.app.ledger.get('original')['delivery'],'pending')
        fresh=await self.begin('fresh-authorised-mock')
        await self.owner.cycle();await self.jobs_tick()
        self.receipt(fresh)
        await self.owner.cycle();await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('fresh-authorised-mock')['status'],'completed')
        self.assertEqual([p['idempotencyKey'] for p in self.sends(False)],[original,fresh])
        self.assertEqual(self.submitted,[(original,'SYNTHETIC ACTION FIXTURE original'),(fresh,'SYNTHETIC ACTION FIXTURE fresh-authorised-mock')])
    async def test_receipt_duplicate_and_relay_restart_never_redispatch_original_action(self):
        identity=await self.begin('duplicate-proof')
        await self.owner.cycle();await self.jobs_tick();self.app.active=None
        self.receipt(identity)
        await self.owner.cycle()
        self.owner=owner_relay.OwnerRelay(self.state,self.rpc)
        for _ in range(4):await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(len(self.sends(True)),1,'restart must not duplicate completion wake')
        self.assertEqual(len(self.sends(False)),1,'restart must not resend original action')
        self.assertEqual(len(self.submitted),1)
        self.assertEqual(self.app.ledger.get('duplicate-proof')['status'],'completed')
    async def test_watchdog_without_receipt_uses_evidence_only_wake_and_keeps_action_lane_reserved(self):
        identity=await self.begin('stranded')
        await self.owner.cycle();await self.jobs_tick();self.app.active=None
        status=relay.get_job_state(identity,self.state)
        status['pendingOrder']['timestamp']=(time.time()-600)*1000
        relay.save_state(identity,status,self.state)
        self.history=[]
        await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(len(self.sends(True)),1,'watchdog must notify original worker of stranded completion')
        self.assertIn('stranded_pending',self.sends(True)[0]['message'])
        alerts=[p for m,p in self.rpc_calls if m=='chat.send' and p['message'].startswith('[Voice completion recovery alert;')]
        self.assertEqual(len(alerts),1)
        self.assertEqual(alerts[0]['sessionKey'],'agent:codex:main')
        self.assertNotIn('SYNTHETIC ACTION FIXTURE',self.sends(True)[0]['message'])
        await self.begin('fresh-awaiting-safe-resolution')
        await self.jobs_tick()
        self.assertEqual(len(self.submitted),1,'unconfirmed original outcome must not release action lane')
        self.assertEqual(self.app.ledger.get('fresh-awaiting-safe-resolution')['status'],'queued')
        self.assertIsNone(relay.get_result(identity,self.state))

    async def test_recovery_quarantine_survives_restart_without_stale_dispatch_or_callback_wake(self):
        from recovery import quarantine_stale
        original=await self.begin('historically-executed')
        await self.owner.cycle();await self.jobs_tick();self.app.active=None
        self.app.ledger.begin('stale-loft','SYNTHETIC STALE LOFT',read_only=False)
        await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('stale-loft')['status'],'queued')
        self.receipt(original)
        before=len(self.rpc_calls)
        quarantine_stale(self.state,self.state.parent/'archive',reason='isolated repair fixture',
            executed={'historically-executed':{'relay_id':original,
                'reply':'Historical synthetic completion; no replay.',
                'evidence':['isolated fake specialist proof']}},service_probe=lambda:[])
        self.owner=owner_relay.OwnerRelay(self.state,self.rpc)
        for _ in range(3):await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(self.rpc_calls[before:],[],'quarantined request or receipt must not wake or dispatch on restart')
        self.assertEqual(relay.recovery_ids(self.state),[])
        self.assertEqual(self.app.ledger.get('stale-loft')['status'],'failed')
        self.assertEqual(self.app.ledger.get('stale-loft')['delivery'],'quarantined')
        self.assertEqual(self.app.ledger.get('historically-executed')['status'],'completed')
        self.assertEqual(self.submitted,[(original,'SYNTHETIC ACTION FIXTURE historically-executed')])
        fresh=await self.begin('fresh-after-quarantine')
        await self.owner.cycle();self.receipt(fresh)
        await self.owner.cycle();await self.owner.cycle();await self.jobs_tick()
        self.assertEqual(self.app.ledger.get('fresh-after-quarantine')['status'],'completed')
        self.assertEqual([p['idempotencyKey'] for p in self.sends(False)],[original,fresh])

if __name__=='__main__':unittest.main()
