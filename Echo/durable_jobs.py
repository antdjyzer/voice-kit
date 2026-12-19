"""Persistent background jobs and conservative, output-only notification delivery."""
import asyncio, contextlib, json, math, os, re, sqlite3, time, uuid
from datetime import datetime
from zoneinfo import ZoneInfo
from aiohttp import web
import relay
import freshness
import light_commands
import light_executor
import voice_jobs

WORKER='agent:codex:voice-echo-office'
READ_WORKERS=tuple(f'{WORKER}-read-{n}' for n in range(1,4))


def speech_context(content):
    """Bound conversational facts without imposing a verbatim speech script."""
    prefix='Verified backend information. Explain naturally; preserve material facts and uncertainty.\n'
    limit=1100-len(prefix)
    if len(content)>limit:
        retained=' [Excerpt only; full result retained. Do not imply this is the complete result.]'
        content=content[:limit-len(retained)].rsplit(' ',1)[0]+retained
    return prefix+content


def is_fast_activity_request(latest,now=None):
    """Exact read grammar only; never infer mutation permission from context."""
    text=re.sub(r'\s+',' ',latest.casefold().replace('’',"'")).strip()
    text=re.sub(r'^(?:(?:(?:hey|hi)[, ]+)?(?:henry|jarvis)[, .!?]*|(?:hey|hi|uh|um)[, ]+|please |and |also )+','',text)
    return bool(re.fullmatch(r"how much homework (?:did student do|has student done) (?:today|yesterday|on \d{4}-\d{2}-\d{2})[?.!]*",text)
                and freshness.requested_date(text,now))


def activity_reply(evidence):
    """Render verified activity without guessing total time or missing sources."""
    if not isinstance(evidence,dict):return 'I could not verify Student\'s activity from the current sources. Reading and handwriting were not checked, so total homework time is unknown.'
    day=evidence.get('requested_date')
    try:date_label=datetime.strptime(day,'%Y-%m-%d').strftime('%A %-d %B')
    except (TypeError,ValueError):return 'I could not verify which day the activity sources describe. Total homework time is unknown.'
    sources=evidence.get('sources',[])
    if not isinstance(sources,list):sources=[]
    def source(kind):
        matches=[s for s in sources if isinstance(s,dict) and s.get('source')==kind]
        if len(matches)!=1:return {}
        item=matches[0]
        return item.get('summary',{}) if item.get('verified') is True and item.get('date')==day and isinstance(item.get('summary'),dict) else {}
    spelling=source('spelling').get('attemptsToday');seconds=source('ttrs').get('secondsPlayed')
    parts=[f'For {date_label},']
    if type(spelling) is int and spelling>=0:parts.append(f'Student recorded {spelling} spelling attempt'+('s.' if spelling!=1 else '.'))
    else:parts.append('I could not verify the spelling activity.')
    if type(seconds) in (int,float) and math.isfinite(seconds) and seconds>=0:
        total=int(seconds);minutes,remainder=divmod(total,60)
        duration=(f'{minutes} minute'+('s' if minutes!=1 else '')+' and ' if minutes else '')+f'{remainder} second'+('s' if remainder!=1 else '')
        parts.append(f'Times Tables Rock Stars recorded {duration}.')
    else:parts.append('I could not verify Times Tables Rock Stars activity.')
    parts.append('Reading and handwriting were not checked, so total homework time is unknown.')
    return ' '.join(parts)

