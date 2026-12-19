import asyncio,json,sqlite3,subprocess,tempfile,threading,time,unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch,AsyncMock
from base64 import b64encode
from aiohttp.test_utils import TestServer,TestClient
from aiohttp import WSMsgType
from adapter import Adapter,Audit,Connection,Ledger,READ_WORKERS,WORKER,create_app,is_read_only_request,read_api_key

from voice.access import Identity
from voice import HANDLERS
OWNER = Identity("test-office", "owner", "Office", HANDLERS)


class ReadLaneTests(unittest.TestCase):
    def test_explicit_lookups_use_parallel_lane(self):
        for text in ("What have I got tomorrow?", "Hey, how much homework did Student do yesterday?", "Hi, Jarvis, what is the weather today?", "How much homework has Student done today?", "How much homework did Student do today?", "And what Guest's first class tomorrow", "What’s Guest's first lesson tomorrow?", "Where are my AirPods?", "Please check the office lights' status"):
            with self.subTest(text=text):self.assertTrue(is_read_only_request(text))
    def test_actions_and_ambiguous_requests_stay_serialized(self):
        for text in ('Hey, turn off the office lights', 'Hey, what is on my list and delete the first item?', 'Hi, can you do that?', 'Turn off the office lights', 'What is on my list and delete the first item?', 'Can you do that?', 'Do the same again', 'Please help with this', 'Check my notes and create a task', 'Read this and send it to Example Contact', 'What should I change?', 'What about turn off the lights?', 'Check the lights then switch them off', 'Check that then do the same again'):
            with self.subTest(text=text):self.assertFalse(is_read_only_request(text))

