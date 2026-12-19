// Headless OpenClaw Code Mode. Tools cap: exec, sessions_send, sessions_history.
// Payload settings: timeoutSeconds=90, toolBudget=100; delivery.mode=none.
// Each invocation admits/observes once; durable job lifetime is independent.
// No transcript files, alternate CLI/RPC route, retries, or credential access.
const helper = '__HOME__/Library/Application Support/Jarvis/EchoRuntime/relay.py';
const python = '__HOME__/Library/Application Support/Jarvis/EchoRuntime/.venv/bin/python';
const allowed = new Set(['agent:codex:voice-echo-office', 'agent:codex:voice-echo-office-read-1', 'agent:codex:voice-echo-office-read-2', 'agent:codex:voice-echo-office-read-3', 'agent:codex:henry-echo-architecture-demo']);
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ids = [...new Set(String(trigger.streamBatch || '').split(/\r?\n/).map(x => x.trim()).filter(x => uuidPattern.test(x)))];
// Excess invitations remain in durable spool and will be re-emitted, not failed.
const batch = ids.slice(0, 8);
function base64(value) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  let result = '';
  for (let i=0;i<bytes.length;i+=3) {
    const a=bytes[i], b=bytes[i+1]||0, c=bytes[i+2]||0, n=(a<<16)|(b<<8)|c;
    result += alphabet[(n>>>18)&63]+alphabet[(n>>>12)&63]+(i+1<bytes.length?alphabet[(n>>>6)&63]:'=')+(i+2<bytes.length?alphabet[n&63]:'=');
  }
  return result;
}
function object(value) {
  if (typeof value === 'string') return JSON.parse(value);
  if (value?.details && typeof value.details === 'object') return value.details;
  return value;
}
function matchedReply(text, id) {
  if (typeof text !== 'string' || !uuidPattern.test(id)) return null;
  const open = `<voice-result id="${id}">`, close = '</voice-result>';
  // Accept only a complete wrapper, not an echoed instruction or partial result.
  const trimmed = text.trim();
  if (!trimmed.startsWith(open) || !trimmed.endsWith(close)) return null;
  const reply = trimmed.slice(open.length, -close.length).trim();
  if (!reply || reply.includes('<voice-result') || reply.includes('</voice-result>')) return null;
  return reply;
}
function historyReply(history, id) {
  const messages = object(history)?.messages;
  if (!Array.isArray(messages)) return null;
  for (const message of [...messages].reverse()) {
    if (message.tool_calls?.length || message.stopReason === 'toolUse' || message.stopReason === 'tool_calls' || (Array.isArray(message.content) && message.content.some(x => ['toolCall','tool_use','tool_result'].includes(x.type)))) continue;
    if (message.role !== 'assistant' || (message.channel && message.channel !== 'final') || message.provenance?.kind === 'inter_session') continue;
    const text = typeof message.content === 'string' ? message.content : Array.isArray(message.content) ? message.content.filter(x => x.type === 'text').map(x => x.text || '').join('\n') : '';
    const reply = matchedReply(text, id);
    if (reply) return reply;
  }
  return null;
}
let toolCalls = 0;
async function command(args) {
  toolCalls++;
  const output = await exec({command:`"${python}" "${helper}" ${args}`,timeoutSeconds:15});
  return JSON.parse(String(output.aggregated ?? output.output ?? '').trim());
}
const started = Date.now()/1000, observationUntil = started+18;
const active = new Map(), completed = [], observations = [], seen = new Set(batch);
async function persist(kind, request, value) {
  const encoded = base64(value);
  if (!/^[A-Za-z0-9+/]*={0,2}$/.test(encoded)) throw new Error('Unexpected result encoding');
  return command(`${kind} ${request.id} '${encoded}'`);
}
async function finish(request, reply, runId) {
  await persist('result', request, {status:'completed', reply, runId});
  active.delete(request.id);
  completed.push({id:request.id,status:'completed'});
}
async function admitOrRecover(id) {
  const request = await command(`read ${id}`);
  if (!request.claimed && !request.recoverable) return;
  if (!allowed.has(request.sessionKey)) throw new Error('Relay target is not authorized');
  request.runId = request.state?.runId;
  if (!request.claimed) { active.set(id,request); return; }
  // The exclusive on-disk claim was fsynced before this send. Crash/lost ACK
  // between claim and admission is uncertain, and MUST NEVER cause resend.
  let observation;
  try {
    toolCalls++;
    const result = object(await sessions_send({sessionKey:request.sessionKey,message:request.message,mode:'followup',timeoutSeconds:0}));
    request.runId = result?.runId;
    const reply = matchedReply(result?.reply, id);
    if (result?.status === 'ok' && reply) { await finish(request, reply, request.runId); return; }
    observation = {status:['ok','accepted','yielded','pending'].includes(result?.status)?'waiting':'uncertain',
      gatewayStatus:result?.status || 'unknown', runId:request.runId,
      error:result?.error ? String(result.error).slice(0,1000) : undefined};
  } catch(error) {
    observation = {status:'uncertain',error:String(error).slice(0,1000)};
  }
  // No yield, expired transport wait, no_reply, or rejected/uncertain admission
  // is reported as completed work. Record evidence and continue recovery.
  await persist('state', request, observation);
  request.state = observation;
  observations.push({id, ...observation});
  active.set(id,request);
}
await Promise.all(batch.map(admitOrRecover));
// A short observation window preserves useful short-answer latency; it is NOT
// the job lifetime. All unresolved requests survive to later invocations.
while (true) {
  const grouped = new Map();
  for (const request of active.values()) {
    if (!grouped.has(request.sessionKey)) grouped.set(request.sessionKey, []);
    grouped.get(request.sessionKey).push(request);
  }
  await Promise.all([...grouped].map(async ([sessionKey, requests]) => {
    try {
      toolCalls++;
      const history = await sessions_history({sessionKey, limit:100, includeTools:false});
      for (const request of requests) {
        const reply = historyReply(history, request.id);
        if (reply) await finish(request, reply, request.runId);
      }
    } catch(error) {
      observations.push({sessionKey, readError:String(error).slice(0,300)});
    }
  }));
  if (Date.now()/1000 >= observationUntil || toolCalls >= 70) break;
  if (seen.size < 8) {
    const pending = await command(`pending ${started}`);
    const fresh = (pending.ids || []).filter(id => uuidPattern.test(id) && !seen.has(id)).slice(0,8-seen.size);
    for (const id of fresh) seen.add(id);
    await Promise.all(fresh.map(admitOrRecover));
  }
  if (!active.size) break;
  // Code Mode timer, no exec sleep, credential substitution or scheduler bypass.
  await new Promise(resolve => setTimeout(resolve, Math.min(2000, Math.max(0,(observationUntil-Date.now()/1000)*1000))));
}
// Also walk older pages once per invocation. Persist the cursor so a restart
// can recover a correlated final that has fallen out of the recent tail.
const olderGroups = new Map();
for (const request of active.values()) {
  if (!olderGroups.has(request.sessionKey)) olderGroups.set(request.sessionKey, []);
  olderGroups.get(request.sessionKey).push(request);
}
await Promise.all([...olderGroups].map(async ([sessionKey, requests]) => {
  const offset = Math.max(100, Math.min(...requests.map(r => Number(r.state?.historyOffset) || 100)));
  try {
    toolCalls++;
    const history = await sessions_history({sessionKey, offset, limit:100, includeTools:false});
    const messages = object(history)?.messages;
    const nextOffset = Array.isArray(messages) && messages.length >= 100 ? offset+100 : 100;
    for (const request of requests) {
      const reply = historyReply(history, request.id);
      if (reply) await finish(request, reply, request.runId);
      else await persist('state', request, {...request.state,
        status:['dispatched','waiting','uncertain'].includes(request.state?.status)?request.state.status:'uncertain',
        runId:request.runId, historyOffset:nextOffset});
    }
  } catch(error) {
    observations.push({sessionKey, readError:String(error).slice(0,300)});
  }
}));
json({state:{lastBatch:completed, observations, toolCalls}});