class Ledger:
    def __init__(self,path):
        self.path=path
        self.db=sqlite3.connect(path);self.db.row_factory=sqlite3.Row;os.chmod(path,0o600)
        self.db.execute('PRAGMA journal_mode=WAL');self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, latest TEXT, status TEXT, reply TEXT, created REAL)')
        columns={r[1] for r in self.db.execute('PRAGMA table_info(jobs)')}
        additions={'delivery':"TEXT DEFAULT 'pending'",'relay_id':'TEXT','session_id':'TEXT','delegation_id':'TEXT','device_id':"TEXT DEFAULT 'office'",'user_id':"TEXT DEFAULT 'owner'",'transcript':"TEXT DEFAULT ''",'read_only':'INTEGER DEFAULT 0','worker':'TEXT','dispatched':'REAL','updated':'REAL','run_id':'TEXT','error':"TEXT DEFAULT ''",'progress_at':'REAL','progress_done':'INTEGER','progress_total':'INTEGER','delivery_id':'TEXT','delivery_channel':'TEXT','execution':"TEXT DEFAULT 'relay'",'source_evidence':"TEXT DEFAULT ''"}
        for name,definition in additions.items():
            if name not in columns:self.db.execute(f'ALTER TABLE jobs ADD COLUMN {name} {definition}')
        if 'relay_id' not in columns:
            self.db.execute("UPDATE jobs SET delivery='historical' WHERE delivery='pending'")
        # Legacy prototype jobs lack durable relay identity: never replay them.
        self.db.execute("UPDATE jobs SET status='uncertain' WHERE status='running' AND relay_id IS NULL")
        # A crash during output submission cannot establish whether audio played.
        self.db.execute("UPDATE jobs SET delivery='uncertain' WHERE delivery='submitting'")
        light_commands.schema(self.db)
        self.db.commit()
    def begin(self,identity,latest,*,session_id=None,delegation_id=None,transcript='',read_only=False):
        with self.db:
            created = voice_jobs.begin(self.db, identity, latest, session_id, delegation_id, transcript, read_only)
            if created and session_id:
                if light_commands.admit(self.db, identity, 'echo:' + session_id, latest, delegation=delegation_id):
                    self.db.execute("UPDATE jobs SET execution='light' WHERE id=?", (identity,))
            return created
    def update(self,identity,**values):
        allowed={'status','reply','worker','dispatched','run_id','error','progress_at','progress_done','progress_total','delivery','delivery_id','delivery_channel','execution','source_evidence'}
        if not values or not set(values)<=allowed:raise ValueError('Invalid ledger update')
        values['updated']=time.time()
        self.db.execute('UPDATE jobs SET '+','.join(f'{k}=?' for k in values)+' WHERE id=?',(*values.values(),identity));self.db.commit()
    def finish(self,identity,status,reply):
        self.update(identity,status=status,reply=reply,progress_done=None,progress_total=None,progress_at=None)

    def observe(self, row, status, state):
        changes = {}
        counts = relay.progress_counts(state, row['relay_id'])
        if counts:
            done, total = counts
            if done > (row['progress_done'] or 0) and row['progress_total'] in (None, total):
                observed = state.get('updated')
                timestamp = state.get('pendingOrder', {}).get('timestamp')
                if observed and isinstance(timestamp, (int, float)):
                    observed = min(observed, timestamp / 1000)
                changes.update(progress_done=done, progress_total=total, progress_at=observed)
        self.update(row['id'], status=status, run_id=state.get('runId') or row['run_id'], **changes)

    def rows(self,where='1',args=()):return [dict(r) for r in self.db.execute('SELECT * FROM jobs WHERE '+where+' ORDER BY created,id',args)]
    def get(self,identity):
        row=self.db.execute('SELECT * FROM jobs WHERE id=?',(identity,)).fetchone()
        return dict(row) if row else None
    def claim_delivery(self,identity,channel):
        delivery_id=str(uuid.uuid4())
        cur=self.db.execute("UPDATE jobs SET delivery='submitting',delivery_id=?,delivery_channel=?,updated=? WHERE id=? AND status IN ('completed','failed','needs_clarification') AND delivery IN ('pending','rejected')",(delivery_id,channel,time.time(),identity))
        self.db.commit();return delivery_id if cur.rowcount else None
    def context(self,session_id=None):
        where = ' WHERE session_id=?' if session_id else ''
        rows=self.db.execute('SELECT id,latest,status,reply,delivery FROM jobs' + where +
                             ' ORDER BY created DESC LIMIT 12',(session_id,) if session_id else ()).fetchall()
        header=f'Full retained results are available read-only in local SQLite {self.path}, jobs table (id, latest, status, reply, delivery). Use a read-only SQLite connection to recover omitted detail or older jobs when Owner asks; never mutate this ledger or repeat actions to retrieve a result.'
        return header+'\n'+'\n'.join(f'- [{identity}] {status}; delivery={delivery}: {latest[:500]} -> {reply[:1000]}' for identity,latest,status,reply,delivery in reversed(rows))