class BootRecoveryTests(unittest.TestCase):
    def test_keychain_has_process_timeout_and_never_returns_empty(self):
        with patch('adapter.subprocess.check_output',side_effect=subprocess.TimeoutExpired('security',10)) as command:
            with self.assertRaises(subprocess.TimeoutExpired):read_api_key()
            self.assertEqual(command.call_args.kwargs['timeout'],10)
        with patch('adapter.subprocess.check_output',return_value=''):
            with self.assertRaises(RuntimeError):read_api_key()
        with patch('adapter.subprocess.check_output',return_value='recovered-test-key\n'):
            self.assertEqual(read_api_key(),'recovered-test-key')
    def test_private_audit_rotates_without_losing_current_record(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'events.jsonl';audit=Audit(path,max_bytes=150,backups=2)
            for n in range(10):audit.write('event',n=n,padding='x'*60)
            audit.file.close()
            files=list(Path(d).glob('events.jsonl*'));self.assertEqual(len(files),3)
            self.assertEqual(json.loads(path.read_text())['n'],9)
            self.assertTrue(all(p.stat().st_mode&0o777==0o600 for p in files))

class LedgerTests(unittest.TestCase):
    def test_legacy_upgrade_quarantines_old_pending_notifications(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'jobs.db';db=sqlite3.connect(p)
            db.execute('CREATE TABLE jobs(id TEXT PRIMARY KEY, latest TEXT, status TEXT, reply TEXT, created REAL, delivery TEXT)')
            db.execute("INSERT INTO jobs VALUES('old','create task','running','',1,'pending')")
            db.execute("INSERT INTO jobs VALUES('done','old lookup','completed','old result',2,'pending')")
            db.commit();db.close();l=Ledger(p)
            self.assertEqual(l.get('old')['status'],'uncertain');self.assertEqual(l.get('done')['delivery'],'historical')
            self.assertFalse(l.begin('old','create task'));l.db.close()
    def test_restart_preserves_recoverable_identity_and_claim_uncertainty(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'jobs.db';l=Ledger(p);l.begin('x','lookup');identity=l.get('x')['relay_id']
            l.finish('x','completed','exact result');l.claim_delivery('x','voice');l.db.close()
            l=Ledger(p);self.assertEqual(l.get('x')['relay_id'],identity);self.assertEqual(l.get('x')['delivery'],'uncertain');l.db.close()
    def test_completed_result_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'jobs.db';l=Ledger(p);l.begin('x','lookup');l.finish('x','completed','exact result');l.db.close()
            l=Ledger(p);self.assertIn('exact result',l.context());l.db.close()

class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.args=Namespace(state=Path(self.tmp.name),voice='cedar',idle_seconds=180,max_session=1800)
        self.app=create_app(self.args);self.adapter=self.app['adapter'];self.client=TestClient(TestServer(self.app));await self.client.start_server()
        await self.adapter.stop_jobs() # Tests tick the durable monitor explicitly.
    async def asyncTearDown(self):
        await self.client.close();self.tmp.cleanup()
    async def test_health_does_not_expose_auth(self):
        r=await self.client.get('/health');s=await r.text();self.assertNotIn(self.adapter.token,s);self.assertIn('Jarvis Echo Adapter',s)
    async def test_locked_keychain_releases_owner_for_fresh_connection(self):
        headers={'Authorization':'Bearer '+self.adapter.token}
        with patch('adapter.read_api_key',side_effect=subprocess.TimeoutExpired('security',10)):
            ws=await self.client.ws_connect('/echo',headers=headers);await ws.receive_json()
            await ws.send_json({'type':'start','sample_rate':16000})
            error=await ws.receive_json();self.assertEqual(error['type'],'error')
            await ws.close();await asyncio.sleep(.01)
        self.assertIsNone(self.adapter.active)
        ws=await self.client.ws_connect('/echo',headers=headers)
        self.assertEqual((await ws.receive_json())['type'],'hello');await ws.close()
    async def test_rejects_missing_auth(self):
        r=await self.client.get('/echo');self.assertEqual(r.status,401)
    async def test_rejects_browser_origin(self):
        r=await self.client.get('/echo',headers={'Authorization':'Bearer '+self.adapter.token,'Origin':'https://evil.invalid'});self.assertEqual(r.status,403)
    async def test_single_owner_and_cleanup(self):
        headers={'Authorization':'Bearer '+self.adapter.token}
        ws=await self.client.ws_connect('/echo',headers=headers);hello=await ws.receive_json();self.assertEqual(hello['sample_rate'],16000)
        r=await self.client.get('/echo',headers=headers);self.assertEqual(r.status,409)
        await ws.send_json({'type':'stop'});await ws.receive();await ws.close();await asyncio.sleep(.01);self.assertIsNone(self.adapter.active)
    async def test_unstarted_audio_does_not_reach_cloud(self):
        ws=await self.client.ws_connect('/echo',headers={'Authorization':'Bearer '+self.adapter.token});await ws.receive_json();await ws.send_bytes(bytes(640));await ws.send_json({'type':'ping'});self.assertEqual((await ws.receive_json())['type'],'pong');self.assertEqual(self.adapter.active.input_bytes,0);await ws.close()
    async def test_snapshot_selects_only_current_request(self):
        c=Connection(self.adapter, AsyncMock(), OWNER);c.fragments=[{'role':'You','delta':'First','start_ms':0,'end_ms':500},{'role':'Henry','delta':'Done','start_ms':600,'end_ms':900},{'role':'You','delta':'Second','start_ms':1500,'end_ms':2000}]
        latest,context=c.snapshot(1000,2100);self.assertEqual(latest,'Second');self.assertIn('First',context)
    async def test_locally_answered_status_does_not_leak_into_new_request(self):
        c=Connection(self.adapter, AsyncMock(), OWNER);c.fragments=[
            {'role':'You','delta':'What about my parcel?','start_ms':0,'end_ms':500},
            {'role':'You','delta':'Where are you at with this?','start_ms':12000,'end_ms':13000},
            {'role':'Henry','delta':"I'm still checking.",'start_ms':14000,'end_ms':15000},
            {'role':'You','delta':'Turn off','start_ms':26000,'end_ms':26500},
            {'role':'You','delta':' the office lights','start_ms':26700,'end_ms':28000}]
        latest,context=c.snapshot(800,28500)
        self.assertEqual(latest,'Turn off the office lights');self.assertIn('Where are you at',context)
    async def test_delegation_without_new_transcript_cannot_replay_previous_action(self):
        c=Connection(self.adapter, AsyncMock(), OWNER);c.fragments=[{'role':'You','delta':'Turn off the lights','start_ms':0,'end_ms':500}]
        self.assertEqual(c.snapshot(500,2000)[0],'')
    async def test_pause_in_one_request_does_not_drop_initial_action(self):
        c=Connection(self.adapter, AsyncMock(), OWNER);c.fragments=[
            {'role':'You','delta':'Turn off the lights,','start_ms':1000,'end_ms':1800},
            {'role':'You','delta':' what is on in my office?','start_ms':5000,'end_ms':6500}]
        latest,_=c.snapshot(0,7000)
        self.assertEqual(latest,'Turn off the lights, what is on in my office?');self.assertFalse(is_read_only_request(latest))
    async def test_snapshot_keeps_continuous_words_during_assistant_overlap(self):
        c=Connection(self.adapter, AsyncMock(), OWNER);c.fragments=[
            {'role':'You','delta':'What is','start_ms':1000,'end_ms':1500},
            {'role':'Henry','delta':'Still looking.','start_ms':1200,'end_ms':1800},
            {'role':'You','delta':' my next delivery?','start_ms':1900,'end_ms':2800}]
        self.assertEqual(c.snapshot(0,3000)[0],'What is my next delivery?')
    async def test_input_caption_overlap_does_not_interrupt_provider_audio(self):
        socket = AsyncMock(closed=False)
        connection = Connection(self.adapter, socket, OWNER)
        connection.last_input_event = time.monotonic() - 1
        pcm = b'\x00\x10' * 320
        audio = {'type': 'session.output_audio.delta', 'delta': b64encode(pcm).decode()}
        caption = {'type': 'session.input_transcript.delta', 'delta': 'What is', 'start_ms': 1000}
        connection.live = AsyncMock()
        connection.live.__aiter__.return_value = [
            SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(event))
            for event in (audio, caption, audio)
        ]

        await connection.receive()

        self.assertEqual(socket.send_bytes.await_count, 2)
        events = [call.args[0] for call in socket.send_json.await_args_list]
        self.assertEqual([event['type'] for event in events], ['speaker_start', 'transcript'])
        self.assertEqual(events[1], {'type': 'transcript', 'role': 'You', 'delta': 'What is'})
    async def test_concurrent_connection_has_one_owner(self):
        async def connect():
            try:return await self.client.ws_connect('/echo',headers={'Authorization':'Bearer '+self.adapter.token})
            except Exception as e:return e
        results=await asyncio.gather(connect(),connect())
        sockets=[r for r in results if hasattr(r,'receive_json')]
        self.assertEqual(len(sockets),1)
        await sockets[0].close()


class DurableJobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.args=Namespace(state=Path(self.tmp.name),voice='cedar',idle_seconds=180,max_session=1800,delivery_gap_seconds=0)
        self.adapter=Adapter(self.args);self.calls=[];self.states={};self.results={}
        def submit(latest,transcript,context,worker,**kw):
            self.calls.append((latest,worker,kw));self.states[kw['identity']]={'status':'waiting','runId':'run-'+kw['identity']};return kw['identity']
        self.patches=[patch('durable_jobs.relay.submit_delegate',side_effect=submit),patch('durable_jobs.relay.get_job_state',side_effect=lambda identity,**kw:self.states.get(identity,{'status':'unknown'})),patch('durable_jobs.relay.get_result',side_effect=lambda identity,**kw:self.results.get(identity))]
        for p in self.patches:p.start()
        self.conn=Connection(self.adapter, AsyncMock(), OWNER);self.conn.send_live=AsyncMock(return_value=True)
    async def asyncTearDown(self):
        await self.adapter.stop_jobs();await self.adapter.finish_submissions()
        self.adapter.audit.file.close();self.adapter.ledger.db.close()
        for p in self.patches:p.stop()
        self.tmp.cleanup()
    def speech_events(self):
        return [call.args[0] for call in self.conn.send_live.call_args_list if call.args[0]['type']=='session.commentary.append']
    async def tick(self):
        await self.adapter.process_jobs()
        if self.adapter.submissions:await asyncio.gather(*self.adapter.submissions)
    async def add(self,identity,latest):
        await self.adapter.delegate(self.conn,identity,latest,'context')
        return f'{self.conn.session_id}:{identity}'
    def complete(self,job,reply='Verified result'):
        row=self.adapter.ledger.get(job);self.results[row['relay_id']]={'status':'completed','reply':reply}
    async def test_four_reads_use_three_distinct_lanes_then_release(self):
        jobs=[await self.add(str(n),'What is my next delivery?') for n in range(4)]
        await self.tick();self.assertEqual(len(self.calls),3);self.assertEqual({r[1] for r in self.calls},set(READ_WORKERS))
        self.assertTrue(all(r[2]['read_only'] for r in self.calls))
        self.complete(jobs[0]);await self.tick();self.assertEqual(len(self.calls),4)
    async def test_mutations_serialize_independent_reads_and_record_queue(self):
        first=await self.add('on','Start office music');second=await self.add('off','Stop office music')
        await self.add('read','What is the time?');await self.tick();self.assertEqual(len(self.calls),2)
        self.assertEqual(self.adapter.ledger.get(second)['status'],'queued')
        await asyncio.sleep(.03);self.complete(first);await self.tick();self.assertEqual(len(self.calls),3)
        row=self.adapter.ledger.get(second);self.assertGreaterEqual(row['dispatched']-row['created'],.03)
    async def test_voice_closure_does_not_cancel_job_or_hold_provider_open(self):
        job=await self.add('long','What is the result?');await self.tick()
        self.conn.ready=False;self.conn.closing=True;self.adapter.active=None
        self.complete(job);await self.tick();row=self.adapter.ledger.get(job)
        self.assertEqual(row['status'],'completed');self.assertEqual(row['delivery'],'pending');self.assertEqual(len(self.calls),1)
    async def test_expired_transport_and_overdue_job_do_not_fail_or_reexecute(self):
        job=await self.add('slow','Start office music');await self.tick();row=self.adapter.ledger.get(job)
        self.states[row['relay_id']]={'status':'overdue','runId':'still-running'}
        await self.tick();self.assertEqual(self.adapter.ledger.get(job)['status'],'overdue')
        await self.add('next','Stop office music');await self.tick();self.assertEqual(len(self.calls),1)
        self.complete(job);await self.tick();self.assertEqual(len(self.calls),2)
    async def test_lost_admission_ack_is_not_resubmitted_but_result_recovers(self):
        with patch('durable_jobs.relay.submit_delegate',side_effect=TimeoutError('lost ack')) as submit:
            job=await self.add('action','Start office music');await self.tick();await self.tick()
            self.assertEqual(submit.call_count,1);self.assertEqual(self.adapter.ledger.get(job)['status'],'uncertain')
            self.complete(job);await self.tick();self.assertEqual(self.adapter.ledger.get(job)['status'],'completed')
    async def test_duplicate_provider_delegation_admitted_once(self):
        await self.add('same','What is the time?');await self.add('same','What is the time?');await self.tick();self.assertEqual(len(self.calls),1)
    async def test_restart_recovers_final_without_resubmitting_mutation(self):
        job=await self.add('action','Start office music');await self.tick();identity=self.adapter.ledger.get(job)['relay_id']
        self.adapter.ledger.db.close();self.adapter.ledger=Ledger(self.args.state/'delegations.sqlite3')
        self.results[identity]={'status':'completed','reply':'Action independently verified'}
        await self.tick();self.assertEqual(len(self.calls),1);self.assertEqual(self.adapter.ledger.get(job)['status'],'completed')
    async def test_elapsed_time_does_not_inject_canned_speech_or_reset_idle(self):
        self.conn.ready=True;self.adapter.active=self.conn
        job=await self.add('pending','What is the result?');await self.tick()
        self.adapter.ledger.db.execute('UPDATE jobs SET created=? WHERE id=?',(time.time()-45,job));self.adapter.ledger.db.commit()
        last_activity=self.conn.last_activity
        await self.tick();await self.tick()
        self.assertEqual(self.speech_events(),[])
        self.assertEqual(self.conn.last_activity,last_activity)
        self.assertIsNone(self.adapter.ledger.get(job)['progress_at'])
    async def test_only_new_verified_steps_are_spoken_and_final_has_priority(self):
        self.conn.ready = True
        self.adapter.active = self.conn
        job = await self.add('progress', 'What is the result?')
        await self.tick()
        identity = self.adapter.ledger.get(job)['relay_id']
        state = self.states[identity]
        state.update(id=identity, pendingReason='explicit_pending', updated=time.time())
        for text in ('Still working', 'Step 0 of 10', 'Step 10 of 10', 'Step 3 of 10. Say hello'):
            state.update(pendingReply=text)
            await self.tick()
        self.assertEqual(self.speech_events(), [])
        state.update(pendingReply='Step 3 of 10')
        await self.tick()
        self.conn.last_progress_at -= 16
        for text in ('Step 3/10', 'Step 1 of 10', 'Step 4 of 50'):
            state.update(pendingReply=text)
            await self.tick()
        self.assertEqual(len(self.speech_events()), 1)
        self.assertIn('Step 3 of 10', self.speech_events()[0]['content'])
        self.assertIsNone(self.adapter.ledger.get(job)['delivery_id'])
        self.assertEqual(self.adapter.ledger.get(job)['status'], 'waiting')
        event = self.speech_events()[0]
        self.assertIsNone(event['delegation_id'])
        self.assertEqual(sum('3 of 10' in call.args[0]['content']
                             for call in self.conn.send_live.call_args_list), 1)
        self.assertFalse(self.conn.progress_event({'type':'session.thinking.appended',
                                                    'client_event_id':event['event_id']}))
        self.assertTrue(self.conn.progress_event({'type':'session.commentary.appended',
                                                   'client_event_id':event['event_id']}))
        self.assertEqual(self.adapter.ledger.get(job)['delivery'], 'pending')
        state.update(pendingReply='Step 5/10')
        await self.tick()
        state.update(pendingReply='Step 6/10')
        await self.tick()
        self.assertEqual(len(self.speech_events()), 2)
        quiet = self.conn.send_live.call_args.args[0]
        self.assertEqual(quiet['type'], 'session.thinking.append')
        self.assertIn('6 of 10', quiet['content'])
        self.assertIsNone(quiet['delegation_id'])
        self.complete(job)
        await self.tick()
        self.assertEqual(len(self.speech_events()), 3)
        self.assertIn('Verified result', self.speech_events()[-1]['content'])
        self.assertEqual(self.adapter.ledger.get(job)['delivery'], 'submitted')
        self.assertIsNone(self.adapter.ledger.get(job)['progress_done'])
        self.assertEqual(len(self.calls), 1)

    async def test_rejected_progress_keeps_session_and_final_delivery_independent(self):
        self.conn.ready = True
        self.adapter.active = self.conn
        job = await self.add('working', 'What is the result?')
        await self.tick()
        identity = self.adapter.ledger.get(job)['relay_id']
        state = self.states[identity]
        state.update(id=identity, pendingReason='explicit_pending', pendingReply='Step 1/5',
                     updated=time.time())
        self.conn.output_active = True
        await self.tick()
        quiet = self.conn.send_live.call_args.args[0]
        self.assertEqual(quiet['type'], 'session.thinking.append')
        self.assertEqual(self.speech_events(), [])
        state.update(pendingReply='Step 2/5')
        await self.tick()
        self.assertEqual(self.conn.send_live.call_args.args[0], quiet)
        self.assertTrue(self.conn.progress_event({'type':'session.thinking.appended',
                                                   'client_event_id':quiet['event_id']}))
        self.conn.output_active = False
        state.update(pendingReply='Step 3/5')
        await self.tick()
        spoken = self.speech_events()[0]
        self.assertIn('Step 3 of 5', spoken['content'])
        self.conn.ws = AsyncMock(closed=False)
        self.conn.live = AsyncMock()
        rejected = {'type':'error', 'error':{'client_event_id':spoken['event_id'], 'message':'Rejected'}}
        transcript = {'type':'session.input_transcript.delta', 'delta':'Hello'}
        self.conn.live.__aiter__.return_value = [
            SimpleNamespace(type=WSMsgType.TEXT, data=json.dumps(e)) for e in (rejected, transcript)]
        await self.conn.receive()
        self.assertEqual([c.args[0]['type'] for c in self.conn.ws.send_json.await_args_list], ['transcript'])
        self.assertFalse(self.conn.pending_progress)
        self.assertEqual(self.adapter.ledger.get(job)['status'], 'waiting')
        self.assertEqual(self.adapter.ledger.get(job)['delivery'], 'pending')
        self.assertEqual(len(self.calls), 1)

    async def test_progress_requires_current_session_fresh_report_and_matching_request(self):
        self.conn.ready = True
        self.adapter.active = self.conn
        job = await self.add('stale', 'What is the result?')
        await self.tick()
        identity = self.adapter.ledger.get(job)['relay_id']
        state = self.states[identity]
        state.update(id='other', pendingReason='explicit_pending', pendingReply='Step 3/10', updated=time.time())
        await self.tick()
        self.assertIsNone(self.adapter.ledger.get(job)['progress_done'])
        state.update(id=identity, updated=time.time()-65)
        await self.tick()
        state.update(updated=time.time())
        await self.tick()
        self.assertEqual(self.speech_events(), [])
        other = Connection(self.adapter, AsyncMock(), OWNER)
        other.ready = True
        other.send_live = AsyncMock(return_value=True)
        self.adapter.active = other
        state.update(pendingReply='Step 4/10')
        await self.tick()
        self.assertFalse(any('Step 4' in c.args[0]['content'] or 'step 4' in c.args[0]['content']
                             for c in other.send_live.call_args_list))

    async def test_active_result_submitted_not_claimed_audible_and_no_duplicate(self):
        self.conn.ready=True;self.adapter.active=self.conn
        job=await self.add('result','What is the time?');await self.tick();self.complete(job);await self.tick();await self.tick()
        self.assertEqual(self.adapter.ledger.get(job)['delivery'],'submitted');self.assertEqual(len(self.speech_events()),1)
    async def test_ambiguous_voice_send_preserves_success_without_duplicate(self):
        self.conn.ready=True;self.adapter.active=self.conn;self.conn.send_live=AsyncMock(side_effect=ConnectionError('ambiguous'))
        job=await self.add('result','What is the time?');await self.tick();self.complete(job);await self.tick();await self.tick()
        row=self.adapter.ledger.get(job);self.assertEqual(row['status'],'completed');self.assertEqual(row['delivery'],'uncertain');self.assertEqual(len(self.speech_events()),1)
    async def test_reconnected_voice_gets_pending_result_and_context_retains_it(self):
        job=await self.add('result','What is the time?');await self.tick();self.complete(job)
        new=Connection(self.adapter, AsyncMock(), OWNER);new.ready=True;new.send_live=AsyncMock(return_value=True);self.adapter.active=new
        await self.tick();event=new.send_live.call_args.args[0];self.assertIsNone(event['delegation_id']);self.assertIn('earlier request',event['content']);self.assertIn('Verified result',self.adapter.ledger.context())

    async def test_provider_ack_during_send_cannot_be_regressed(self):
        self.conn.ready=True;self.adapter.active=self.conn
        async def send(event):
            self.adapter.provider_delivery_event({'type':'session.commentary.appended','client_event_id':event['event_id']})
            return True
        self.conn.send_live=AsyncMock(side_effect=send)
        job=await self.add('accepted','What is the result?');await self.tick();self.complete(job);await self.tick()
        self.assertEqual(self.adapter.ledger.get(job)['delivery'],'accepted')
        await self.tick();self.assertEqual(len(self.speech_events()),1)
    async def test_provider_rejection_during_send_retains_inactive_notification(self):
        self.conn.ready=True;self.adapter.active=self.conn
        async def send(event):
            self.adapter.provider_delivery_event({'type':'error','error':{'client_event_id':event['event_id'],'message':'Rejected'}})
            return True
        self.conn.send_live=AsyncMock(side_effect=send)
        job=await self.add('rejected','What is the result?');await self.tick();self.complete(job);await self.tick();await self.tick()
        self.assertEqual(self.adapter.ledger.get(job)['delivery'],'rejected');self.assertEqual(len(self.speech_events()),1)
        self.assertIsNotNone(self.adapter.ledger.claim_delivery(job,'office-announcement'))
    async def test_long_spoken_result_is_bounded_full_detail_retained(self):
        self.conn.ready=True;self.adapter.active=self.conn
        job=await self.add('long','What is the result?');await self.tick();detail='Verified detail. '*500;self.complete(job,detail);await self.tick()
        event=self.conn.send_live.call_args.args[0];self.assertLessEqual(len(event['content']),1100)
        self.assertIn('full result retained',event['content']);self.assertEqual(self.adapter.ledger.get(job)['reply'],detail.strip())
    async def test_voice_idle_timeout_is_independent_of_pending_jobs(self):
        await self.add('long','What is the result?');await self.tick()
        self.conn.ready=True;self.conn.last_activity=time.monotonic()-self.args.idle_seconds-1
        await asyncio.wait_for(self.conn.watchdog(),1)
        self.conn.ws.close.assert_awaited_once();self.assertEqual(self.adapter.ledger.rows()[0]['status'],'dispatched')

class NotificationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=ProtocolTests.asyncSetUp
    asyncTearDown=ProtocolTests.asyncTearDown
    async def seed(self):
        self.adapter.access.policy['profiles']['owner'] = ['ask_henry']
        self.adapter.access.policy['devices']['test'] = dict(name='Test', room='Office',
            environment='live', profile='owner', interface='echo')
        self.owner_token = self.adapter.access.issue('test')
        self.adapter.ledger.begin('notification','What is the result?');self.adapter.ledger.finish('notification','completed','Retained detail')
    async def post(self,path,body):
        return await self.client.post(path,json=body,headers={'Authorization':'Bearer '+self.owner_token})
    async def test_notification_requires_fresh_unmuted_idle_online_office_state(self):
        await self.seed();good={'device_id':'office','online':True,'muted':False,'busy':False}
        for changed in ({'muted':True},{'online':False},{'busy':True},{'device_id':'other'},{'muted':None}):
            r=await self.post('/notifications/claim',{**good,**changed});self.assertEqual((await r.json()),{'notification':None})
        self.assertEqual(self.adapter.ledger.get('notification')['delivery'],'pending')
        self.adapter.active=Connection(self.adapter, AsyncMock(), OWNER)
        r=await self.post('/notifications/claim',good);self.assertEqual((await r.json()),{'notification':None});self.adapter.active=None
    async def test_notification_atomic_claim_and_idempotent_playback_ack(self):
        await self.seed();good={'device_id':'office','online':True,'muted':False,'busy':False}
        replies=await asyncio.gather(self.post('/notifications/claim',good),self.post('/notifications/claim',good));data=[await r.json() for r in replies]
        claimed=next(r for r in data if 'delivery_id' in r);self.assertEqual(sum('delivery_id' in r for r in data),1)
        for status in ('submitted','played','not_sent'):
            r=await self.post('/notifications/ack',{'delivery_id':claimed['delivery_id'],'status':status});self.assertEqual(r.status,200)
        self.assertEqual(self.adapter.ledger.get('notification')['delivery'],'played')
        self.assertIn('Retained detail',self.adapter.ledger.context())
    async def test_proven_not_sent_can_be_claimed_later_but_ambiguous_cannot(self):
        await self.seed();good={'device_id':'office','online':True,'muted':False,'busy':False}
        first=await (await self.post('/notifications/claim',good)).json()
        await self.post('/notifications/ack',{'delivery_id':first['delivery_id'],'status':'not_sent'})
        second=await (await self.post('/notifications/claim',good)).json();self.assertNotEqual(first['delivery_id'],second['delivery_id'])
        await self.post('/notifications/ack',{'delivery_id':second['delivery_id'],'status':'uncertain'})
        third=await (await self.post('/notifications/claim',good)).json();self.assertEqual(third,{'notification':None})
    async def test_notification_endpoints_reject_missing_auth_and_browser_origin(self):
        r=await self.client.post('/notifications/claim',json={});self.assertEqual(r.status,401)
        r=await self.client.post('/notifications/claim',json={},headers={'Authorization':'Bearer '+self.adapter.token,'Origin':'https://evil.invalid'});self.assertEqual(r.status,403)

if __name__=='__main__':unittest.main()
