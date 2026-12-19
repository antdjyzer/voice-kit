"""Offline administrative-recovery regression tests; never a household API."""
import asyncio,json,os,sqlite3,tempfile,time,unittest,uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from durable_jobs import Ledger,DurableJobs
import relay

BASELINE=os.environ.get('JARVIS_RECOVERY_BASELINE')=='1'

def recover(state,archive,**kwargs):
    if BASELINE:
        # Reproduce the unsafe queue-only reset: release blocker but leave the
        # stale queued action and durable IPC request behind. Never live state.
        db=sqlite3.connect(state/'delegations.sqlite3')
        db.execute("UPDATE jobs SET status='failed',delivery='quarantined' WHERE status!='queued'");db.commit();db.close()
        return {}
    from recovery import quarantine_stale
    return quarantine_stale(state,archive,**kwargs)

class Harness(DurableJobs):
    def __init__(self,state):
        self.args=SimpleNamespace(state=state);self.ledger=Ledger(state/'delegations.sqlite3');self.active=None
        self.audit=SimpleNamespace(write=lambda *a,**k:None);self.init_jobs()

class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.base=Path(self.tmp.name);self.state=self.base/'state';self.state.mkdir();self.archive=self.base/'archive'
        self.app=Harness(self.state);self.ledger=self.app.ledger
        self.ledger.begin('executed-downstairs','Turn off downstairs lights');row=self.ledger.get('executed-downstairs')
        self.executed_id=row['relay_id'];self.ledger.update(row['id'],status='waiting',worker='agent:codex:voice-echo-office',dispatched=100,run_id='original-run')
        self.ledger.begin('stale-loft','Turn off loft lights');self.loft_id=self.ledger.get('stale-loft')['relay_id']
        _,spool=relay.prepare(self.state)
        request={'id':self.executed_id,'version':2,'created':time.time()-100,'expires':time.time()+1000,'sessionKey':relay.TARGET,'message':'old downstairs request'}
        relay.write_once(spool/(self.executed_id+'.request.json'),request);relay.write_once(spool/(self.executed_id+'.claimed.json'),{'at':100})
        relay.write_once(spool/(self.executed_id+'.state.json'),{'status':'waiting','runId':'original-run'})
        self.executed={'executed-downstairs':{'reply':'Downstairs switched off; unavailable lights remain unverified.','evidence':['history:verified-ha-readback'], 'relay_id':self.executed_id}}
    async def asyncTearDown(self):
        await self.app.finish_submissions();self.ledger.db.close();self.tmp.cleanup()
    def contain(self,**kwargs):
        return recover(self.state,self.archive,reason='Authorised repair, no replay',executed=self.executed,service_probe=lambda:[],**kwargs)
    async def test_stale_queued_actuation_never_dispatches_after_releasing_lane(self):
        self.contain();calls=[]
        with patch('durable_jobs.relay.submit_delegate',side_effect=lambda *a,**k:calls.append(a)):
            await self.app.process_jobs();await self.app.finish_submissions()
        self.assertEqual(calls,[], 'old loft request must not dispatch when downstairs lane releases')
        self.assertEqual(self.ledger.get('stale-loft')['status'],'failed');self.assertEqual(self.ledger.get('stale-loft')['delivery'],'quarantined')
    async def test_ledger_only_reset_cannot_resurrect_claimed_spool(self):
        self.contain();self.assertEqual(relay.recovery_ids(self.state),[])
        quarantined=self.archive/'relay-quarantine';self.assertTrue((quarantined/(self.executed_id+'.request.json')).exists())
    async def test_executed_outcome_reconciles_original_identity_without_replay(self):
        self.contain();row=self.ledger.get('executed-downstairs')
        self.assertEqual(row['status'],'completed');self.assertEqual(row['reply'],self.executed['executed-downstairs']['reply'])
        self.assertEqual(row['relay_id'],self.executed_id);self.assertEqual(row['run_id'],'original-run');self.assertEqual(row['dispatched'],100);self.assertEqual(row['delivery'],'quarantined')
    async def test_fresh_command_advances_after_recovery_not_stale_command(self):
        self.contain();self.ledger.begin('new-authorised-safe-mock','Turn off test fixture');calls=[]
        with patch('durable_jobs.relay.submit_delegate',side_effect=lambda latest,*a,**k:calls.append(latest)):
            await self.app.process_jobs();await self.app.finish_submissions()
        self.assertEqual(calls,['Turn off test fixture'])
    async def test_backup_retains_original_ledger_spool_and_provenance(self):
        self.contain();original=sqlite3.connect(self.archive/'delegations.before.sqlite3');row=original.execute("select status,delivery from jobs where id='stale-loft'").fetchone();original.close()
        self.assertEqual(row,('queued','pending'));self.assertTrue((self.archive/'relay-spool.before'/(self.executed_id+'.request.json')).exists())
        report=json.loads((self.archive/'recovery-report.json').read_text());self.assertEqual(report['reason'],'Authorised repair, no replay');self.assertEqual(report['counts']['nonterminal'],2)
    async def test_idempotent_repeat_does_not_restore_queue_or_duplicate_dispatch(self):
        first=self.contain();second=self.contain();self.assertEqual(first,second);self.assertEqual(self.ledger.get('stale-loft')['status'],'failed');self.assertEqual(relay.recovery_ids(self.state),[])
    async def test_services_live_fail_closed_without_mutation(self):
        if BASELINE:self.skipTest('baseline safety guard absent')
        from recovery import quarantine_stale
        with self.assertRaisesRegex(RuntimeError,'services'):
            quarantine_stale(self.state,self.archive,reason='repair',executed=self.executed,service_probe=lambda:['123 adapter.py'])
        self.assertEqual(self.ledger.get('stale-loft')['status'],'queued');self.assertFalse(self.archive.exists())
    async def test_unknown_execution_is_cancelled_not_falsely_completed(self):
        if BASELINE:self.skipTest('baseline did not preserve provenance')
        from recovery import quarantine_stale
        quarantine_stale(self.state,self.archive,reason='repair',service_probe=lambda:[])
        row=self.ledger.get('executed-downstairs');self.assertEqual(row['status'],'failed');self.assertIn('unconfirmed',row['reply']);self.assertEqual(row['run_id'],'original-run')
    async def test_missing_execution_evidence_fails_before_mutation(self):
        if BASELINE:self.skipTest('baseline did not validate execution evidence')
        from recovery import quarantine_stale
        with self.assertRaises(ValueError):quarantine_stale(self.state,self.archive,reason='repair',executed={'executed-downstairs':{'reply':'done','evidence':[]}},service_probe=lambda:[])
        self.assertEqual(self.ledger.get('stale-loft')['status'],'queued')
    async def test_already_completed_stale_output_quarantined_but_accepted_preserved(self):
        if BASELINE:self.skipTest('baseline did not preserve output state')
        self.ledger.begin('old-output','past question');self.ledger.finish('old-output','completed','past answer')
        self.ledger.begin('accepted','past verified question');self.ledger.finish('accepted','completed','past answer');self.ledger.update('accepted',delivery='accepted')
        self.contain();self.assertEqual(self.ledger.get('old-output')['delivery'],'quarantined');self.assertEqual(self.ledger.get('accepted')['delivery'],'accepted')

if __name__=='__main__':unittest.main()