class DurableJobs:
    def init_jobs(self):
        self.submissions=set();self.local_reads=set();self.monitor=None;self.stopping=False
        self.poll_seconds=getattr(self.args,'job_poll_seconds',.5)
        self.delivery_gap_seconds=getattr(self.args,'delivery_gap_seconds',3)
    async def startup(self,app):
        # This launchd service is the sole executor. An interrupted claim may
        # have changed the device already. Its receipt explicitly says unknown.
        with self.ledger.db:
            self.ledger.db.execute("""UPDATE light_commands SET status='unverified',
                reply='The lighting executor restarted before verification; the command was not repeated.'
                WHERE status='executing'""")
        self.light_worker = asyncio.create_task(self.run_lights())
        self.monitor=asyncio.create_task(self.monitor_jobs())

    async def run_lights(self):
        while not self.stopping:
            try:
                if self.ledger.db.execute("SELECT 1 FROM light_commands WHERE status='queued' LIMIT 1").fetchone():
                    await asyncio.to_thread(light_executor.tick, self.ledger.path)
            except Exception as error:
                self.audit.write('light_executor_error', error=type(error).__name__)
            await asyncio.sleep(self.poll_seconds)
    async def monitor_jobs(self):
        while not self.stopping:
            try:await self.process_jobs()
            except Exception as error:self.audit.write('job_monitor_error',error=str(error)[:500])
            await asyncio.sleep(self.poll_seconds)
    async def submit(self,row):
        try:
            await asyncio.to_thread(relay.submit_delegate,row['latest'],row['transcript'],self.ledger.context(row['session_id']),row['worker'],state=getattr(self.args,'relay_state',self.args.state),identity=row['relay_id'],read_only=bool(row['read_only']),job_timeout=getattr(self.args,'job_timeout',3600))
            # A quick result could already have been harvested; don't regress it.
            if self.ledger.get(row['id'])['status'] not in ('completed','failed','needs_clarification'):
                self.ledger.update(row['id'],status='dispatched')
        except asyncio.CancelledError:raise # persisted submitting marker prevents replay
        except Exception as error:
            if self.ledger.get(row['id'])['status'] not in ('completed','failed','needs_clarification'):
                self.ledger.update(row['id'],status='uncertain',error=str(error)[:1500])
            self.audit.write('delegation_admission_unconfirmed',id=row['delegation_id'],relay_id=row['relay_id'],error=str(error)[:500])
    def start_local_read(self,row):
        if row['id'] in self.local_reads:return
        self.local_reads.add(row['id'])
        task=asyncio.create_task(self.submit_local_read(row));self.submissions.add(task)
        task.add_done_callback(self.submissions.discard)
        task.add_done_callback(lambda task:self.local_reads.discard(row['id']))
    async def submit_local_read(self,row):
        try:
            # Resolve relative days at durable admission, not when a queued or
            # restarted read happens to run after London midnight.
            requested_at=datetime.fromtimestamp(row['created'],ZoneInfo('Europe/London'))
            evidence=await asyncio.to_thread(freshness.evidence_for,row['latest'],now=requested_at)
            reply=activity_reply(evidence)
            # Evidence and terminal result commit together. Existing delivery,
            # provider ACK, notification and reconnect semantics remain intact.
            self.ledger.update(row['id'],status='completed',reply=reply,source_evidence=json.dumps(evidence))
            self.audit.write('local_activity_completed',session=row['session_id'],id=row['delegation_id'],job_id=row['id'],duration_ms=int((time.time()-row['created'])*1000),queue_ms=int(((row['dispatched'] or time.time())-row['created'])*1000),source_seconds=evidence.get('duration_seconds') if isinstance(evidence,dict) else None)
        except asyncio.CancelledError:raise # Persisted read-only route is restart-recoverable.
        except Exception as error:
            # A source failure does not invite a second lookup or a cached model
            # answer. Never expose script credentials/raw stderr in speech.
            self.ledger.update(row['id'],status='failed',reply=activity_reply(None),error=type(error).__name__)
            self.audit.write('local_activity_failed',job_id=row['id'],error=type(error).__name__)
    def voice_state_rows(self):
        return self.ledger.rows("device_id='office' AND user_id='owner' AND relay_id IS NOT NULL AND (status NOT IN ('completed','failed','needs_clarification') OR delivery IN ('pending','rejected','submitting','submitted','uncertain'))")
    @staticmethod
    def state_fingerprint(rows):
        return tuple((r['id'], r['status'], r['delivery']) for r in rows)

    async def sync_active_state(self):
        conn=self.active
        if not conn or not conn.who.owner or not conn.ready or conn.closing or conn.muted:return
        fingerprint=self.state_fingerprint(self.voice_state_rows())
        if fingerprint!=getattr(conn,'backend_state_fingerprint',None):
            try:await conn.admission_context(only_changed=True)
            except Exception as error:
                # State delivery is advisory; a failed silent update must not
                # suppress retained-result delivery or change backend custody.
                self.audit.write('state_context_unconfirmed',error=type(error).__name__)
    async def process_jobs(self):
        # Outcome recovery is independent of original voice and transport waits.
        for row in self.ledger.rows("(status != 'queued' OR execution='light') AND status NOT IN ('completed','failed','needs_clarification') AND relay_id IS NOT NULL"):
            if row['execution']=='light':
                receipt = light_commands.result(self.ledger.path, row['id'])
                if receipt and receipt['status']=='executing' and row['status']=='queued':
                    self.ledger.update(row['id'], status='waiting')
                elif receipt and receipt['status'] not in ('executing','queued'):
                    self.ledger.update(row['id'], status={'completed':'completed','clarify':'needs_clarification'}.get(receipt['status'],'failed'),
                                       reply=receipt['reply'], source_evidence=json.dumps(receipt),
                                       delivery='quarantined' if receipt['status']=='superseded' else 'pending')
                continue
            if row['execution']=='student_activity':
                # Only an uncompleted authorized read may restart after a crash;
                # never pass this job to owner ingress or replay an action.
                self.start_local_read(row)
                continue
            final=relay.get_result(row['relay_id'],state=getattr(self.args,'relay_state',self.args.state))
            if final and final.get('status') in ('completed','failed','needs_clarification') and isinstance(final.get('reply'),str) and final['reply'].strip():
                reply=final['reply'].strip();self.ledger.finish(row['id'],final['status'],reply)
                self.audit.write('delegation_completed',session=row['session_id'],id=row['delegation_id'],relay_id=row['relay_id'],reply=reply,duration_ms=int((time.time()-row['created'])*1000),queue_ms=int(((row['dispatched'] or time.time())-row['created'])*1000),backend_ms=int((time.time()-(row['dispatched'] or row['created']))*1000))
            else:
                state=relay.get_job_state(row['relay_id'],state=getattr(self.args,'relay_state',self.args.state));status=state.get('status','unknown')
                if status=='unknown':status='uncertain'
                if status not in ('queued','completed','failed','needs_clarification'):
                    self.ledger.observe(row, status, state)
        # Persist worker reservation BEFORE touching the socket. Unresolved
        # mutations occupy their lane across restart; reads have separate lanes.
        occupied={r['worker'] for r in self.ledger.rows("status NOT IN ('queued','completed','failed','needs_clarification')") if r['worker']}
        for row in self.ledger.rows("status='queued' AND execution!='light'"):
            choices=READ_WORKERS if row['read_only'] else (WORKER,)
            worker=next((w for w in choices if w not in occupied),None)
            if worker is None:continue
            local=bool(row['read_only']) and is_fast_activity_request(row['latest'],datetime.fromtimestamp(row['created'],ZoneInfo('Europe/London')))
            now = time.time()
            with self.ledger.db:
                claimed = self.ledger.db.execute("""UPDATE jobs SET status=?,worker=?,dispatched=?,execution=?,updated=?
                    WHERE id=? AND status='queued' AND worker IS NULL""",
                    ('waiting' if local else 'submitting',worker,now,'student_activity' if local else 'relay',now,row['id']))
            if not claimed.rowcount:
                continue
            occupied.add(worker)
            row=self.ledger.get(row['id'])
            self.audit.write('delegation_dispatched',session=row['session_id'],id=row['delegation_id'],relay_id=row['relay_id'],worker=worker,queue_ms=int((row['dispatched']-row['created'])*1000))
            if local:
                self.start_local_read(row)
                continue
            task=asyncio.create_task(self.submit(row));self.submissions.add(task);task.add_done_callback(self.submissions.discard)
        await self.sync_active_state();await self.deliver_active()
    def can_speak(self,conn):
        return bool(conn and conn.ready and not conn.closing and not conn.muted and not conn.output_active and time.monotonic()-conn.last_input_event>=2 and time.monotonic()-getattr(conn,'last_notification_at',0)>=self.delivery_gap_seconds)
    async def deliver_progress(self, conn):
        # Advisory updates never claim delivery, keep a session alive or delay a final.
        if not conn.ready or conn.closing or conn.muted:
            return
        now = time.monotonic()
        pending = self.ledger.rows("""device_id='office' AND user_id='owner' AND session_id=?
            AND status NOT IN ('completed','failed','needs_clarification')""", (conn.session_id,))
        if len(pending) != 1:
            return
        row = pending[0]
        progress = voice_jobs.recent_progress(row)
        if not progress or progress['done'] <= conn.reported_progress.get(row['id'], 0):
            return
        # Coalesce rapid steps while the prior context is still being injected.
        if 'session.thinking.appended' in conn.pending_progress.values():
            return
        conn.reported_progress[row['id']] = progress['done']
        speak = (self.can_speak(conn) and now - conn.last_progress_at >= 15
                 and 'session.commentary.appended' not in conn.pending_progress.values())
        if speak:
            conn.last_progress_at = now
        await conn.send_progress(row['id'], progress, speak)

    async def deliver_active(self):
        conn=self.active
        if not conn or not conn.who.owner:return
        rows=self.ledger.rows("device_id='office' AND user_id='owner' AND status IN ('completed','failed','needs_clarification') AND delivery='pending'")
        if not rows:
            await self.deliver_progress(conn)
            return
        if not self.can_speak(conn):return
        row=rows[0];delivery_id=self.ledger.claim_delivery(row['id'],'voice')
        if not delivery_id:return
        same_session=row['session_id']==conn.session_id
        if row['status']=='needs_clarification':
            content=f"No action was taken for this request. Ask Owner to restate it with the missing detail: {row['reply']}"
        else:
            content=row['reply'] if same_session else f"Verified result for your earlier request ({row['latest'][:500]}): {row['reply']}"
        event={'type':'session.commentary.append','event_id':delivery_id,'delegation_id':None,'content':speech_context(content)}
        try:
            sent=await conn.send_live(event)
            current=self.ledger.get(row['id'])
            if current['delivery']=='submitting' and current['delivery_id']==delivery_id:
                self.ledger.update(row['id'],delivery='submitted' if sent else 'pending')
            if sent:
                conn.last_activity=time.monotonic();conn.last_notification_at=time.monotonic()
                await conn.emit({'type':'delegation','status':row['status'],'id':row['delegation_id'],'job_id':row['id'],'reply':row['reply']})
                self.audit.write('result_submitted',id=row['delegation_id'],delivery_id=delivery_id,note='Provider submission is not audible delivery proof')
        except Exception as error:
            current=self.ledger.get(row['id'])
            if current['delivery']=='submitting' and current['delivery_id']==delivery_id:self.ledger.update(row['id'],delivery='uncertain')
            self.audit.write('result_delivery_uncertain',id=row['delegation_id'],error=str(error)[:500])
    def provider_delivery_event(self,event):
        kind=event.get('type');identity=event.get('client_event_id') or event.get('error',{}).get('client_event_id')
        if not isinstance(identity,str):return
        rows=self.ledger.rows("delivery_id=? AND delivery_channel='voice'",(identity,))
        if not rows:return
        row=rows[0]
        if kind=='session.commentary.appended' and row['delivery'] in ('submitting','submitted'):
            self.ledger.update(row['id'],delivery='accepted')
            self.audit.write('result_provider_accepted',job_id=row['id'],delivery_id=identity,note='Provider accepted commentary; not playback proof')
        elif kind=='error' and row['delivery'] in ('submitting','submitted'):
            # Explicit rejection is evidence that this commentary was not
            # accepted. Do not repeatedly submit it to the same provider;
            # retain an output-only office notice for when voice is inactive.
            self.ledger.update(row['id'],delivery='rejected')
            self.audit.write('result_provider_rejected',job_id=row['id'],delivery_id=identity)
    def authenticate(self,request):
        who = self.identify(request)
        if not who:raise web.HTTPUnauthorized()
        if not who.owner:raise web.HTTPForbidden()
        if request.headers.get('Origin'):raise web.HTTPForbidden(text='Device endpoint does not accept browser origins')
    async def claim_notification(self,request):
        self.authenticate(request);body=await request.json()
        # Require fresh explicit controller state; missing/unknown fails closed.
        if body.get('device_id')!='office' or body.get('online') is not True or body.get('muted') is not False or body.get('busy') is not False or self.active is not None:return web.json_response({'notification':None})
        rows=self.ledger.rows("device_id='office' AND user_id='owner' AND status IN ('completed','failed') AND delivery IN ('pending','rejected')")
        if not rows:return web.json_response({'notification':None})
        row=rows[0];delivery_id=self.ledger.claim_delivery(row['id'],'office-announcement')
        if not delivery_id:return web.json_response({'notification':None})
        self.audit.write('notification_claimed',job_id=row['id'],delivery_id=delivery_id)
        return web.json_response({'job_id':row['id'],'delivery_id':delivery_id,'text':"By the way, I've finished that now. Ask me for the result when you're ready."})
    async def ack_notification(self,request):
        self.authenticate(request);body=await request.json();status=body.get('status');identity=body.get('delivery_id')
        if status not in ('played','submitted','not_sent','uncertain') or not isinstance(identity,str):raise web.HTTPBadRequest()
        rows=self.ledger.rows("delivery_id=? AND delivery_channel='office-announcement'",(identity,))
        if not rows:raise web.HTTPNotFound()
        row=rows[0];current=row['delivery']
        # Idempotent acknowledgement cannot regress already submitted/played.
        if current in ('submitting','uncertain') or (current=='submitted' and status=='played'):
            self.ledger.update(row['id'],delivery='pending' if status=='not_sent' else status);self.audit.write('notification_ack',job_id=row['id'],delivery_id=identity,status=status)
        return web.json_response({'ok':True,'delivery':self.ledger.get(row['id'])['delivery']})
    async def stop_jobs(self):
        self.stopping=True
        if self.monitor:self.monitor.cancel();await asyncio.gather(self.monitor,return_exceptions=True)
    async def finish_submissions(self):
        if self.stopping and getattr(self, 'light_worker', None):
            await self.light_worker
        if self.submissions:
            try:await asyncio.wait_for(asyncio.gather(*self.submissions,return_exceptions=True),6)
            except asyncio.TimeoutError:pass
