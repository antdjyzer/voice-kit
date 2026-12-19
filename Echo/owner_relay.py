#!/usr/bin/env python3
"""Owner-authorized Office voice client, run by launchd, never by an agent tool.

Owner explicitly authorized owner authority for this private voice ingress.
Uses the supported authenticated Gateway operator RPC via its client SDK.
It does not relabel inter-agent messages or change OpenClaw authorization code.
The existing fsynced IPC/claims/results preserve admission and recovery semantics.
"""
from __future__ import annotations
import argparse, asyncio, contextlib, fcntl, hashlib, json, os, re, signal, sys, time
from pathlib import Path
from functools import partial
import relay
import completion_recovery

NODE = '/opt/homebrew/bin/node'
TARGETS = frozenset((relay.TARGET,)) | relay.READ_TARGETS
CONTINUATION_GUIDANCE = '''
[Private owner voice client continuation policy]
Long work may outlast the live conversation. Use supported asynchronous work and
same-session scheduled continuations when needed; never sleep/poll as a timer.
For an automation, explicitly set payload.toolsAllow to the smallest finite list
of currently visible canonical capabilities needed by that continuation. Do not
inherit a default/* tool surface: this runtime cannot capture every deferred MCP
tool. A time-only continuation needs only ["exec"]. Use the correct capability
names for other work, and respect any rejection. Keep delivery.mode="none" and
the original voice-result ID: the durable voice relay owns result delivery.
Scheduling/admission is not task completion. Return the final wrapper only with
the verified result or actual failure. Existing confirmations still apply.
'''


def owner_process_guard():
    # Never turn an agent's denied tool call into an operator CLI call.
    # Do not strip this marker: only the independent launchd service may run.
    if os.environ.get('OPENCLAW_SHELL'):
        raise RuntimeError('Owner voice ingress must run independently of agent shell tools')


async def rpc(method, params, *, staging=False):
    owner_process_guard()
    proc = await asyncio.create_subprocess_exec(
        NODE, str(Path(__file__).with_name('owner_gateway.mjs')), *(['--staging'] if staging else []),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(json.dumps({'method': method, 'params': params}).encode()), 30)
    except BaseException:
        with contextlib.suppress(ProcessLookupError): proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        # Do not log a CLI diagnostic that might echo the private request.
        raise RuntimeError(f'Gateway {method} failed (exit {proc.returncode})')
    return json.loads(stdout)


def provisional_reply(text):
    """Reject explicit nonterminal claims even if the model labels them final.

    This is deliberately a conservative language guard, not device verification.
    It covers the observed pending-handoff failure; arbitrary false success must
    still be prevented by the worker's source/tool verification.
    """
    text = text.lower().replace('’', "'")
    missing_confirmation = (
        r"\b(?:do not|don't|does not|doesn't) (?:yet )?have (?:the )?confirmation\b",
        r"\b(?:not|haven't|hasn't|have not|has not) yet (?:been )?(?:confirmed|verified|completed|finished|received)\b",
    )
    handoff = re.search(r"\b(?:sent|forwarded|handed off|queued|delegated|accepted)\b", text)
    patterns = (
        r"\b(?:still waiting|awaiting) (?:for |on )?(?:\w+\s+){0,4}(?:confirmation|result|response|reply|completion)\b",
        r"\b(?:confirmation|result|response|reply|completion) (?:is |remains )?(?:still )?pending\b",
        r"\b(?:sent|forwarded|handed off|queued|accepted)\b[^.!?]{0,160}\b(?:not confirmed|unconfirmed|no confirmation|without confirmation)\b",
    )
    return bool((handoff and any(re.search(pattern, text) for pattern in missing_confirmation)) or
                any(re.search(pattern, text) for pattern in patterns))


