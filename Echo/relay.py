#!/usr/bin/env python3
"""Private IPC for an attributed OpenClaw automation; never invokes a CLI agent.

The stream source emits opaque request IDs only. The automation claims each ID
once, uses its real sessions_send tool, and returns an immutable result file.
Neither source restart nor an uncertain result re-dispatches a request.
"""
from __future__ import annotations
import argparse, base64, fcntl, json, os, re, socket, stat, sys, time, uuid
from pathlib import Path

DEFAULT_STATE = Path.home() / 'Library/Application Support/Jarvis/Echo'
TARGET = 'agent:codex:voice-echo-office'
READ_TARGETS = frozenset(f'{TARGET}-read-{slot}' for slot in range(1,4))
ALLOWED_TARGETS = frozenset((TARGET,'agent:codex:henry-echo-architecture-demo')) | READ_TARGETS
MAX_BYTES = 131072
MAX_JOB_SECONDS = 86400
RECOVERY_INTERVAL = 30.0


def prepare(state):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True); state.chmod(0o700)
    spool = state / 'relay-spool'
    spool.mkdir(exist_ok=True); spool.chmod(0o700)
    return state, spool


def request_id(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError('Invalid relay request ID')
    return value


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)


def write_once(path, value):
    """Publish a complete fsynced document atomically, without overwriting."""
    data = json.dumps(value, ensure_ascii=False).encode()
    if len(data) > MAX_BYTES: raise ValueError('Relay data exceeds limit')
    temporary = path.with_name(path.name+'.publish-'+str(uuid.uuid4())+'.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        os.link(temporary, path)
        sync_directory(path.parent)
    finally: temporary.unlink(missing_ok=True)


def _henry_instructions():
    here = Path(__file__).resolve().parent
    folder = here / 'voice' if (here / 'voice').is_dir() else here.parent / 'Shared/voice'
    text = (folder / 'prompts/tools/henry.md').read_text(encoding='utf-8').strip()
    if not text:
        raise ValueError('Missing Henry instructions')
    return text


READ_ONLY_GUARD = """READ-ONLY WORKER: You may inspect authorised sources and return facts. Do not change source records, tasks, devices, messages or settings. You may refresh derived local caches from authorised sources. If the latest request needs a state change, ask for clarification instead of acting. This restriction also applies to specialists you consult."""


def prompt(latest, transcript, shared_context, *, read_only=False):
    parts = [_henry_instructions(),
             'Conversation so far:\n' + transcript[-12000:],
             'Latest request:\n' + latest,
             'Related background work:\n' + (shared_context or '(None)')]
    if read_only:
        import freshness
        evidence = freshness.context_for(latest)
        if evidence:
            parts.append('Fresh evidence for this request:\n' + evidence)
        parts.append(READ_ONLY_GUARD)
    return '\n\n'.join(parts) + '\n'


def run_delegate(latest, transcript, shared_context, session_key=TARGET, *, state=DEFAULT_STATE, timeout=190, read_only=False):
    return run_request(prompt(latest,transcript,shared_context,read_only=read_only or session_key in READ_TARGETS),session_key,state=state,timeout=timeout)


STEP_REPORT = re.compile(
    r'Step ([1-9][0-9]{0,3})(?: of |/)([1-9][0-9]{0,3})(?: (?:is )?done[.,] still working\.?)?', re.I)


def progress_counts(state, identity):
    """Only structured, explicitly pending reports may reach a voice client."""
    if (state.get('id') != identity or state.get('status') != 'waiting'
            or state.get('pendingReason') != 'explicit_pending'):
        return None
    match = STEP_REPORT.fullmatch(str(state.get('pendingReply', '')))
    if match:
        done, total = map(int, match.groups())
        if done < total:
            return done, total
    return None


def correlated_message(message, identity, *, contract=3):
    """Give delayed specialist continuations a stable, non-semantic result key."""
    identity = request_id(identity)
    if contract < 3:
        # Non-Office clients may still use the historical stream transport.
        # This change must not silently upgrade an unrelated client contract.
        return message + f'''\n\n[Private voice transport contract; not speech]
Request ID: {identity}
When fully resolved, return the verified answer inside exactly:
<voice-result id="{identity}">the answer</voice-result>
Do not use this marker for progress or pending handoffs. Retain the ID for later specialist completion. Never repeat an action to recover a missing reply.
'''
    clarification = ''
    if contract >= 4:
        clarification = f"""
If required details are missing and you have made NO tool calls or handoffs,
return exactly:
<voice-result id="{identity}" status="needs_clarification">one concise question</voice-result>
This closes the attempt without a write. Ask for a restatement with the missing
detail. An old clarification, a bare "yes", or an unrelated reply does not
authorise executing an earlier request. Require a fresh explicit, self-contained
action request. If a tool or handoff was used, keep the normal result contract.
"""
    return message + f'''\n\n[Private voice transport contract; not speech]
Request ID: {identity}
Result contract: {contract}. When this request is fully resolved, put its concise verified final answer inside exactly:
<voice-result id="{identity}" status="completed">the verified answer</voice-result>
For an actual terminal failure, use status="failed" with the verified failure. A handoff, queued/accepted send, timeout waiting for a specialist, or missing confirmation is NOT a terminal failure. If work is still outstanding, use only:
<voice-result id="{identity}" status="pending">what is still awaited</voice-result>
For meaningful progress with a known total, you may send a standalone interim commentary message:
<voice-result id="{identity}" status="pending">Step 3 of 10</voice-result>
Replace both counts with verified numbers of steps completed and total steps. Report only genuine milestones below the total. Continue the original work. Never invent counts, start extra work or delay completion to send updates. Keep the original ID for the eventual terminal result in a final reply.
The pending wrapper is retained as transport state, never a final answer. An untyped wrapper is not accepted for this request. Keep this ID when the final specialist result arrives, even in a later continuation. Do not treat yielding or a nothing_pending response as completion. If sessions_send returns accepted/pending, keep the request pending and await the original specialist completion; do not invent success or declare the action failed. Never copy another request's ID. Do not send the result to a separate human channel. Do not repeat an action to recover a missing reply.
{clarification}'''


def submit_delegate(latest, transcript, shared_context, session_key=TARGET, *, state=DEFAULT_STATE,
                    identity=None, job_timeout=3600, read_only=False):
    return submit_request(prompt(latest, transcript, shared_context,
        read_only=read_only or session_key in READ_TARGETS), session_key, state=state,
        identity=identity, job_timeout=job_timeout, clarification=session_key == TARGET)


def submit_request(message, session_key=TARGET, *, state=DEFAULT_STATE, identity=None, job_timeout=3600, clarification=False):
    """Admit once, returning identity, without waiting for execution or speech.

    Callers persist identity before calling. If transport fails, inspect the same
    identity; do not retry. A missing ACK is not evidence admission failed.
    """
    if session_key not in ALLOWED_TARGETS: raise ValueError('Relay target is not an authorized prototype session')
    if not isinstance(message, str) or not message.strip(): raise ValueError('Relay message is empty')
    if not isinstance(job_timeout, (int, float)) or not 60 <= job_timeout <= MAX_JOB_SECONDS:
        raise ValueError('Job deadline must be between 60 and 86400 seconds')
    state, _ = prepare(state)
    identity = request_id(identity or str(uuid.uuid4()))
    created = time.time()
    contract = 3 if session_key in (frozenset((TARGET,)) | READ_TARGETS) else 1
    if (clarification and session_key == TARGET) or session_key in READ_TARGETS:
        contract = 5
    request = {'version': 2, 'resultContract': contract, 'id': identity, 'created': created, 'expires': created+job_timeout,
               'sessionKey': session_key, 'message': correlated_message(message, identity, contract=contract)}
    data = json.dumps(request).encode() + b'\n'
    if len(data) > MAX_BYTES: raise ValueError('Voice request exceeds relay limit')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5); client.connect(str(state/'relay.sock')); client.sendall(data)
        with client.makefile('rb') as reader: line = reader.readline(2048)
        ack = json.loads(line)
        if ack.get('accepted') != identity: raise RuntimeError('Voice relay admission unconfirmed')
    return identity


