"""Isolated regression for the real 16-Nov notify-only completion failure.
No Gateway, provider, microphone or HA call is made; RPC is the real relay boundary
with a fake worker. The receipt file survives process/voice waiter shutdown.
"""
import asyncio, json, tempfile, time, unittest, uuid
from pathlib import Path
import owner_relay, relay, completion_recovery
from unittest.mock import patch

class CompletionRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)
        _, self.spool = relay.prepare(self.state)
        self.identity = str(uuid.uuid4())
        self.calls = []
        self.messages = []
        self.create(self.identity)

    def tearDown(self): self.tmp.cleanup()

    def create(self, identity):
        relay.write_once(self.spool / (identity+'.request.json'), {
            'version':2, 'resultContract':3, 'id':identity, 'created':time.time()-30,
            'expires':time.time()+3600, 'sessionKey':relay.TARGET,
            'message':relay.correlated_message('SYNTHETIC ONLY: no action permitted', identity)})

    async def rpc(self, method, params):
        self.calls.append((method, params))
        if method == 'chat.send':
            # Admission is not a result. A recovery wake is distinguished from
            # the original request; no fake action code exists to be replayed.
            if '[Voice completion recovery:' in params['message']:
                identity = params['message'].split('Request ID: ',1)[1].split('\n',1)[0]
                self.messages.append({'role':'assistant', 'channel':'final',
                    'timestamp':time.time()*1000,
                    'content':f'<voice-result id="{identity}" status="completed">Synthetic verified result.</voice-result>'})
            return {'status':'started', 'runId':'safe-fake-run'}
        return {'messages':self.messages}

    def completion_receipt(self, identity=None):
        identity = identity or self.identity
        # Stable durable schema emitted by the specialist callback, not ephemeral
        # sessions_send(mode=notify) process memory. Fixture first reproduces RED
        # against the pre-fix observer, which ignores this stranded completion.
        relay.write_once(self.spool / (identity+'.completion.json'), {
            'version':1, 'id':identity, 'outcome':'completed',
            'reply':'Synthetic verified result.', 'sourceSession':'agent:home-agent:main',
            'created':time.time(), 'evidence':'synthetic proof; no household operation'})

    async def pending(self):
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.messages.append({'role':'assistant', 'channel':'final', 'timestamp':time.time()*1000,
            'content':f'<voice-result id="{self.identity}" status="pending">Awaiting specialist completion.</voice-result>'})
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertIsNone(relay.get_result(self.identity,self.state))

    async def test_notify_only_stranded_completion_wakes_original_worker_after_idle(self):
        await self.pending()
        self.completion_receipt()
        # No live voice session or waiter: the owner relay alone owns recovery.
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        wakes=[p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]
        self.assertEqual(len(wakes),1, 'durable specialist completion must wake idle original worker')
        self.assertEqual(wakes[0]['sessionKey'],relay.TARGET)
        self.assertIn('DO NOT execute or replay',wakes[0]['message'])
        self.assertIn(self.identity,wakes[0]['message'])
        await owner_relay.OwnerRelay(self.state, self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity,self.state)['outcome'],'completed')
        self.assertEqual(relay.get_result(self.identity,self.state)['id'],self.identity)
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send']),2)
        # The original request finishes; a FRESH ID can use the real handoff
        # boundary without resurrecting the old synthetic request.
        fresh=str(uuid.uuid4()); self.create(fresh)
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        self.assertEqual([p['idempotencyKey'] for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' not in p['message']],[self.identity,fresh])

    async def test_watchdog_detects_stranded_pending_and_notifies_worker_without_replay(self):
        await self.pending()
        status=relay.get_job_state(self.identity,self.state)
        status['pendingOrder']['timestamp']=(time.time()-600)*1000
        relay.save_state(self.identity,status,self.state)
        self.messages=[]
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        wakes=[p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]
        self.assertEqual(len(wakes),1, 'watchdog must wake the original worker for evidence-only recovery')
        self.assertIn('stranded_pending',wakes[0]['message'])
        self.assertIn('DO NOT execute or replay',wakes[0]['message'])
        self.assertNotIn('SYNTHETIC ONLY: no action permitted',wakes[0]['message'])


    async def test_receipt_is_immutable_idempotent_and_requires_original_claim(self):
        value={'id':self.identity,'outcome':'completed','reply':'Synthetic','evidence':'Checked fake backend','sourceSession':'agent:home-agent:main'}
        with self.assertRaises(ValueError): completion_recovery.save_receipt(self.identity,value,self.state)
        await self.pending()
        self.assertTrue(completion_recovery.save_receipt(self.identity,value,self.state)['durable'])
        completion_recovery.save_receipt(self.identity,value,self.state)
        with self.assertRaises(ValueError): completion_recovery.save_receipt(self.identity,dict(value,id=str(uuid.uuid4())),self.state)
        with self.assertRaises(ValueError): completion_recovery.save_receipt(self.identity,dict(value,reply='Different'),self.state)
        path=completion_recovery.receipt_path(self.identity,self.state)
        self.assertEqual(path.stat().st_mode & 0o777,0o600)

    async def test_receipt_before_pending_wakes_and_terminal_failure_remains_failed(self):
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        completion_recovery.save_receipt(self.identity,{'outcome':'failed','reply':'Synthetic verified API failure; no action ran.','evidence':'Fake API returned unavailable','sourceSession':'agent:home-agent:main'},self.state)
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]),1)
        self.messages=[{'role':'assistant','channel':'final','timestamp':time.time()*1000,
            'content':f'<voice-result id="{self.identity}" status="failed">Synthetic verified failure; no action ran.</voice-result>'}]
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        self.assertEqual(relay.get_result(self.identity,self.state)['status'],'failed')

    async def test_lost_wake_ack_retries_same_key_bounded_and_alerts_henry(self):
        await self.pending(); self.completion_receipt()
        sends=[]
        async def lost(method,params):
            if method=='chat.history':return {'messages':self.messages}
            sends.append(params)
            if params['sessionKey']==relay.TARGET:raise TimeoutError()
            return {'status':'accepted','runId':'owner-alert'}
        clock=time.time()
        with patch('completion_recovery.time.time',return_value=clock):
            await owner_relay.OwnerRelay(self.state,lost).cycle()
        for delta in [61,122,183,244]:
            with patch('completion_recovery.time.time',return_value=clock+delta):
                await owner_relay.OwnerRelay(self.state,lost).cycle()
        wakes=[p for p in sends if p['sessionKey']==relay.TARGET]
        self.assertEqual(len(wakes),3)
        self.assertEqual(len({p['idempotencyKey'] for p in wakes}),1)
        alerts=[p for p in sends if p['sessionKey']==completion_recovery.ALERT_TARGET]
        self.assertEqual(len(alerts),1)
        self.assertIn('no action authority',alerts[0]['message'])
        self.assertIsNone(relay.get_result(self.identity,self.state))

    async def test_quarantined_request_cannot_be_woken_by_retained_receipt(self):
        await self.pending(); self.completion_receipt()
        status=relay.get_job_state(self.identity,self.state)
        (self.spool/(self.identity+'.request.json')).rename(self.state/'quarantined.request.json')
        await completion_recovery.Recovery(self.state,self.rpc,lambda *a,**k:None).inspect(self.identity,status)
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send']),1)


    async def test_crash_after_durable_claim_reuses_same_wake_key(self):
        await self.pending();self.completion_receipt()
        receipt=completion_recovery.read_receipt(self.identity,self.state)
        fingerprint=completion_recovery.hashlib.sha256(json.dumps(receipt,sort_keys=True).encode()).hexdigest()
        key=str(uuid.uuid5(uuid.UUID(self.identity),f'completion:{fingerprint}:1'))
        completion_recovery.save_outbox(self.spool/(self.identity+'.continuation.json'),{
            'fingerprint':fingerprint,'attempts':1,'rpcAttempts':1,
            'lastAttempt':time.time()-61,'status':'claiming','idempotencyKey':key})
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        wakes=[p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]
        self.assertEqual(len(wakes),1)
        self.assertEqual(wakes[0]['idempotencyKey'],key)
        state=json.loads((self.spool/(self.identity+'.continuation.json')).read_text())
        self.assertEqual(state['attempts'],1)
        self.assertEqual(state['rpcAttempts'],2)

    async def test_callback_cli_writes_original_id_receipt(self):
        import base64, subprocess, sys
        await self.pending()
        value={'id':self.identity,'outcome':'completed','reply':'CLI fake result',
            'evidence':'Fake backend only','sourceSession':'agent:home-agent:main'}
        encoded=base64.b64encode(json.dumps(value).encode()).decode()
        result=subprocess.run([sys.executable,str(Path(relay.__file__)),'--state',str(self.state),
            'completion',self.identity,encoded],capture_output=True,text=True,check=True)
        self.assertTrue(json.loads(result.stdout)['durable'])
        self.assertEqual(completion_recovery.read_receipt(self.identity,self.state)['id'],self.identity)


    async def test_invalid_receipt_is_preserved_recovers_without_success_and_alerts(self):
        await self.pending()
        path=completion_recovery.receipt_path(self.identity,self.state)
        corrupt='{truncated invalid private report'
        path.write_text(corrupt)
        # A fake safe worker returns no result: corrupt metadata cannot invent
        # completion or release the action lane.
        async def no_result(method,params):
            self.calls.append((method,params))
            return {'messages':self.messages} if method=='chat.history' else {'status':'accepted','runId':'recovery-only'}
        await owner_relay.OwnerRelay(self.state,no_result).cycle()
        wakes=[p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]
        alerts=[p for m,p in self.calls if m=='chat.send' and p['sessionKey']==completion_recovery.ALERT_TARGET]
        self.assertEqual(len(wakes),1,'invalid receipt must not disappear into logs-only limbo')
        self.assertIn('invalid_completion_receipt',wakes[0]['message'])
        self.assertEqual(len(alerts),1)
        self.assertIn('invalid_completion_receipt',alerts[0]['message'])
        self.assertEqual(path.read_text(),corrupt)
        self.assertIsNone(relay.get_result(self.identity,self.state))
        await owner_relay.OwnerRelay(self.state,no_result).cycle()
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send' and p['sessionKey']==completion_recovery.ALERT_TARGET]),1)

    async def test_corrupt_outbox_preserves_unknown_budget_and_sends_durable_owner_alert(self):
        await self.pending();self.completion_receipt()
        path=self.spool/(self.identity+'.continuation.json')
        corrupt='{truncated unknown previous attempt'
        path.write_text(corrupt)
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        alerts=[p for m,p in self.calls if m=='chat.send' and p['sessionKey']==completion_recovery.ALERT_TARGET]
        self.assertEqual(len(alerts),1,'corrupt outbox needs explicit waking ownership alert')
        self.assertIn('invalid_continuation_outbox',alerts[0]['message'])
        self.assertEqual(path.read_text(),corrupt)
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send' and '[Voice completion recovery:' in p['message']]),0,'unknown retry budget must fail closed, not reset')
        await owner_relay.OwnerRelay(self.state,self.rpc).cycle()
        self.assertEqual(len([p for m,p in self.calls if m=='chat.send' and p['sessionKey']==completion_recovery.ALERT_TARGET]),1)

if __name__=='__main__': unittest.main()