def result_observation(history, identity, *, contract=1):
    relay.request_id(identity)
    wrapper = re.compile(r'<voice-result id="' + re.escape(identity) +
                         r'"(?: status="(completed|failed|pending|needs_clarification)")?>(.*?)</voice-result>', re.S)
    messages = history.get('messages', [])
    for index in reversed(range(len(messages))):
        message = messages[index]
        if message.get('role') != 'assistant': continue
        channel = message.get('channel')
        if channel not in (None, 'final', 'commentary'): continue
        if message.get('provenance', {}).get('kind') == 'inter_session': continue
        if message.get('tool_calls') or message.get('stopReason') in ('toolUse', 'tool_calls'): continue
        content = message.get('content', '')
        if isinstance(content, list):
            if any(x.get('type') in ('toolCall', 'tool_use', 'tool_result') for x in content): continue
            content = '\n'.join(x.get('text', '') for x in content if x.get('type') == 'text')
        if not isinstance(content, str): continue
        text = content.strip()
        match = wrapper.fullmatch(text)
        if match is None: continue
        outcome, result = match.group(1), match.group(2).strip()
        if not result or '<voice-result' in result or '</voice-result>' in result: continue
        # Interim commentary can carry a milestone, never a terminal result.
        if channel == 'commentary' and (contract < 5 or outcome != 'pending'
                                        or not relay.STEP_REPORT.fullmatch(result)):
            continue
        order = {'timestamp': message.get('timestamp'),
                 'key': message_key(message), 'index': index}
        # Preserve a pending observation rather than selecting an older final
        # for the same ID. A wrong contract cannot seal immutable completion.
        if outcome == 'needs_clarification' and contract >= 4:
            return {'status': 'needs_clarification', 'reply': result, 'order': order}
        reason = ('unsupported_clarification' if outcome == 'needs_clarification' else
                  'missing_terminal_status' if contract >= 3 and outcome is None else
                  'explicit_pending' if outcome == 'pending' else
                  'provisional_reply' if relay.STEP_REPORT.fullmatch(result) or provisional_reply(result) else None)
        if reason:
            return {'status': 'waiting', 'reply': result, 'reason': reason, 'order': order}
        return {'status': 'completed', 'reply': result, 'outcome': outcome or 'legacy', 'order': order}
    return None


def pre_execution_clarification(history, observation, request):
    """Require the original owner turn and no intervening tool or agent work.

    A missing/truncated page cannot establish this; keep the existing guard.
    """
    index = observation['order']['index']
    if index == 0 or not request.get('message'):
        return False
    previous = history['messages'][index - 1]
    if previous.get('role') != 'user':
        return False
    final = history['messages'][index]
    # Gateway-owned envelope fields survive transcript display truncation.
    # Require consecutive *source* records, not just adjacent visible rows:
    # a tool event may have been omitted from a projected history page.
    if '__openclaw' in previous or '__openclaw' in final:
        start = previous.get('__openclaw') or {}
        end = final.get('__openclaw') or {}
        first = start.get('transcriptPosition') or {}
        last = end.get('transcriptPosition') or {}
        identity = request['id']
        return (
            start.get('senderIsOwner') is True
            and start.get('idempotencyKey') == identity + ':user'
            and start.get('runId') == end.get('runId') == identity
            and end.get('runTerminal') is True
            and not end.get('truncated')
            and bool(first.get('source'))
            and first['source'] == last.get('source')
            and type(first.get('rawSeq')) is int
            and last.get('rawSeq') == first['rawSeq'] + 1
        )
    # Older history providers without Gateway envelopes: preserve the
    # existing full-message proof, never accept an abbreviated text prefix.
    content = previous.get('content')
    if isinstance(content, list) and all(
        isinstance(block, dict) and block.get('type') == 'text' for block in content
    ):
        content = ''.join(block.get('text', '') for block in content)
    return previous.get('role') == 'user' and isinstance(content, str) and (
        content == request['message'] or content.startswith(
            request['message'] + CONTINUATION_GUIDANCE
        )
    )


def final_reply(history, identity, *, contract=1):
    observation = result_observation(history, identity, contract=contract)
    return observation['reply'] if observation and observation['status'] == 'completed' else None