def get_result(identity, state=DEFAULT_STATE):
    _, spool = prepare(state); identity = request_id(identity)
    try: return json.loads((spool/(identity+'.result.json')).read_text())
    except FileNotFoundError: return None


def get_job_state(identity, state=DEFAULT_STATE):
    _, spool = prepare(state); identity = request_id(identity)
    result = get_result(identity, state)
    if result is not None: return result
    try: request = json.loads((spool/(identity+'.request.json')).read_text())
    except FileNotFoundError: return {'id': identity, 'status': 'unknown'}
    claimed = (spool/(identity+'.claimed.json')).exists()
    try: status = json.loads((spool/(identity+'.state.json')).read_text())
    except FileNotFoundError: status = {'status': 'uncertain' if claimed else 'queued'}
    if request['expires'] < time.time(): status = {**status, 'status': 'overdue', 'dispatched': claimed}
    return {**status, 'id': identity, 'created': request['created'], 'expires': request['expires'],
            'sessionKey': request['sessionKey'], 'resultContract': request.get('resultContract', 1)}


def save_state(identity, value, state=DEFAULT_STATE):
    """Transport observations only, never a final or permission to redispatch."""
    _, spool = prepare(state); identity = request_id(identity)
    if not (spool/(identity+'.claimed.json')).is_file(): raise ValueError('State has no claimed request')
    if value.get('status') not in ('dispatched', 'waiting', 'uncertain'):
        raise ValueError('Invalid nonterminal state')
    temporary = spool/(identity+'.state-'+str(uuid.uuid4())+'.tmp')
    write_once(temporary, {**value, 'id': identity, 'updated': time.time()})
    os.replace(temporary, spool/(identity+'.state.json')); sync_directory(spool)


