#!/usr/bin/env python3
"""Private Office Echo PCM adapter to GPT Live; no changes to existing bridge."""
from __future__ import annotations
import argparse, asyncio, audioop, base64, contextlib, hashlib, hmac, json, os, re, secrets, sqlite3, subprocess, sys, time, uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from aiohttp import ClientSession, ClientTimeout, WSMsgType, web
from durable_jobs import DurableJobs, Ledger, speech_context

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / 'Shared'))
from fast_tools.runtime import build as build_fast_tools, answer as fast_answer
from fast_tools.core import context as fast_context
from calendar_today import prefetch as prefetch_calendar
from voice.family import CalendarSession
from voice import load_voice
from voice.access import Access, DATA

# Established Keychain item under the legacy service identifier.
OPENAI_KEY_SERVICE = 'ai.openclaw.jarvis-voice-key'
OPENAI_KEY_ACCOUNT = 'openai-api-key'
VOICE = load_voice('echo')
PROMPT = VOICE['live']['instructions']
RESPONSES_PROMPT = VOICE['responses']['instructions']
RESPONSES_TOOLS = VOICE['responses']['tools']
ALLOWED_TOOLS = frozenset(tool['name'] for tool in RESPONSES_TOOLS)

def live_clock_context(now=None):
    now=(now or datetime.now(ZoneInfo('Europe/London'))).astimezone(ZoneInfo('Europe/London'))
    return 'Live clock (silent context): '+now.strftime('%A %Y-%m-%d %H:%M %Z')+'; timezone Europe/London. Use this for current date/time questions; no Henry handoff is needed.'


WORKER = 'agent:codex:voice-echo-office'
READ_WORKERS = tuple(f'{WORKER}-read-{n}' for n in range(1, 4))
USER_TURN_GAP_MS = 1800
from voice_jobs import is_read_only_request

class Audit:
    def __init__(self, path, max_bytes=5*1024*1024, backups=4):
        self.path=path; self.max_bytes=max_bytes; self.backups=backups
        path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(path, 'a', buffering=1)
        os.chmod(path, 0o600)
    def write(self, event, **fields):
        line=json.dumps({'at':time.time(),'event':event,**fields})+'\n'
        if self.file.tell()+len(line.encode())>self.max_bytes:
            self.file.close()
            for i in range(self.backups-1,0,-1):
                old=self.path.with_name(self.path.name+f'.{i}')
                if old.exists():os.replace(old,self.path.with_name(self.path.name+f'.{i+1}'))
            os.replace(self.path,self.path.with_name(self.path.name+'.1'))
            self.file=open(self.path,'a',buffering=1);os.chmod(self.path,0o600)
        self.file.write(line)

def read_api_key():
    """Bound locked/unavailable Keychain access; never retain a hung child."""
    value=subprocess.check_output(['/usr/bin/security','find-generic-password','-w',
        '-s',OPENAI_KEY_SERVICE,'-a',OPENAI_KEY_ACCOUNT],
        text=True,stderr=subprocess.DEVNULL,timeout=10).strip()
    if not value:raise RuntimeError('OpenAI Keychain item is unavailable')
    return value

