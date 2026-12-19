import concurrent.futures,json,os,select,subprocess,sys,tempfile,time,unittest,uuid
from pathlib import Path
import relay


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='echo-relay-',dir='/tmp')
        self.state,self.spool=relay.prepare(Path(self.tmp.name))
    def tearDown(self):self.tmp.cleanup()
    def seed(self,**updates):
        identity=str(uuid.uuid4())
        request={'id':identity,'sessionKey':relay.TARGET,'message':'Read-only test','created':time.time(),'expires':time.time()+10}
        request.update(updates);relay.write_once(self.spool/(identity+'.request.json'),request)
        return identity
    def test_claim_once(self):
        identity=self.seed();self.assertTrue(relay.read_request(identity,self.state)['claimed'])
        self.assertEqual(relay.read_request(identity,self.state)['reason'],'already_claimed')
    def test_expired_request_never_claimed(self):
        identity=self.seed(expires=time.time()-1)
        self.assertEqual(relay.read_request(identity,self.state)['reason'],'expired')
        self.assertFalse((self.spool/(identity+'.claimed.json')).exists())
    def test_immutable_result_and_private_permissions(self):
        identity=self.seed();relay.read_request(identity,self.state)
        relay.save_result(identity,{'status':'completed','reply':'Verified'},self.state)
        with self.assertRaises(FileExistsError):relay.save_result(identity,{'status':'completed','reply':'Changed'},self.state)
        path=self.spool/(identity+'.result.json')
        self.assertEqual(json.loads(path.read_text())['reply'],'Verified')
        self.assertEqual(path.stat().st_mode&0o777,0o600)
        self.assertEqual(self.spool.stat().st_mode&0o777,0o700)
    def test_invalid_targets_and_paths_rejected_before_socket(self):
        with self.assertRaises(ValueError):relay.run_request('test','agent:other:main',state=self.state)
        with self.assertRaises(ValueError):relay.read_request('../../escape',self.state)
    def test_socket_roundtrip_and_no_startup_replay(self):
        self.seed()
        server=subprocess.Popen([sys.executable,str(Path(relay.__file__)), '--state',str(self.state),'serve'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            deadline=time.monotonic()+3
            while not (self.state/'relay.sock').exists() and time.monotonic()<deadline:time.sleep(.01)
            self.assertTrue((self.state/'relay.sock').exists())
            self.assertFalse(select.select([server.stdout],[],[],.1)[0])
            with concurrent.futures.ThreadPoolExecutor() as pool:
                pending=pool.submit(relay.run_request,'A harmless lookup',state=self.state,timeout=3)
                self.assertTrue(select.select([server.stdout],[],[],2)[0])
                identity=server.stdout.readline().strip()
                self.assertEqual(str(uuid.UUID(identity)),identity)
                request=relay.read_request(identity,self.state)
                self.assertTrue(request['message'].startswith('A harmless lookup'))
                self.assertIn(f'<voice-result id="{identity}" status="completed">',request['message'])
                self.assertEqual(request['resultContract'], 3)
                relay.save_result(identity,{'status':'completed','reply':'Verified local test'},self.state)
                self.assertEqual(pending.result(timeout=2)[0],'Verified local test')
        finally:
            server.terminate();server.wait(timeout=3);server.stdout.close();server.stderr.close()
    def test_prompt_uses_shared_instructions_without_specialist_routing(self):
        message=relay.prompt('latest','conversation','completed work')
        self.assertNotIn('sessions_spawn', message)
        self.assertNotIn('Home Agent', message)
        self.assertNotIn('Wispr', message)
        self.assertIn('Related background work:\ncompleted work', message)
        instructions = Path(__file__).resolve().parents[1] / 'Shared/voice/prompts/tools/henry.md'
        self.assertTrue(message.startswith(instructions.read_text().strip()))
        self.assertIn('Latest request:\nlatest', message)
        self.assertNotIn('<voice-result', message)
        identity = str(uuid.uuid4())
        self.assertIn(f'<voice-result id="{identity}" status="pending">Step 3 of 10</voice-result>',
                      relay.correlated_message(message, identity, contract=5))
    def test_read_slots_bounded_and_restricted(self):
        self.assertEqual(len(relay.READ_TARGETS),3)
        self.assertNotIn(relay.TARGET+'-read-4',relay.ALLOWED_TARGETS)
        self.assertIn('Do not change source records',relay.prompt('look up','conversation','',read_only=True))
    def test_pending_only_new_unclaimed_live_admissions(self):
        boundary=time.time()
        self.seed(created=boundary-10)
        self.seed(created=boundary+0.01,expires=boundary-1)
        claimed=self.seed(created=boundary+0.02);relay.read_request(claimed,self.state)
        current=self.seed(created=boundary+0.03)
        self.assertEqual(relay.pending_requests(boundary,self.state),[current])
        self.assertTrue(relay.read_request(current,self.state)['claimed'])
        self.assertEqual(relay.pending_requests(boundary,self.state),[])
    def test_pending_handles_incomplete_admission_publication(self):
        (self.spool/(str(uuid.uuid4())+'.request.json')).write_text('{')
        self.assertEqual(relay.pending_requests(time.time()-1,self.state),[])
    def test_durable_claim_recovers_without_reexecution_after_deadline(self):
        identity=self.seed(version=2)
        first=relay.read_request(identity,self.state);self.assertTrue(first['claimed'])
        relay.save_state(identity,{'status':'waiting','runId':'real-run-identity'},self.state)
        request=json.loads((self.spool/(identity+'.request.json')).read_text())
        request['expires']=time.time()-1
        (self.spool/(identity+'.request.json')).write_text(json.dumps(request))
        recovered=relay.read_request(identity,self.state)
        self.assertFalse(recovered['claimed']);self.assertTrue(recovered['recoverable'])
        self.assertEqual(recovered['state']['runId'],'real-run-identity')
        self.assertEqual(relay.get_job_state(identity,self.state)['status'],'overdue')
        self.assertIn(identity,relay.recovery_ids(self.state))
        relay.save_result(identity,{'status':'completed','reply':'Late verified result','runId':'real-run-identity'},self.state)
        self.assertEqual(relay.get_job_state(identity,self.state)['reply'],'Late verified result')
        self.assertNotIn(identity,relay.recovery_ids(self.state))

    def test_recovery_never_resurrects_legacy_or_completed_work(self):
        legacy=self.seed();relay.read_request(legacy,self.state)
        admitted=self.seed(version=2);relay.read_request(admitted,self.state)
        queued=self.seed(version=2)
        done=self.seed(version=2);relay.read_request(done,self.state)
        relay.save_result(done,{'status':'completed','reply':'Done'},self.state)
        expired=self.seed(version=2,expires=time.time()-1)
        self.assertEqual(set(relay.recovery_ids(self.state)),{admitted,queued})

    def test_unknown_identity_is_not_failure(self):
        identity=str(uuid.uuid4())
        self.assertEqual(relay.get_job_state(identity,self.state)['status'],'unknown')
        self.assertIsNone(relay.get_result(identity,self.state))

    def test_observations_do_not_publish_a_terminal_result(self):
        identity=self.seed(version=2);relay.read_request(identity,self.state)
        for status in ('dispatched','waiting','uncertain'):
            relay.save_state(identity,{'status':status,'runId':'same-run'},self.state)
            self.assertIsNone(relay.get_result(identity,self.state))
            self.assertEqual(relay.get_job_state(identity,self.state)['status'],status)
        self.assertFalse(relay.read_request(identity,self.state)['claimed'])

    def test_stream_restart_emits_recovery_without_new_claim(self):
        identity=self.seed(version=2);relay.read_request(identity,self.state)
        server=subprocess.Popen([sys.executable,str(Path(relay.__file__)), '--state',str(self.state),'serve'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            self.assertTrue(select.select([server.stdout],[],[],2)[0])
            self.assertEqual(server.stdout.readline().strip(),identity)
            recovered=relay.read_request(identity,self.state)
            self.assertFalse(recovered['claimed']);self.assertTrue(recovered['recoverable'])
        finally:
            server.terminate();server.wait(timeout=3);server.stdout.close();server.stderr.close()

    def test_transport_timeout_preserves_durable_job(self):
        server=subprocess.Popen([sys.executable,str(Path(relay.__file__)), '--state',str(self.state),'serve'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            deadline=time.monotonic()+3
            while not (self.state/'relay.sock').exists() and time.monotonic()<deadline:time.sleep(.01)
            with self.assertRaisesRegex(TimeoutError,'job remains pending'):
                relay.run_request('Harmless long lookup',state=self.state,timeout=.05)
            identity=server.stdout.readline().strip()
            self.assertEqual(relay.get_job_state(identity,self.state)['status'],'queued')
            self.assertGreater(relay.get_job_state(identity,self.state)['expires']-time.time(),3500)
            self.assertIsNone(relay.get_result(identity,self.state))
            self.assertTrue(relay.read_request(identity,self.state)['claimed'])
            relay.save_result(identity,{'status':'completed','reply':'Eventually'},self.state)
            self.assertEqual(relay.get_result(identity,self.state)['reply'],'Eventually')
        finally:
            server.terminate();server.wait(timeout=3);server.stdout.close();server.stderr.close()

    def test_actual_automation_script(self):
        result=subprocess.run(['node',str(Path(__file__).with_name('test_relay_automation.js'))],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)


if __name__=='__main__':unittest.main()