def message_key(message):
    return hashlib.sha256(json.dumps({'role': message.get('role'), 'content': message.get('content'),
                                     'timestamp': message.get('timestamp'), 'id': message.get('id')},
                                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def after_pending(observation, pending, history):
    """A later page/poll is not evidence that its message is newer.

    Source timestamps survive pagination and restart. Without usable timestamps,
    require both messages in the same ordered history page; otherwise fail closed.
    """
    if not pending: return True
    order = observation['order']
    if order['key'] == pending.get('key'): return False
    current, previous = order.get('timestamp'), pending.get('timestamp')
    if type(current) in (int, float) and type(previous) in (int, float):
        return current > previous
    for index, message in enumerate(history.get('messages', [])):
        if message_key(message) == pending.get('key'):
            return order['index'] > index
    return False


class OwnerRelay:
    def __init__(self, state=relay.DEFAULT_STATE, gateway_rpc=None, *, staging=False):
        self.state = Path(state)
        self.staging = staging
        self.rpc = gateway_rpc or partial(rpc, staging=staging)
        self.offsets = {}
        self.errors = {}
        self.recovery = completion_recovery.Recovery(self.state, self.rpc, self.diagnostic)

    def session_key(self, worker):
        # The IPC worker is a logical lane. Both send and history must use
        # the same environment-specific Gateway conversation.
        if worker not in TARGETS:
            raise ValueError('Invalid voice worker')
        return worker.replace(relay.TARGET, relay.TARGET + '-staging', 1) if self.staging else worker

    def diagnostic(self, event, **fields):
        # IDs and exception classes only; no requests, replies or credentials.
        print(json.dumps({'at': time.time(), 'event': event, **fields}), flush=True)

    async def admit(self, identity):
        request = relay.read_request(identity, self.state)
        if not request.get('claimed'): return
        if (request.get('sessionKey') not in TARGETS
                or (self.staging and request.get('resultContract') != 5)):
            relay.save_state(identity, {'status': 'uncertain', 'error': 'Target not authorized for owner voice ingress'}, self.state)
            return
        # Claim is durable BEFORE the single admission attempt. Even if this
        # process dies or the ACK is lost, recovery only observes; never resends.
        try:
            result = await self.rpc('chat.send', {
                'agentId': 'codex', 'sessionKey': self.session_key(request['sessionKey']),
                'message': request['message'] + CONTINUATION_GUIDANCE + (completion_recovery.callback_guidance(identity, request['sessionKey'], self.state)
                    if request.get('resultContract', 1) < 5 else
                    '\nCollect any specialist result in this request and publish the verified terminal wrapper. Recovery only reads recorded results.'), 'idempotencyKey': identity,
                'timeoutMs': max(60000, min(86400000, int((request['expires'] - request['created']) * 1000))),
                'suppressCommandInterpretation': True,
                'deliver': False,
            })
            status = {'status': 'waiting' if result.get('status') in ('started', 'accepted', 'queued', 'ok') else 'uncertain',
                      'runId': result.get('runId'), 'gatewayStatus': result.get('status'),
                      'ingress': 'authenticated-owner-client'}
        except Exception as error:
            status = {'status': 'uncertain', 'error': type(error).__name__,
                      'ingress': 'authenticated-owner-client'}
        relay.save_state(identity, status, self.state)
        self.diagnostic('owner_admission', id=identity, status=status['status'], runId=status.get('runId'))

    async def observe(self, session, identities):
        session = self.session_key(session)
        try:
            history = await self.rpc('chat.history', {'sessionKey': session, 'limit': 100, 'maxBytes': 1000000})
            observed = await self.match(history, identities)
            remaining = [identity for identity in identities if identity not in observed and
                         relay.get_result(identity, self.state) is None]
            # Walk older pages too: a delayed correlated final may be outside
            # the recent tail. No raw transcript database access at runtime.
            if remaining and history.get('hasMore'):
                offset = self.offsets.get(session, 100)
                older = await self.rpc('chat.history', {'sessionKey': session, 'limit': 100, 'offset': offset, 'maxBytes': 1000000})
                await self.match(older, remaining)
                self.offsets[session] = offset + 100 if older.get('hasMore') else 100
            self.errors.pop(session, None)
        except Exception as error:
            if time.monotonic() - self.errors.get(session, 0) > 60:
                self.diagnostic('observation_pending', session=session, error=type(error).__name__)
                self.errors[session] = time.monotonic()

    async def match(self, history, identities):
        observed = set()
        for identity in identities:
            status = relay.get_job_state(identity, self.state)
            observation = result_observation(history, identity, contract=status.get('resultContract', 1))
            if observation is None: continue
            observed.add(identity)
            if not after_pending(observation, status.get('pendingOrder'), history): continue
            if observation['status'] == 'needs_clarification':
                request = relay.read_request(identity, self.state)
                if not status.get('pendingOrder') and pre_execution_clarification(
                    history, observation, request
                ) and not (self.state / 'relay-spool' / (identity + '.completion.json')).exists():
                    try:
                        relay.save_result(identity, {
                            'status': 'needs_clarification',
                            'reply': observation['reply'],
                            'runId': status.get('runId'),
                        }, self.state)
                        self.diagnostic('owner_needs_clarification', id=identity)
                    except FileExistsError:
                        pass
                else:
                    self.diagnostic('owner_clarification_unproven', id=identity)
                continue
            if observation['status'] == 'waiting':
                # Retain progress across restarts without publishing a result,
                # releasing the action lane or resending the original command.
                if status.get('pendingOrder') != observation['order']:
                    relay.save_state(identity, {'status': 'waiting', 'runId': status.get('runId'),
                        'ingress': status.get('ingress'), 'pendingReply': observation['reply'],
                        'pendingReason': observation['reason'], 'pendingOrder': observation['order']}, self.state)
                    self.diagnostic('owner_pending_result', id=identity, reason=observation['reason'])
                continue
            try:
                relay.save_result(identity, {'status': 'failed' if observation['outcome'] == 'failed' else 'completed', 'reply': observation['reply'],
                                  'outcome': observation['outcome'],
                                  'runId': status.get('runId')}, self.state)
                self.diagnostic('owner_result', id=identity)
            except FileExistsError: pass
        return observed

    async def cycle(self):
        identities = relay.recovery_ids(self.state)
        # Bound subprocess count. Existing adapter lanes serialize actions and
        # permit three independent read workers.
        for start in range(0, len(identities), 4):
            await asyncio.gather(*(self.admit(i) for i in identities[start:start+4]))
        groups = {}
        for identity in identities:
            status = relay.get_job_state(identity, self.state)
            if status.get('sessionKey') in TARGETS and status.get('status') not in ('completed', 'queued'):
                groups.setdefault(status['sessionKey'], []).append(identity)
        await asyncio.gather(*(self.observe(session, ids) for session, ids in groups.items()))
        for identity in identities:
            status = relay.get_job_state(identity, self.state)
            if self.staging or status.get('resultContract', 1) >= 5:
                # Observation above is chat.history only. Never wake an executor
                # to ask whether an earlier action finished.
                continue
            if status.get('sessionKey') in TARGETS and relay.get_result(identity, self.state) is None:
                try: await self.recovery.inspect(identity, status)
                except Exception as error:
                    self.diagnostic('completion_recovery_error', id=identity, error=type(error).__name__)


async def serve(*, staging=False):
    owner_process_guard()
    state, _ = relay.prepare(relay.DEFAULT_STATE.parent / 'Staging/Echo' if staging else relay.DEFAULT_STATE)
    with open(state / 'owner-relay.lock', 'a') as lock:
        os.chmod(lock.name, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # relay.serve owns its own exclusive IPC lock, so the old stream source
        # must be disabled before this service starts. Two cannot consume IPC.
        source = await asyncio.create_subprocess_exec(sys.executable, str(Path(__file__).with_name('relay.py')),
                     '--state', str(state), 'serve', stdout=asyncio.subprocess.PIPE,
                     stderr=asyncio.subprocess.DEVNULL)
        wake = asyncio.Event()
        async def source_events():
            while await source.stdout.readline(): wake.set()
            raise RuntimeError('Private voice IPC source stopped')
        reader = asyncio.create_task(source_events())
        worker = OwnerRelay(state, staging=staging)
        loop = asyncio.get_running_loop()
        main_task = asyncio.current_task()
        for sig in (signal.SIGTERM, signal.SIGINT): loop.add_signal_handler(sig, main_task.cancel)
        worker.diagnostic('owner_relay_started')
        try:
            while True:
                if reader.done(): await reader
                await worker.cycle()
                try: await asyncio.wait_for(wake.wait(), 3)
                except asyncio.TimeoutError: pass
                wake.clear()
        finally:
            reader.cancel()
            with contextlib.suppress(ProcessLookupError): source.terminate()
            with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(source.wait(), 5)
            if source.returncode is None:
                source.kill(); await source.wait()
            await asyncio.gather(reader, return_exceptions=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--environment', choices=('live', 'staging'), default='live')
    args = parser.parse_args()
    try: asyncio.run(serve(staging=args.environment == 'staging'))
    except asyncio.CancelledError: pass