class Adapter(DurableJobs):
    def __init__(self, args):
        self.args=args; args.state.mkdir(parents=True,exist_ok=True); os.chmod(args.state,0o700)
        self.access = Access(getattr(args, 'access_dir', args.state / 'access'), getattr(args, 'environment', 'live'))
        self.audit=Audit(args.state/'events.jsonl'); self.ledger=Ledger(args.state/'delegations.sqlite3')
        self.token_file=args.state/'adapter.token'
        if not self.token_file.exists():
            fd=os.open(self.token_file,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(fd,'w') as f:f.write(secrets.token_urlsafe(32))
        self.token=self.token_file.read_text().strip(); os.chmod(self.token_file,0o600)
        self.active=None; self.admission_lock=asyncio.Lock(); self.action_lock=asyncio.Lock(); self.jobs=set()
        self.read_workers=asyncio.Queue()
        for worker in READ_WORKERS:self.read_workers.put_nowait(worker)
        self.init_jobs()
        self.fast_tools=build_fast_tools(ledger=self.ledger.path,metric=lambda **fields:self.audit.write('fast_tool',**fields))
    def identify(self, request):
        value = request.headers.get('Authorization', '')
        if value.startswith('Bearer '):
            return self.access.identify(value[7:], 'echo', self.token)
        return None
    async def health(self, request):
        return web.json_response({'service':'Jarvis Echo Adapter','ok':True,'model':VOICE['live']['model'],'delegation_mode':'responses','transport':'websocket-pcm','active':self.active is not None})
    async def endpoint(self,request):
        who = self.identify(request)
        if not who:raise web.HTTPUnauthorized()
        if request.headers.get('Origin'):raise web.HTTPForbidden(text='Device endpoint does not accept browser origins')
        async with self.admission_lock:
            if self.active is not None:raise web.HTTPConflict(text='Office Echo already connected')
            ws=web.WebSocketResponse(heartbeat=20,max_msg_size=262144);await ws.prepare(request)
            conn=Connection(self,ws,who); self.active=conn
        try: await conn.run()
        finally:
            await conn.close()
            if self.active is conn:self.active=None
        return ws
    async def delegate(self,conn,identity,latest,transcript,*,provider_id=True):
        if not conn.who.owner:
            raise PermissionError('Henry requires the owner profile')
        job_id=f'{conn.session_id}:{identity}';read_only=is_read_only_request(latest)
        if not self.ledger.begin(job_id,latest,session_id=conn.session_id,delegation_id=identity if provider_id is True else provider_id,transcript=transcript,read_only=read_only):return
        reply=fast_answer(getattr(self,'fast_tools',None),latest,'office')
        if reply is not None:
            self.ledger.finish(job_id,'completed',reply)
            return
        self.audit.write('delegation_started',session=conn.session_id,id=identity,job_id=job_id,latest=latest,lane='read' if read_only else 'action')
        await conn.emit({'type':'delegation','status':'queued','id':identity,'latest':latest})
        # The durable monitor owns execution independently of this socket.
    @contextlib.asynccontextmanager
    async def worker_lane(self,read_only):
        if read_only:
            worker=await self.read_workers.get()
            try:yield worker
            finally:self.read_workers.put_nowait(worker)
        else:
            async with self.action_lock:yield WORKER
    async def shutdown(self,app):
        await self.stop_jobs()
        if self.active:
            await self.active.close()
            await self.active.ws.close(code=1001,message=b"Adapter shutting down")
    async def cleanup(self,app):
        if self.active:await self.active.close()
        if self.jobs:await asyncio.gather(*self.jobs,return_exceptions=True)
        await self.finish_submissions()
        self.audit.file.close(); self.ledger.db.close()

class Connection:
    def __init__(self,app,ws,who):
        self.who = who
        self.calendar = CalendarSession()
        self.app=app;self.ws=ws;self.live=None;self.http=None;self.receiver=None;self.timer=None
        self.reported_progress = {}
        self.pending_progress = {}
        self.last_progress_at = -float('inf')
        self.ready=False;self.closing=False;self.muted=False;self.session_id=str(uuid.uuid4());self.started=time.monotonic();self.last_activity=self.started
        self.rate=16000;self.output_active=False;self.last_audio=0;self.audio_bytes=0;self.input_bytes=0;self.fragments=[];self.last_offset=-1
        self.request_lock=asyncio.Lock();self.context_lock=asyncio.Lock();self.admitted_ranges=[]
        self.responses_delegations={};self.responses_calls={};self.responses_continued=set();self.responses_result_ids=set()
        self.output_preroll=bytearray();self.output_silent_bytes=0;self.last_input_event=0.0;self.remainder=b'';self.closed_event=asyncio.Event();self.start_event=asyncio.Event()
    async def emit(self,event):
        if not self.ws.closed:
            with contextlib.suppress(ConnectionError,RuntimeError):await self.ws.send_json(event)
    async def send_live(self,event):
        # The inbound log has provider acknowledgements. Keep the outbound
        # half by ID as well, without audio frames, prompts or payload text.
        audio = event['type'] == 'session.input_audio.append'
        outcome = 'not_connected'
        try:
            if not self.live or self.live.closed:
                return False
            outcome = 'send_uncertain'
            await self.live.send_json(event)
            outcome = 'sent'
            return True
        finally:
            if not audio:
                self.app.audit.write('live_control_out', session=self.session_id,
                                     kind=event['type'], event_id=event.get('event_id'),
                                     delegation_id=event.get('delegation_id'),
                                     call_id=(event.get('item') or {}).get('call_id'), outcome=outcome)
    async def run(self):
        await self.emit({'type':'hello','protocol':1,'input_format':'s16le','channels':1,'sample_rate':16000})
        async for msg in self.ws:
            if msg.type==WSMsgType.BINARY:
                if not self.ready or self.muted:continue
                data=self.remainder+msg.data;self.remainder=data[len(data)//2*2:];data=data[:len(data)//2*2]
                if data:
                    self.input_bytes+=len(data)
                    await self.send_live({'type':'session.input_audio.append','audio':base64.b64encode(data).decode()})
            elif msg.type==WSMsgType.TEXT:
                try:
                    cmd=json.loads(msg.data);kind=cmd.get('type')
                    if kind=='start':await self.start(cmd)
                    elif kind=='stop':break
                    elif kind=='mute':
                        self.muted=bool(cmd.get('muted',True));await self.send_live({'type':'session.input_audio.mute' if self.muted else 'session.input_audio.unmute','event_id':str(uuid.uuid4())})
                    elif kind=='interrupt':
                        await self.flush('explicit_interrupt');await self.send_live({'type':'session.instructions.append','event_id':str(uuid.uuid4()),'delegation_id':None,'content':'Stop speaking now and listen to the speaker. Do not cancel any backend work merely because speech was interrupted.'})
                    elif kind=='ping':await self.emit({'type':'pong'})
                    else:await self.emit({'type':'error','message':'Unknown command'})
                except Exception as error:
                    await self.emit({'type':'error','message':'Voice adapter error; see private local diagnostic log'});self.app.audit.write('client_error',error=str(error)[:500]);break
            elif msg.type in (WSMsgType.ERROR,WSMsgType.CLOSE):break
    async def start(self,cmd):
        if self.live:raise ValueError('Session already started; reconnect to start another')
        self.rate=int(cmd.get('sample_rate',16000))
        if self.rate not in (16000,24000):raise ValueError('sample_rate must be 16000 or 24000')
        if getattr(self.app.args, "prefetch_calendar", False):
            prefetch_calendar(self.who.tools)
        key=await asyncio.to_thread(read_api_key)
        self.http=ClientSession(timeout=ClientTimeout(total=None,sock_connect=20))
        self.live=await asyncio.wait_for(self.http.ws_connect('wss://api.openai.com/v1/live/sessions',headers={'Authorization':'Bearer '+key,'OpenAI-Safety-Identifier':'jarvis-echo-office'},heartbeat=20,max_msg_size=4*1024*1024),timeout=30)
        self.receiver=asyncio.create_task(self.receive())
        self.timer=asyncio.create_task(self.watchdog())
        config = self.app.access.session(self.who, 'echo')
        # The startup instructions already supply this minute to GPT Live.
        self.clock_stamp = live_clock_context()
        parts = [config['live']['instructions'], self.clock_stamp]
        # Job status and outstanding results have separate delivery paths.
        # Historical replies can contain relative dates from earlier sessions.
        if self.who.owner and self.app.fast_tools:
            parts.append(fast_context(self.app.fast_tools, 'office'))
        session = {'model': config['live']['model'], 'instructions': '\n'.join(parts),
                   'audio': {'format': {'type':'audio/pcm','rate': self.rate},
                             'output': {'voice': self.app.args.voice}}}
        if config['responses']['tools']:
            session['delegation'] = {'type': 'responses', 'responses': config['responses']}
        await self.send_live({'type':'session.start','event_id':'start-'+self.session_id,'session':session})
        await asyncio.wait_for(self.start_event.wait(),25)
        if not self.ready:raise RuntimeError('GPT Live did not start')
    async def flush(self,reason):
        self.output_active=False;self.output_preroll.clear();self.output_silent_bytes=0;await self.emit({'type':'speaker_flush','reason':reason});self.app.audit.write('speaker_flush',reason=reason,session=self.session_id)
    def snapshot(self,lower,upper):
        through=[f for f in self.fragments if upper is None or f.get('start_ms') is None or f['start_ms']<=upper+750]
        selected=[f for f in through if f['role']=='You' and f.get('end_ms') is not None and f['end_ms']>lower and (upper is None or f['end_ms']<=upper+750)]
        text='';role=''
        for f in through:
            if f['role']!=role:text+=('\n' if text else '')+f['role']+': ';role=f['role']
            text+=f['delta']
        # Delegation offsets are not turn boundaries: a status question can be
        # answered locally between two delegated requests. Select the newest
        # user turn, leaving earlier turns in context only. A pause alone is
        # insufficient: dropping the first half of an interrupted action could
        # change its meaning. Require an intervening Henry response as well.
        # No fallback to old text: a delegation with no new transcript must not
        # accidentally repeat an already-issued action.
        current=[]
        for fragment in selected:
            if current and fragment.get('start_ms') is not None and current[-1].get('end_ms') is not None:
                previous_end=current[-1]['end_ms'];next_start=fragment['start_ms']
                answered=any(f['role']=='Henry' and f.get('start_ms') is not None and previous_end<=f['start_ms']<next_start for f in through)
                if next_start-previous_end>USER_TURN_GAP_MS and answered:current=[]
            current.append(fragment)
        latest=''.join(f['delta'] for f in current).strip()
        return latest,text[-12000:]
    def request_span(self,lower,upper):
        selected=[f for f in self.fragments if f['role']=='You' and f.get('end_ms') is not None and f['end_ms']>lower and (upper is None or f['end_ms']<=upper+750)]
        latest,context=self.snapshot(lower,upper)
        # snapshot selects the most recent answered turn; find its exact suffix.
        suffix='';start=None;end=None
        for f in reversed(selected):
            suffix=f['delta']+suffix;start=f.get('start_ms');end=end or f['end_ms']
            if suffix.strip()==latest:break
        return latest,context,start,end
    def admitted(self,start,end):
        if start is None or end is None:return None
        return next((r for r in self.admitted_ranges if start<r['end'] and end>r['start']),None)
    async def admission_context(self,*,only_changed=False):
        if not self.who.owner:return
        async with self.context_lock:
            fingerprint=self.app.state_fingerprint(self.app.voice_state_rows())
            if only_changed and fingerprint==getattr(self,'backend_state_fingerprint',None):return
            await self._admission_context()
    async def _admission_context(self):
        rows=self.app.voice_state_rows()
        # Content is application-authored; request text stays in transcript, not
        # an instruction. This update never treats submission as execution.
        pending=[r for r in rows if r['status'] not in ('completed','failed','needs_clarification')]
        # Keep the status summary bounded. Step reports use their own single append.
        facts = '; '.join(f"job {i}: {r['status']}" for i, r in enumerate(pending[:8], 1)) or 'none'
        if len(pending) > 8:
            facts += f"; {len(pending)-8} more outstanding"
        ready=sum(r['status'] in ('completed','failed','needs_clarification') for r in rows)
        sent=await self.send_live({'type':'session.thinking.append','event_id':'admission-'+str(uuid.uuid4()),'delegation_id':None,
            'content':f"Persisted backend state: {len(pending)} outstanding job(s). {facts}. "
                      f"{ready} completed result(s) retained for delivery. Queued work has not started. "
                      "Submission and uncertain status do not confirm execution. Waiting or dispatched work "
                      "is awaiting a result. Admitted work continues automatically."})
        if sent:self.backend_state_fingerprint=self.app.state_fingerprint(rows)

    async def send_progress(self, job_id, progress, speak):
        # Responses mode accepts only null delegation IDs on Live context events.
        kind = 'session.commentary.append' if speak else 'session.thinking.append'
        event_id = 'progress-' + str(uuid.uuid4())
        self.pending_progress[event_id] = kind + 'ed'
        content = f"Step {progress['done']} of {progress['total']} is done. Still working."
        try:
            sent = await self.send_live({'type': kind, 'event_id': event_id,
                                         'delegation_id': None, 'content': content})
            if not sent:
                self.pending_progress.pop(event_id, None)
        except Exception as error:
            # Uncertain send. Keep the ID for a possible late reply, never resend.
            self.app.audit.write('progress_unconfirmed', job_id=job_id, error=type(error).__name__)

    def progress_event(self, event):
        kind = event.get('type')
        if kind not in ('session.thinking.appended', 'session.commentary.appended', 'error'):
            return False
        event_id = event.get('client_event_id') or (event.get('error') or {}).get('client_event_id')
        if event_id not in self.pending_progress or kind not in ('error', self.pending_progress[event_id]):
            return False
        del self.pending_progress[event_id]
        # Context injection is not proof the speaker played any audio.
        self.app.audit.write('progress_rejected' if kind == 'error' else 'progress_context_accepted',
                             session=self.session_id, event_id=event_id)
        return True

    async def refresh_clock(self):
        # Quiet context only. This path must never admit work or synthesize a reply.
        stamp=live_clock_context()
        if stamp==getattr(self,'clock_stamp',None) or not self.ready:return
        # A background clock tick can land in the middle of the handoff.
        # Recompute the current minute on the next quiet watchdog tick.
        if self.output_active or time.monotonic() - self.last_activity < USER_TURN_GAP_MS / 1000:
            return
        content=stamp
        if self.who.owner and getattr(self.app,'fast_tools',None):content+='\n'+fast_context(self.app.fast_tools,'office')
        sent=await self.send_live({'type':'session.thinking.append',
            'event_id':'clock-'+str(uuid.uuid4()),'delegation_id':None,'content':content})
        if sent:self.clock_stamp=stamp
    async def responses_tool(self,delegation_id,item):
        call_id=item['call_id'];name=item['name']
        if name not in self.who.tools:
            return {'status':'unavailable','message':'This tool is disabled.'}
        try:
            arguments=json.loads(item.get('arguments','{}'))
            if name == 'family_calendar':
                return await asyncio.to_thread(self.calendar.query, arguments, self.who.tools)
            if arguments!={}:raise ValueError('Unexpected tool arguments')
            if name!='ask_henry':raise ValueError('Unknown function')
            async with self.request_lock:
                return await self.ask_henry(delegation_id,call_id)
        except Exception as error:
            self.app.audit.write('responses_tool_error',session=self.session_id,tool=name,call_id=call_id,error=type(error).__name__)
            return {'status':'unavailable','message':'The tool could not complete. Explain that it is unavailable. Never retry an uncertain action.'}
    async def ask_henry(self,delegation_id,call_id):
        if not self.who.owner:raise PermissionError('Owner only')
        bounds=self.responses_delegations.get(delegation_id)
        if not bounds:raise ValueError('Unknown delegation')
        latest,transcript,start,end=self.request_span(bounds['lower'],bounds['upper'])
        if not latest:return {'status':'needs_clarification','message':'Please ask Owner to repeat the request.'}
        existing=self.admitted(start,end)
        if existing:
            row=self.app.ledger.get(existing['job_id'])
            return {'status':'pending' if row['status'] not in ('completed','failed','needs_clarification') else 'pending_delivery','job_id':row['id']}
        await self.app.delegate(self,call_id,latest,transcript,provider_id=call_id)
        job_id=f'{self.session_id}:{call_id}'
        row=self.app.ledger.get(job_id)
        if not row:raise RuntimeError('Request was not admitted')
        self.admitted_ranges.append({'start':start,'end':end,'job_id':job_id})
        await self.admission_context()
        if row['status'] in ('completed','failed','needs_clarification'):
            return {'status':'pending_delivery','job_id':job_id}
        return {'status':'pending','job_id':job_id}
    async def complete_responses_calls(self,delegation_id,calls):
        # All outputs for one backend response must be present before resume.
        for item in calls:
            call_id=item['call_id']
            if call_id in self.responses_result_ids:continue
            result=await self.responses_tool(delegation_id,item)
            self.app.audit.write('responses_tool_result',session=self.session_id,
                                 delegation_id=delegation_id,call_id=call_id,
                                 tool=item['name'],status=result.get('status'),
                                 source=result.get('source'),cache_hit=result.get('cache_hit'),
                                 elapsed_ms=result.get('elapsed_ms'))
            sent=await self.send_live({'type':'response.item.create','event_id':'tool-'+str(uuid.uuid4()),'item':{'type':'function_call_output','call_id':call_id,'output':json.dumps(result,separators=(',',':'))}})
            if not sent:return
            self.responses_result_ids.add(call_id)
        await self.send_live({'type':'response.create','event_id':'continue-'+str(uuid.uuid4())})
    async def handle_responses_event(self,event):
        delegation_id=event.get('delegation_id');nested=event.get('event') or {}
        if not isinstance(delegation_id,str) or not isinstance(nested,dict):return
        kind=nested.get('type')
        if kind=='response.created':
            response_id=(nested.get('response') or {}).get('id')
            state=self.responses_delegations.get(delegation_id)
            if state:
                state['response_id']=response_id or state.get('response_id')
                self.responses_calls[delegation_id]=[]
        elif kind=='response.output_item.done':
            item=nested.get('item') or {}
            if item.get('type')=='function_call' and all(isinstance(item.get(k),str) for k in ('call_id','name','arguments')):
                calls=self.responses_calls.setdefault(delegation_id,[])
                if not any(call['call_id']==item['call_id'] for call in calls):calls.append(item)
        elif kind=='response.completed':
            state=self.responses_delegations.get(delegation_id) or {}
            response_id=(nested.get('response') or {}).get('id') or state.get('response_id')
            calls=self.responses_calls.get(delegation_id,[])
            continuation_key=response_id or tuple(call['call_id'] for call in calls)
            if calls and continuation_key not in self.responses_continued:
                self.responses_continued.add(continuation_key)
                task=asyncio.create_task(self.complete_responses_calls(delegation_id,list(calls)))
                self.app.jobs.add(task);task.add_done_callback(self.app.jobs.discard)
    async def on_delegation_created(self,identity,lower,upper,response_id):
        if identity:
            self.responses_delegations[identity]={'lower':lower,'upper':upper,'response_id':response_id}
    async def receive(self):
        try:
            async for message in self.live:
                if message.type!=WSMsgType.TEXT:continue
                event=json.loads(message.data);kind=event.get('type','')
                if self.who.owner:
                    if self.progress_event(event):
                        continue
                    self.app.provider_delivery_event(event)
                if kind=='session.output_audio.delta':
                    data=base64.b64decode(event.get('delta',''),validate=True);self.audio_bytes+=len(data);self.last_audio=time.monotonic()
                    voiced=bool(data) and audioop.rms(data,2)>60
                    if not self.output_active:
                        self.output_preroll.extend(data)
                        if not voiced:
                            self.output_preroll=self.output_preroll[-int(self.rate*2*.16):];continue
                        self.output_active=True;self.output_silent_bytes=0
                        await self.emit({'type':'speaker_start','sample_rate':self.rate,'channels':1,'format':'s16le'})
                        data=bytes(self.output_preroll);self.output_preroll.clear()
                    self.output_silent_bytes=0 if voiced else self.output_silent_bytes+len(data)
                    if not self.ws.closed:await self.ws.send_bytes(data)
                    if self.output_silent_bytes>self.rate*2*.6:
                        self.output_active=False
                        await self.emit({'type':'speaker_end','reason':'audio_silence','note':'Transport boundary, not complete-answer proof'})
                else:
                    if kind=='response.event':
                        nested=event.get('event') or {};item=nested.get('item') or {}
                        self.app.audit.write('live_event',session=self.session_id,kind=kind,nested_kind=nested.get('type'),delegation_id=event.get('delegation_id'),call_id=item.get('call_id'),tool=item.get('name'))
                    else:self.app.audit.write('live_event',session=self.session_id,data={k:v for k,v in event.items() if k not in ('session','client_secret','secret','token','audio')})
                    if kind=='session.started':
                        self.last_activity = time.monotonic()
                        self.ready=True;self.start_event.set();await self.emit({'type':'started','session_id':self.session_id,'sample_rate':self.rate})
                    elif kind in ('session.input_transcript.delta','session.output_transcript.delta'):
                        role='You' if 'input_' in kind else 'Henry';self.last_activity=time.monotonic()
                        self.fragments.append({'role':role,'delta':event.get('delta',''),'start_ms':event.get('start_ms'),'end_ms':event.get('end_ms',event.get('start_ms'))})
                        self.fragments=self.fragments[-1500:]
                        if role=='You':
                            self.last_input_event=time.monotonic()
                        await self.emit({'type':'transcript','role':role,'delta':event.get('delta','')})
                    elif kind=='session.delegation.created':
                        identity=event.get('delegation',{}).get('id');upper=event.get('offset_ms');lower=self.last_offset
                        if upper is not None:self.last_offset=max(self.last_offset,upper)
                        await self.on_delegation_created(identity,lower,upper,event.get('response_id'))
                    elif kind=='response.event':
                        await self.handle_responses_event(event)
                    elif kind=='error':
                        detail=event.get('error',{}).get('message','GPT Live error')
                        if 'history compaction is disabled' in detail.lower():
                            await self.emit({'type':'notice','message':'Long-session history compaction unavailable; recent conversation still works.'});continue
                        await self.emit({'type':'error','message':detail})
                        if not self.ready:self.start_event.set()
                    elif kind=='session.closed':
                        self.closed_event.set();self.ready=False;await self.emit({'type':'closed','reason':'provider_closed','usage':event.get('usage')});await self.ws.close();break
        except Exception as error:
            self.app.audit.write('receive_error',error=str(error)[:500]);await self.emit({'type':'error','message':'Voice adapter error; see private local diagnostic log'})
        finally:
            if not self.closing:
                self.ready=False;await self.ws.close()
    async def watchdog(self):
        while not self.closing:
            await asyncio.sleep(.2)
            now=time.monotonic()
            if self.output_active and now-self.last_audio>0.6:
                self.output_active=False;self.output_preroll.clear();self.output_silent_bytes=0;await self.emit({'type':'speaker_end','reason':'audio_gap','note':'Transport boundary, not complete-answer proof'})
            try:
                await self.refresh_clock()
            except Exception as error:self.app.audit.write('context_update_error',session=self.session_id,error=str(error)[:500])
            if now-self.started>self.app.args.max_session or (self.ready and now-self.last_activity>self.app.args.idle_seconds):
                await self.emit({'type':'closed','reason':'session_limit'});await self.ws.close();return
    async def close(self):
        if self.closing:return
        self.closing=True
        if self.timer:self.timer.cancel()
        if self.live and not self.live.closed:
            with contextlib.suppress(Exception):
                await self.send_live({'type':'session.close'})
                await asyncio.wait_for(self.closed_event.wait(),5)
            await self.live.close()
        if self.receiver and self.receiver is not asyncio.current_task():
            self.receiver.cancel()
            with contextlib.suppress(asyncio.CancelledError):await self.receiver
        if self.http:await self.http.close()
        await self.flush('session_closed')
        self.app.audit.write('session_summary',session=self.session_id,input_bytes=self.input_bytes,output_bytes=self.audio_bytes,duration_seconds=round(time.monotonic()-self.started,2),final_usage_confirmed=self.closed_event.is_set())
        self.ready=False


def create_app(args):
    adapter=Adapter(args);app=web.Application(client_max_size=262144);app['adapter']=adapter
    app.router.add_get('/health',adapter.health);app.router.add_get('/echo',adapter.endpoint)
    app.router.add_post('/notifications/claim',adapter.claim_notification);app.router.add_post('/notifications/ack',adapter.ack_notification)
    app.on_startup.append(adapter.startup);app.on_shutdown.append(adapter.shutdown);app.on_cleanup.append(adapter.cleanup)
    return app

def parse_args():
    p=argparse.ArgumentParser();p.add_argument('--host',default='127.0.0.1');p.add_argument('--port',type=int,default=18867)
    p.add_argument('--state',type=Path,default=Path.home()/'Library/Application Support/Jarvis/Echo')
    p.add_argument('--relay-state',type=Path,help='Owner relay state; defaults to --state')
    p.add_argument('--environment', choices=['staging','live'], default='live')
    p.set_defaults(access_dir=DATA, prefetch_calendar=os.getenv("JARVIS_TEST_MODE") != "1")
    p.add_argument('--voice',default=VOICE['live']['voice']);p.add_argument('--idle-seconds',type=int,default=180);p.add_argument('--max-session',type=int,default=1800);p.add_argument('--job-timeout',type=int,default=3600)
    p.add_argument('--delegation-mode',choices=('responses',),default='responses')
    args=p.parse_args()
    if args.relay_state is None:args.relay_state=args.state
    return args
if __name__=='__main__':
    args=parse_args();web.run_app(create_app(args),host=args.host,port=args.port,print=lambda x:print(x,flush=True))