def run_request(message, session_key=TARGET, *, state=DEFAULT_STATE, timeout=190, job_timeout=3600):
    """Compatibility blocking waiter. Its timeout NEVER terminates a durable job."""
    started = time.monotonic()
    identity = submit_request(message, session_key, state=state, job_timeout=job_timeout)
    while time.monotonic()-started < timeout:
        result = get_result(identity, state)
        if result is not None:
            if result.get('status') == 'completed' and isinstance(result.get('reply'), str) and result['reply'].strip():
                return result['reply'].strip(), int((time.monotonic()-started)*1000)
            raise RuntimeError(f"Henry relay outcome uncertain ({identity}): {result.get('error', 'no verified reply')}")
        time.sleep(.1)
    raise TimeoutError(f'Henry relay transport wait elapsed ({identity}); job remains pending, do not retry')


def admit(client, spool, output):
    client.settimeout(5)
    with client.makefile('rb') as reader:
        data = reader.readline(MAX_BYTES+1)
    if not data:  # Deployment health probe connects and closes without submitting a job.
        return
    if len(data) > MAX_BYTES or not data.endswith(b'\n'): raise ValueError('Invalid relay frame')
    request = json.loads(data); identity = request_id(request.get('id'))
    if request.get('sessionKey') not in ALLOWED_TARGETS or not isinstance(request.get('message'), str) or not request['message'].strip():
        raise ValueError('Invalid relay target or message')
    if not isinstance(request.get('expires'), (float,int)) or not 0 < request['expires']-time.time() <= MAX_JOB_SECONDS:
        raise ValueError('Expired or excessive job deadline')
    if request.get('version') != 2: raise ValueError('Durable relay requires protocol version 2')
    write_once(spool/(identity+'.request.json'), request)
    client.sendall(json.dumps({'accepted': identity}).encode()+b'\n')
    print(identity, file=output, flush=True)


