"""Offline, recoverable cancellation of stale Jarvis work. Never executes jobs.

Both Mac dispatch services must be fenced; this module does not restart them.
A new explicit request, not restoration of this snapshot, authorises new work.
"""
from __future__ import annotations
import argparse,contextlib,fcntl,json,os,shutil,sqlite3,subprocess,time
from pathlib import Path
import relay

TERMINAL=frozenset(('completed','failed','needs_clarification'))
STALE_DELIVERY=frozenset(('pending','rejected','submitting','submitted','uncertain'))

def running_services():
    """Fail closed on either a live dispatch process or a loaded launchd job."""
    result=subprocess.run(['/bin/ps','-axo','pid=,command='],capture_output=True,text=True,check=True)
    active=[line.strip() for line in result.stdout.splitlines() if any(token in line for token in ('/EchoRuntime/adapter.py','/OwnerRelayRuntime/owner_relay.py','/OwnerRelayRuntime/relay.py'))]
    for label in ('com.ai.openclaw.jarvis-echo-owner-relay','com.ai.openclaw.jarvis-echo-adapter'):
        status=subprocess.run(['/bin/launchctl','print',f'gui/{os.getuid()}/{label}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if status.returncode==0:active.append(label+' loaded')
    return active

def _write(path,value):
    relay.write_once(path,value)

def _sync_tree(path):
    for item in path.rglob('*'):
        if item.is_file():
            item.chmod(0o600)
            with item.open('rb') as stream:os.fsync(stream.fileno())
        elif item.is_dir():item.chmod(0o700)
    for item in sorted((p for p in path.rglob('*') if p.is_dir()),reverse=True):relay.sync_directory(item)
    relay.sync_directory(path)

def _verify(db,state):
    counts={
        'runnable':db.execute("SELECT count(*) FROM jobs WHERE status NOT IN ('completed','failed','needs_clarification')").fetchone()[0],
        'stale_deliveries':db.execute("SELECT count(*) FROM jobs WHERE delivery IN ('pending','rejected','submitting','submitted','uncertain')").fetchone()[0],
    }
    counts['recovery_ids']=relay.recovery_ids(state)
    if counts['runnable'] or counts['stale_deliveries'] or counts['recovery_ids']:raise RuntimeError('Recovery verification failed; keep dispatch services fenced')
    return counts

def quarantine_stale(state,archive,*,reason,executed=None,service_probe=running_services):
    """Snapshot and terminally quarantine all existing stale work while offline.

    executed is an explicit mapping of ledger IDs to independently verified
    {reply, evidence:[private references], relay_id}. It is reconciliation only,
    never an instruction to perform an action. Missing execution evidence is
    terminal administrative cancellation with the prior outcome unconfirmed.
    """
    state=Path(state).resolve(strict=True);archive=Path(archive).absolute();executed=executed or {}
    if not isinstance(reason,str) or not reason.strip():raise ValueError('Cancellation reason required')
    if service_probe():raise RuntimeError('Dispatch services still live or loaded; fence them before recovery')
    database=state/'delegations.sqlite3'
    if not database.is_file():raise ValueError('Existing ledger required')
    if archive==state or state in archive.parents:raise ValueError('Recovery archive must be outside live state')
    with contextlib.ExitStack() as stack:
        for name in ('owner-relay.lock','relay.lock'):
            lock=stack.enter_context((state/name).open('a'));os.chmod(lock.name,0o600)
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise RuntimeError('Dispatch services hold recovery lock')
        db=sqlite3.connect(database);db.row_factory=sqlite3.Row;stack.callback(db.close)
        if (archive/'recovery-report.json').is_file():
            report=json.loads((archive/'recovery-report.json').read_text())
            if report['state']!=str(state) or report['reason']!=reason:raise ValueError('Archive belongs to a different recovery')
            _verify(db,state);return report
        if archive.exists():raise ValueError('Incomplete or occupied archive: inspect before retry; keep services fenced')
        rows=[dict(r) for r in db.execute('SELECT * FROM jobs ORDER BY created,id')];by_id={r['id']:r for r in rows}
        for identity,proof in executed.items():
            row=by_id.get(identity)
            if row is None or row['status'] in TERMINAL:raise ValueError('Executed reconciliation needs an existing nonterminal job')
            if not isinstance(proof,dict) or not isinstance(proof.get('reply'),str) or not proof['reply'].strip() or not isinstance(proof.get('evidence'),list) or not proof['evidence'] or not all(isinstance(ref,str) and ref.strip() for ref in proof['evidence']):raise ValueError('Verified reply and evidence required')
            if proof.get('relay_id')!=row['relay_id']:raise ValueError('Executed evidence must identify original relay request')
        archive.mkdir(parents=True,mode=0o700);archive.chmod(0o700)
        snapshot=sqlite3.connect(archive/'delegations.before.sqlite3');db.backup(snapshot);snapshot.close()
        spool=state/'relay-spool';spool.mkdir(exist_ok=True,mode=0o700)
        shutil.copytree(spool,archive/'relay-spool.before')
        # The SQLite backup retains full history. The bounded JSON manifest
        # records only affected IDs and state, not full transcripts.
        _write(archive/'jobs.before.json',[
            {key: row[key] for key in ('id','relay_id','status','delivery','dispatched')}
            for row in rows if row['status'] not in TERMINAL or row['delivery'] in STALE_DELIVERY
        ])
        _write(archive/'recovery-intent.json',{'state':str(state),'reason':reason,'executed':executed,'at':time.time()})
        _sync_tree(archive)
        # Probe again at the last boundary before mutation. Existing locks also
        # prevent an owner/relay starting while this administrative edit runs.
        if service_probe():raise RuntimeError('Dispatch services restarted during snapshot; keep fenced')
        quarantine=archive/'relay-quarantine';quarantine.mkdir(mode=0o700)
        unresolved=[]
        for request in sorted(spool.glob('*.request.json')):
            identity=relay.request_id(request.name.removesuffix('.request.json'))
            result=spool/(identity+'.result.json')
            terminal=False
            if result.is_file():
                value=json.loads(result.read_text());terminal=value.get('status') in TERMINAL
            if not terminal:unresolved.append(identity)
        # Move complete original-ID sets, including any late completion receipt;
        # restarting a relay cannot resurrect unresolved stale requests.
        for identity in unresolved:
            for path in sorted(spool.glob(identity+'.*')):os.replace(path,quarantine/path.name)
        relay.sync_directory(spool);relay.sync_directory(quarantine)
        nonterminal=[r for r in rows if r['status'] not in TERMINAL]
        stale=[r for r in rows if r['delivery'] in STALE_DELIVERY]
        try:
            db.execute('BEGIN IMMEDIATE')
            for row in nonterminal:
                proof=executed.get(row['id'])
                if proof:
                    status='completed';reply=proof['reply'].strip();error='Administratively reconciled from verified historical execution; no action replayed.'
                else:
                    status='failed'
                    suffix='This job had not been dispatched by the adapter.' if row['status']=='queued' and row['dispatched'] is None else 'Earlier execution outcome remains unconfirmed; original evidence retained.'
                    reply='Administratively cancelled during authorised repair. No action was replayed. '+suffix;error=reason
                db.execute("UPDATE jobs SET status=?,reply=?,error=?,delivery='quarantined',updated=? WHERE id=?",(status,reply,error,time.time(),row['id']))
            db.execute("UPDATE jobs SET delivery='quarantined',updated=? WHERE delivery IN ('pending','rejected','submitting','submitted','uncertain')",(time.time(),))
            db.commit()
        except BaseException:db.rollback();raise
        verified=_verify(db,state)
        report={'state':str(state),'reason':reason,'at':time.time(),'counts':{'nonterminal':len(nonterminal),'reconciled':len(executed),'cancelled':len(nonterminal)-len(executed),'stale_delivery':len(stale),'spool_sets':len(unresolved)},'reconciled':executed,'quarantined_ids':[r['id'] for r in nonterminal],'quarantined_relay_ids':unresolved,'verification':verified}
        _write(archive/'recovery-report.json',report);_sync_tree(archive)
        return report

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--state',type=Path,required=True);parser.add_argument('--archive',type=Path,required=True);parser.add_argument('--reason',required=True);parser.add_argument('--executed',type=Path)
    args=parser.parse_args();executed=json.loads(args.executed.read_text()) if args.executed else None
    report=quarantine_stale(args.state,args.archive,reason=args.reason,executed=executed)
    print(json.dumps({'counts':report['counts'],'verification':report['verification']}))
if __name__=='__main__':main()