def serve(state=DEFAULT_STATE):
    state, spool = prepare(state)
    with open(state/'relay.lock', 'a') as lock:
        os.chmod(lock.name,0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path=state/'relay.sock'
        if path.exists():
            if not stat.S_ISSOCK(path.lstat().st_mode): raise RuntimeError('Relay socket path occupied by a non-socket')
            path.unlink()
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as server:
            server.bind(str(path));path.chmod(0o600);server.listen(8);server.settimeout(1)
            next_recovery = 0.0; recovery_cursor = 0
            try:
                while True:
                    if time.monotonic() >= next_recovery:
                        recoverable = recovery_ids(state)
                        if recoverable:
                            recovery_cursor %= len(recoverable)
                            ordered = recoverable[recovery_cursor:]+recoverable[:recovery_cursor]
                            for identity in ordered[:8]: print(identity, file=sys.stdout, flush=True)
                            recovery_cursor += min(8, len(recoverable))
                        next_recovery = time.monotonic()+RECOVERY_INTERVAL
                    try: client,_=server.accept()
                    except socket.timeout: continue
                    with client:
                        try: admit(client,spool,sys.stdout)
                        except Exception as error:
                            # Stream match filters this diagnostic; never include request contents.
                            print('relay_error:'+type(error).__name__,file=sys.stderr,flush=True)
            finally:
                path.unlink(missing_ok=True)


def recovery_ids(state=DEFAULT_STATE):
    """Recover only v2 jobs. Legacy uncertain actions are never resurrected.

    Stream events are merely invitations to inspect. The claim is the one-time
    execution gate. Claimed requests remain recoverable beyond their deadline;
    expiry changes status to overdue, not failure/completion.
    """
    _, spool = prepare(state); pending = []
    for path in spool.glob('*.request.json'):
        try:
            request = json.loads(path.read_text()); identity = request_id(request['id'])
            if request.get('version') != 2 or (spool/(identity+'.result.json')).exists(): continue
            if request['expires'] < time.time() and not (spool/(identity+'.claimed.json')).exists(): continue
            pending.append((request['created'], identity))
        except (ValueError, KeyError, FileNotFoundError): continue
    return [identity for _, identity in sorted(pending)]


def read_request(identity, state=DEFAULT_STATE):
    _, spool = prepare(state); identity = request_id(identity)
    request = json.loads((spool/(identity+'.request.json')).read_text())
    if (spool/(identity+'.result.json')).exists(): return {'claimed': False, 'recoverable': False, 'reason': 'completed', 'id': identity}
    if (spool/(identity+'.claimed.json')).exists():
        return {**request, 'claimed': False, 'recoverable': request.get('version') == 2,
                'reason': 'already_claimed', 'state': get_job_state(identity, state)}
    if request['expires'] <= time.time(): return {'claimed': False, 'recoverable': False, 'reason': 'expired', 'id': identity}
    try: write_once(spool/(identity+'.claimed.json'), {'at': time.time()})
    except FileExistsError:
        return {**request, 'claimed': False, 'recoverable': request.get('version') == 2, 'reason': 'already_claimed'}
    return {'claimed': True, **request}


def pending_requests(after, state=DEFAULT_STATE, *, limit=8):
    """Only discover new admissions from this live payload's bounded window.

    Does not claim, replay old source events, or dispatch anything. The regular
    exclusive read_request claim remains the sole dispatch admission gate.
    """
    if not isinstance(after,(float,int)) or not 0 < after <= time.time()+1:
        raise ValueError('Invalid live admission boundary')
    _,spool=prepare(state)
    pending=[]
    for path in spool.glob('*.request.json'):
        identity=path.name.removesuffix('.request.json')
        if (spool/(identity+'.claimed.json')).exists(): continue
        try: request=json.loads(path.read_text())
        except (json.JSONDecodeError,FileNotFoundError): continue # admission still publishing
        if request.get('created',0) >= after and request.get('expires',0) > time.time():
            request_id(identity)
            pending.append((request['created'],identity))
    return [identity for _,identity in sorted(pending)[:limit]]


def save_result(identity,result,state=DEFAULT_STATE):
    _,spool=prepare(state);identity=request_id(identity)
    if not (spool/(identity+'.claimed.json')).is_file(): raise ValueError('Result has no claimed request')
    if result.get('status') not in ('completed','failed','needs_clarification','uncertain'): raise ValueError('Invalid relay outcome')
    if result['status'] in ('completed','failed','needs_clarification') and not (isinstance(result.get('reply'),str) and result['reply'].strip()):
        raise ValueError('Completed result requires a reply')
    temporary=spool/(identity+'.result-'+str(uuid.uuid4())+'.tmp')
    write_once(temporary,{**result,'id':identity,'finished':time.time()})
    try:
        os.link(temporary,spool/(identity+'.result.json')); sync_directory(spool)
    finally: temporary.unlink(missing_ok=True)


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--state',type=Path,default=DEFAULT_STATE)
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('serve')
    read=sub.add_parser('read');read.add_argument('id')
    pending=sub.add_parser('pending');pending.add_argument('after',type=float)
    result=sub.add_parser('result');result.add_argument('id');result.add_argument('base64')
    status=sub.add_parser('state');status.add_argument('id');status.add_argument('base64')
    completion=sub.add_parser('completion');completion.add_argument('id');completion.add_argument('base64')
    args=parser.parse_args()
    if args.command=='serve':serve(args.state)
    elif args.command=='read':print(json.dumps(read_request(args.id,args.state)))
    elif args.command=='pending':print(json.dumps({'ids':pending_requests(args.after,args.state)}))
    else:
        decoded=base64.b64decode(args.base64,validate=True)
        if len(decoded)>MAX_BYTES:raise ValueError('Result exceeds limit')
        if args.command=='completion':
            import completion_recovery
            print(json.dumps(completion_recovery.save_receipt(args.id,json.loads(decoded),args.state)))
            return
        try:
            (save_state if args.command=='state' else save_result)(args.id,json.loads(decoded),args.state)
            print(json.dumps({'stored':args.id}))
        except FileExistsError:
            print(json.dumps({'stored':False,'reason':'immutable_result_exists','id':args.id}))


if __name__=='__main__': main()
