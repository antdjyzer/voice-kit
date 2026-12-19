const talk = document.querySelector("#talk");
const mute = document.querySelector("#mute");
const status = document.querySelector("#status");
const usage = document.querySelector("#usage");
const transcript = document.querySelector("#transcript");
const tokenInput = document.querySelector("#token");
const save = document.querySelector("#save");
const audio = document.querySelector("#audio");
const setup = document.querySelector("#setup");
const voice = document.querySelector("#voice");
const talkLabel = document.querySelector("#talkLabel");
const settingsDialog = document.querySelector("#settingsDialog");
const transcriptEmpty = document.querySelector("#transcriptEmpty");
const transcriptScroll = document.querySelector("#transcriptScroll");
const themePreference = window.matchMedia("(prefers-color-scheme: dark)");
let selectedTheme = localStorage.getItem("jarvis-theme") || "system";

function applyTheme(theme) {
  selectedTheme = ["system", "light", "dark"].includes(theme) ? theme : "system";
  document.documentElement.dataset.theme = selectedTheme;
  document.querySelectorAll("[data-theme-choice]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === selectedTheme));
  });
  const dark = selectedTheme === "dark" || (selectedTheme === "system" && themePreference.matches);
  document.querySelector('meta[name="theme-color"]').content = dark ? "#181a1c" : "#faf9f6";
}
applyTheme(selectedTheme);
themePreference.addEventListener("change", () => applyTheme(selectedTheme));
document.querySelectorAll("[data-theme-choice]").forEach(button => {
  button.onclick = () => {
    applyTheme(button.dataset.themeChoice);
    localStorage.setItem("jarvis-theme", selectedTheme);
  };
});
document.querySelector("#openSettings").onclick = () => settingsDialog.showModal();
document.querySelectorAll("[data-close-dialog]").forEach(button => {
  button.onclick = () => button.closest("dialog").close();
});
document.querySelectorAll("dialog").forEach(dialog => {
  dialog.addEventListener("click", event => {
    const rect = dialog.getBoundingClientRect();
    if (event.target === dialog && (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom)) dialog.close();
  });
});

function updatePairingState() {
  document.querySelector("#pairingState").textContent = localStorage.getItem(tokenKey)
    ? "Pairing saved on this device. You’re ready to talk."
    : "Pair this browser using a one-time link from Henry.";
}

function setVoiceState(state) {
  voice.dataset.state = state;

}

const httpsPort = location.port === "18775" ? 18776 : 18766;
const clientIdKey = "jarvis-voice-client-id";
const tokenKey = "jarvis-voice-token";
// Move one previous voice pairing on this origin into the current storage keys.
function migrateVoiceStorage(target, suffix) {
  const previous = [];
  for (let index = 0; index < localStorage.length; index++) {
    const key = localStorage.key(index);
    if (key && key !== target && key.endsWith(suffix) && localStorage.getItem(key)) previous.push(key);
  }
  if (previous.length !== 1) return;
  if (!localStorage.getItem(target)) localStorage.setItem(target, localStorage.getItem(previous[0]));
  localStorage.removeItem(previous[0]);
}
migrateVoiceStorage(tokenKey, "-voice-token");
migrateVoiceStorage(clientIdKey, "-voice-client-id");
const buildInfo = document.querySelector("#buildInfo");
async function loadBuildInfo() {
  try {
    const response = await fetch("/build.json", {cache: "no-store"});
    if (!response.ok) throw new Error("Build metadata unavailable");
    const build = await response.json();
    if (build.component !== "website" || !/^[0-9]{8}T[0-9]{12}Z-[0-9a-f]{12}$/.test(build.build_id)) {
      throw new Error("Invalid build metadata");
    }
    const builtAt = new Date(build.built_at);
    if (Number.isNaN(builtAt.valueOf())) throw new Error("Invalid build date");
    const date = new Intl.DateTimeFormat("en-GB", {timeZone: "Europe/London",
      day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit"}).format(builtAt);
    buildInfo.textContent = `Build ${build.build_id.slice(-8)} · ${date}`;
    buildInfo.title = `Website build ${build.build_id}`;
  } catch {
    buildInfo.textContent = "Build information unavailable";
  }
}
loadBuildInfo();
const clientId = localStorage.getItem(clientIdKey) || crypto.randomUUID();
localStorage.setItem(clientIdKey, clientId);
tokenInput.value = localStorage.getItem(tokenKey) || "";
updatePairingState();

async function consumePairingLink() {
  const code = new URLSearchParams(location.hash.slice(1)).get("pair");
  if (!code) return;
  history.replaceState(null, "", location.pathname);
  try {
    const response = await fetch("/api/pair", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({code}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Pairing failed.");
    localStorage.setItem(tokenKey, result.token);
    tokenInput.value = result.token;
    updatePairingState();
    status.textContent = "Paired. Microphone off.";
  } catch (error) {
    status.textContent = error.message || String(error);
  }
}

if (!window.isSecureContext) {
  setup.style.display = "block";
  voice.style.display = "none";
  document.querySelector("#secureLink").href = `https://${location.hostname}:${httpsPort}/`;
}
consumePairingLink();

save.onclick = () => {
  localStorage.setItem(tokenKey, tokenInput.value.trim());
  updatePairingState();
  const feedback = tokenInput.value.trim() ? "Pairing saved on this device." : "Pairing removed from this device.";
  document.querySelector("#pairingFeedback").textContent = feedback;
  status.textContent = feedback;
};

let voiceSessionId;
let peer, events, microphone, ready = false, closing = false, muted = false;
let sessionStartedAt = 0, lastActivityAt = 0, sessionTimer = null, recoveryTimer = null, pendingDelegations = 0;
const liveCostPerMinute = 0.05;
const idleLimitMs = 3 * 60 * 1000;
let conversation = "";
let currentRole = "";
let currentMessageText = null;
const handled = new Set();
const responsesDelegations = new Map();
const responsesCalls = new Map();
const responsesContinued = new Set();
const responsesOutputIds = new Set();
const pollingRequests = new Set();
const queuedNarrationIds = new Set();
const transcriptFragments = [];
let lastDelegationOffsetMs = -1;
const narrationQueue = [];
let narrationActive = false;
let lastProgressAt = 0;
const pendingProgress = new Map();
let pendingNarrationEventId = null;
const narrationChunkCharacters = 1200;

function append(role, delta) {
  const stickToBottom = transcriptScroll.scrollHeight - transcriptScroll.scrollTop - transcriptScroll.clientHeight < 80;
  if (currentRole !== role) {
    conversation += conversation ? `\n${role}: ` : `${role}: `;
    currentRole = role;
    const message = document.createElement("div");
    message.className = `message ${role === "You" ? "message-user" : "message-assistant"}`;
    const label = document.createElement("span");
    label.className = "message-label";
    label.textContent = role;
    currentMessageText = document.createElement("div");
    currentMessageText.className = "message-text";
    message.append(label, currentMessageText);
    transcript.append(message);
  }
  conversation += delta;
  conversation = conversation.slice(-12000);
  currentMessageText.textContent = (currentMessageText.textContent + delta).slice(-12000);
  while (transcript.textContent.length > 14000 && transcript.children.length > 1) {
    transcript.firstElementChild.remove();
  }
  transcriptEmpty.hidden = true;
  if (stickToBottom) transcriptScroll.scrollTop = transcriptScroll.scrollHeight;
}

function latestUserLine() {
  return conversation.split("\n").filter(line => line.startsWith("You: ")).at(-1)?.slice(5) || "";
}

function recordTranscript(role, event) {
  const startMs = Number.isFinite(event.start_ms) ? event.start_ms : null;
  const endMs = Number.isFinite(event.end_ms) ? event.end_ms : startMs;
  transcriptFragments.push({role, delta: event.delta || "", startMs, endMs});
  append(role, event.delta || "");
}

function formatFragments(fragments) {
  let text = "";
  let role = "";
  for (const fragment of fragments) {
    if (fragment.role !== role) {
      text += text ? `\n${fragment.role}: ` : `${fragment.role}: `;
      role = fragment.role;
    }
    text += fragment.delta;
  }
  return text.slice(-12000);
}

function delegationSnapshot(lowerOffsetMs, upperOffsetMs, fallbackLatest) {
  const hasTiming = Number.isFinite(upperOffsetMs);
  const graceMs = 750;
  const throughDelegation = hasTiming
    ? transcriptFragments.filter(fragment => fragment.startMs === null || fragment.startMs <= upperOffsetMs + graceMs)
    : [...transcriptFragments];
  const taskFragments = hasTiming
    ? throughDelegation.filter(fragment =>
        fragment.role === "You" && fragment.endMs !== null &&
        fragment.endMs > lowerOffsetMs && fragment.endMs <= upperOffsetMs + graceMs)
    : [];
  const latest = taskFragments.map(fragment => fragment.delta).join("").trim() || fallbackLatest;
  return {latest, transcript: formatFragments(throughDelegation) || conversation};
}

const debugTrace = [];
function traceControl(direction, type, id = "") {
  if (type.endsWith(".delta") || type === "session.usage.updated") return;
  debugTrace.push([new Date().toISOString(), direction, type, id].join(" "));
  if (debugTrace.length > 160) debugTrace.shift();
  const output = document.querySelector("#voiceTrace");
  if (output) output.textContent = debugTrace.join("\n");
}

function traceLifecycle(event, metadata = {}) {
  const record = {event, client_id: clientId, voice_session_id: voiceSessionId};
  for (const key of ["delegation_id", "response_id", "call_id", "tool", "request_id", "status"]) {
    if (typeof metadata[key] === "string" && metadata[key]) record[key] = metadata[key];
  }
  traceControl("flow", event, [record.delegation_id, record.response_id,
                              record.call_id, record.tool, record.request_id].filter(Boolean).join(" "));
  const token = localStorage.getItem(tokenKey);
  if (!token || !voiceSessionId) return;
  fetch("/api/trace", {
    method: "POST",
    keepalive: true,
    headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
    body: JSON.stringify(record),
  }).then(response => {
    if (!response.ok) traceControl("backend", "trace.rejected", String(response.status));
  }).catch(() => traceControl("backend", "trace.unavailable"));
}

function toolMetadata(delegationId, callId) {
  const state = responsesDelegations.get(delegationId) || {};
  return {delegation_id: delegationId, response_id: state.responseId, call_id: callId};
}

function send(object) {
  if (events?.readyState !== "open") {
    traceControl("not sent", object.type, object.event_id);
    return false;
  }
  events.send(JSON.stringify(object));
  traceControl("sent", object.type, object.event_id);
  return true;
}

async function acknowledgeResults(requestIds) {
  if (!requestIds.length) return;
  const response = await fetch("/api/results/ack", {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${localStorage.getItem(tokenKey) || ""}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({client_id: clientId, request_ids: requestIds}),
  });
  if (!response.ok) throw new Error("Could not acknowledge the saved result.");
}

function narrationChunks(text, maximum = narrationChunkCharacters) {
  const chunks = [];
  let remaining = String(text || "").trim();
  while (remaining.length > maximum) {
    const candidate = remaining.slice(0, maximum + 1);
    const boundaries = [
      candidate.lastIndexOf("\n\n"),
      candidate.lastIndexOf(". "),
      candidate.lastIndexOf("? "),
      candidate.lastIndexOf("! "),
      candidate.lastIndexOf("\n"),
      candidate.lastIndexOf(" "),
    ];
    const boundary = Math.max(...boundaries);
    const cut = boundary >= Math.floor(maximum * 0.55) ? boundary + 1 : maximum;
    chunks.push(remaining.slice(0, cut).trim());
    remaining = remaining.slice(cut).trimStart();
  }
  if (remaining) chunks.push(remaining);
  return chunks;
}

function queueNarration({reply, requestId, recovered = false, metadata = {}}) {
  if (requestId && queuedNarrationIds.has(requestId)) return;
  if (requestId) queuedNarrationIds.add(requestId);
  document.querySelector("#backendResult").textContent = reply;
  document.querySelector("#backendResultCard").hidden = !reply;
  transcriptEmpty.hidden = true;
  const chunks = narrationChunks(reply);
  if (!chunks.length) return;
  narrationQueue.push({chunks, index: 0, requestId, recovered, metadata});
  traceLifecycle(recovered ? "result_recovered" : "result_queued",
                 {...metadata, request_id: requestId});
  pumpNarration();
}

function sendNarrationChunk(job) {
  const chunk = job.chunks[job.index];
  pendingNarrationEventId = `narration-${job.requestId}-${job.index}-${crypto.randomUUID()}`;
  return send({
    type: "session.commentary.append",
    event_id: pendingNarrationEventId,
    delegation_id: null,
    content: `${job.recovered && job.index === 0 ? "Recovered result: " : ""}${chunk}`,
  });
}

function pumpNarration() {
  if (!ready || narrationActive || !narrationQueue.length) return;
  const job = narrationQueue[0];
  if (!sendNarrationChunk(job)) {
    pendingNarrationEventId = null;
    return;
  }
  narrationActive = true;
  markActivity();
  status.textContent = job.chunks.length > 1
    ? `Jarvis is reading part ${job.index + 1} of ${job.chunks.length}…`
    : "Jarvis is speaking…";
}

async function finishNarration(responseStatus = "completed") {
  if (!narrationActive || !narrationQueue.length) return;
  narrationActive = false;
  pendingNarrationEventId = null;
  const job = narrationQueue[0];
  if (responseStatus !== "completed") {
    narrationQueue.shift();
    queuedNarrationIds.delete(job.requestId);
    status.textContent = "Narration paused.";
    return;
  }
  job.index += 1;
  if (job.index >= job.chunks.length) {
    narrationQueue.shift();
    await acknowledgeResults([job.requestId]);
    traceLifecycle("narration_ack", {...job.metadata, request_id: job.requestId});
  }
  markActivity();
  setTimeout(pumpNarration, 350);
}

async function recoverResults() {
  const originalSession = voiceSessionId;
  const response = await fetch(`/api/results?client_id=${encodeURIComponent(clientId)}`, {
    headers: {"Authorization": `Bearer ${localStorage.getItem(tokenKey) || ""}`},
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Could not recover previous results.");
  if (!ready || voiceSessionId !== originalSession) return;
  const results = payload.results || [];
  if (!results.length) return;
  for (const result of results) {
    queueNarration({
      reply: `${result.status === "failed" ? "The request failed. " : ""}${result.reply}`,
      requestId: result.request_id,
      recovered: true,
      metadata: {delegation_id: result.delegation_id,
                 response_id: result.response_id, call_id: result.call_id},
    });
  }
  status.textContent = "Recovering completed results…";
}

function markActivity() {
  lastActivityAt = Date.now();
}

function formatElapsed(milliseconds) {
  const totalSeconds = Math.max(0, Math.floor(milliseconds / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  return `${String(minutes).padStart(2, "0")}:${String(totalSeconds % 60).padStart(2, "0")}`;
}

function updateUsage() {
  if (!ready || !sessionStartedAt) return;
  const elapsedMs = Date.now() - sessionStartedAt;
  const estimatedCost = (elapsedMs / 60000) * liveCostPerMinute;
  usage.textContent = `${formatElapsed(elapsedMs)} connected · est. $${estimatedCost.toFixed(2)}`;
  if (!pendingDelegations && !narrationActive && Date.now() - lastActivityAt >= idleLimitMs) {
    stop("Ended after 3 minutes without conversation.");
  }
}

function cleanup(label = "Microphone off") {
  if (sessionTimer) clearInterval(sessionTimer);
  if (recoveryTimer) clearInterval(recoveryTimer);
  sessionTimer = null;
  recoveryTimer = null;
  microphone?.getTracks().forEach(track => track.stop());
  events?.close();
  peer?.close();
  audio.srcObject = null;
  peer = events = microphone = null;
  ready = closing = false;
  sessionStartedAt = lastActivityAt = pendingDelegations = 0;
  narrationQueue.length = 0;
  narrationActive = false;
  pendingNarrationEventId = null;
  responsesDelegations.clear();
  responsesCalls.clear();
  responsesContinued.clear();
  responsesOutputIds.clear();
  pollingRequests.clear();
  pendingProgress.clear();
  lastProgressAt = 0;
  queuedNarrationIds.clear();
  muted = false;
  talk.disabled = false;
  talk.classList.remove("live");
  talkLabel.textContent = "Start conversation";
  talk.removeAttribute("aria-label");
  document.querySelector("#muteLabel").textContent = "Mute";
  mute.hidden = true;
  mute.classList.remove("muted");
  mute.setAttribute("aria-pressed", "false");
  mute.setAttribute("aria-label", "Mute microphone");
  mute.title = "Mute microphone";
  setVoiceState("idle");
  status.textContent = label;
  usage.textContent = "Est. $0.05/min · ends after 3 min idle";
}

function setMuted(nextMuted) {
  if (!microphone || !ready) return;
  muted = nextMuted;
  document.querySelector("#muteLabel").textContent = muted ? "Unmute" : "Mute";
  microphone.getAudioTracks().forEach(track => { track.enabled = !muted; });
  mute.classList.toggle("muted", muted);
  mute.setAttribute("aria-pressed", String(muted));
  mute.setAttribute("aria-label", muted ? "Unmute microphone" : "Mute microphone");
  mute.title = muted ? "Unmute microphone" : "Mute microphone";
  setVoiceState(muted ? "muted" : "live");
  status.textContent = muted ? "Microphone muted — Jarvis can still speak" : "Listening…";
}

function handleProgressEvent(event) {
  const id = event.client_event_id || event.error?.client_event_id;
  if (!pendingProgress.has(id) ||
      (event.type !== "error" && event.type !== pendingProgress.get(id))) return false;
  pendingProgress.delete(id);
  // The provider accepted context. This says nothing about playback or job completion.
  traceControl("backend", event.type === "error" ? "progress.rejected" : "progress.context_accepted", id);
  return true;
}

function updateProgress(receipt, reported) {
  const {done, total} = receipt?.progress || {};
  if (receipt?.status !== "waiting" || !Number.isInteger(done) || !Number.isInteger(total) ||
      done <= reported.done || done >= total || total > 9999 || (reported.total && reported.total !== total) ||
      !ready || muted || closing || pollingRequests.size !== 1) return;
  const now = Date.now();
  if ([...pendingProgress.values()].includes("session.thinking.appended")) return;
  const speak = !narrationActive && !narrationQueue.length && now - lastActivityAt >= 2000 &&
    now - lastProgressAt >= 15000 && ![...pendingProgress.values()].includes("session.commentary.appended");
  // In Responses mode either append is session context, never a second tool output.
  const type = speak ? "session.commentary.append" : "session.thinking.append";
  const id = "progress-" + crypto.randomUUID();
  reported.done = done;
  reported.total = total;
  if (speak) lastProgressAt = now;
  pendingProgress.set(id, type + "ed");
  try {
    if (!send({type, event_id: id, delegation_id: null,
               content: `Step ${done} of ${total} is done. Still working.`})) pendingProgress.delete(id);
  } catch {
    traceControl("backend", "progress.unconfirmed", id);
  }
}

async function pollHenryResult(requestId, originalSession, metadata) {
  if (pollingRequests.has(requestId)) return;
  pollingRequests.add(requestId);
  const reported = {done: 0, total: null};
  pendingDelegations += 1;
  try {
    while (ready && voiceSessionId === originalSession) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      if (!ready || voiceSessionId !== originalSession) return;
      const query = new URLSearchParams({client_id: clientId, request_id: requestId});
      const response = await fetch(`/api/results?${query}`, {
        headers: {"Authorization": `Bearer ${localStorage.getItem(tokenKey) || ""}`},
      });
      if (!response.ok) throw new Error("Could not read Henry's saved result.");
      const result = await response.json();
      if (!ready || voiceSessionId !== originalSession || result.request_id !== requestId) return;
      if (result.pending) {
        updateProgress(result.result, reported);
        continue;
      }
      traceLifecycle("result_ready", {...metadata, request_id: requestId,
                                      status: result.result?.status || "unknown"});
      if (result.result?.status !== "superseded" && result.reply) {
        queueNarration({reply: result.reply, requestId, metadata});
      }
      return;
    }
  } catch (error) {
    traceControl("backend", "result.poll_failed", requestId);
    status.textContent = error.message || "Could not read Henry's saved result.";
  } finally {
    if (voiceSessionId === originalSession) {
      pollingRequests.delete(requestId);
      pendingDelegations = Math.max(0, pendingDelegations - 1);
      markActivity();
    }
  }
}

async function responsesTool(delegationId, item) {
  const metadata = {...toolMetadata(delegationId, item.call_id), tool: item.name};
  const calendar = item.name === "family_calendar";
  try {
    const args = JSON.parse(item.arguments || "{}");
    if (!calendar && JSON.stringify(args) !== "{}") throw new Error("Unexpected arguments");
    if (calendar) {
      traceLifecycle("tool_request", metadata);
      const response = await fetch("/api/calendar/query", {
        method: "POST",
        headers: {"Authorization": `Bearer ${localStorage.getItem(tokenKey) || ""}`,
                  "Content-Type": "application/json",
                  "X-Voice-Session-Id": voiceSessionId,
                  "X-Voice-Delegation-Id": metadata.delegation_id,
                  "X-Voice-Response-Id": metadata.response_id || "",
                  "X-Voice-Call-Id": metadata.call_id},
        body: JSON.stringify(args),
      });
      if (!response.ok) throw new Error("Calendar unavailable");
      const payload = await response.json();
      return {status: "completed", ...payload.result};
    }
    if (item.name !== "ask_henry") throw new Error("Unknown tool");
    const bounds = responsesDelegations.get(delegationId);
    if (!bounds) throw new Error("Unknown delegation");
    // Wait for the last transcript fragment before selecting the original request.
    await new Promise(resolve => setTimeout(resolve, 650));
    if (!ready || voiceSessionId !== bounds.sessionId) throw new Error("Session closed");
    const snapshot = delegationSnapshot(bounds.lower, bounds.upper, bounds.fallbackLatest);
    if (!snapshot.latest) return {status: "needs_clarification", message: "Please ask Owner to repeat the request."};
    traceLifecycle("tool_request", metadata);
    const response = await fetch("/delegate", {
      method: "POST",
      headers: {"Authorization": `Bearer ${localStorage.getItem(tokenKey) || ""}`,
                "Content-Type": "application/json"},
      body: JSON.stringify({client_id: clientId, voice_session_id: bounds.sessionId,
                            async_result: true, delegation_id: delegationId,
                            response_id: metadata.response_id, call_id: metadata.call_id,
                            latest: snapshot.latest, transcript: snapshot.transcript}),
    });
    if (!response.ok) throw new Error("Henry could not accept the request");
    const result = await response.json();
    if (result.pending) {
      pollHenryResult(result.request_id, bounds.sessionId, metadata);
    } else {
      traceLifecycle("result_ready", {...metadata, request_id: result.request_id,
                                      status: result.result?.status || "completed"});
      if (result.result?.status !== "superseded" && result.reply) {
        queueNarration({reply: result.reply, requestId: result.request_id, metadata});
      }
    }
    return {status: result.pending ? "pending" : "pending_delivery", request_id: result.request_id};
  } catch (error) {
    traceControl("backend", "tool.unavailable", item.name);
    return {status: "unavailable", message: calendar
      ? "Family calendar unavailable." : "Henry could not accept the request."};
  }
}

async function completeResponsesCalls(delegationId, responseKey, calls, originalSession) {
  try {
    for (const item of calls) {
      if (!ready || voiceSessionId !== originalSession) return;
      if (responsesOutputIds.has(item.call_id)) continue;
      const result = await responsesTool(delegationId, item);
      if (!ready || voiceSessionId !== originalSession) return;
      const metadata = {...toolMetadata(delegationId, item.call_id), tool: item.name};
      traceLifecycle("tool_result", {...metadata, request_id: result.request_id,
                                     status: result.status});
      if (!send({type: "response.item.create", event_id: `tool-${crypto.randomUUID()}`,
                 item: {type: "function_call_output", call_id: item.call_id,
                        output: JSON.stringify(result)}})) return;
      responsesOutputIds.add(item.call_id);
      traceLifecycle("tool_output_sent", metadata);
    }
    if (ready && voiceSessionId === originalSession) {
      if (!send({type: "response.create", event_id: `continue-${crypto.randomUUID()}`})) return;
      traceLifecycle("response_continued", {delegation_id: delegationId, response_id: responseKey});
    }
  } catch (error) {
    responsesContinued.delete(responseKey);
    traceControl("backend", "response.continuation_failed", delegationId);
  }
}

function handleResponsesEvent(outer) {
  const delegationId = outer.delegation_id;
  const nested = outer.event;
  if (!delegationId || !nested || !responsesDelegations.has(delegationId)) return;
  if (nested.type === "response.created") {
    const state = responsesDelegations.get(delegationId);
    state.responseId = nested.response?.id || state.responseId;
    responsesCalls.set(delegationId, []);
    traceLifecycle("response_created", {delegation_id: delegationId, response_id: state.responseId});
  } else if (nested.type === "response.output_item.done") {
    const item = nested.item;
    if (item?.type !== "function_call" ||
        !["call_id", "name", "arguments"].every(key => typeof item[key] === "string")) return;
    const calls = responsesCalls.get(delegationId) || [];
    if (!calls.some(call => call.call_id === item.call_id)) {
      calls.push(item);
      traceLifecycle("tool_selected", {...toolMetadata(delegationId, item.call_id), tool: item.name});
    }
    responsesCalls.set(delegationId, calls);
  } else if (nested.type === "response.completed") {
    const state = responsesDelegations.get(delegationId);
    const calls = responsesCalls.get(delegationId) || [];
    const responseKey = nested.response?.id || state.responseId || calls.map(call => call.call_id).join(":");
    if (!calls.length || responsesContinued.has(responseKey)) return;
    traceLifecycle("response_completed", {delegation_id: delegationId, response_id: responseKey});
    responsesContinued.add(responseKey);
    completeResponsesCalls(delegationId, responseKey, [...calls], state.sessionId);
  }
}

async function start() {
  const token = tokenInput.value.trim() || localStorage.getItem(tokenKey) || "";
  if (!token) {
    document.querySelector("#pairingSettings").open = true;
    settingsDialog.showModal();
    status.textContent = "Pair this browser to start talking.";
    document.querySelector("#pairingFeedback").textContent = "Open a one-time pairing link from Henry, or paste your token here.";
    return;
  }
  localStorage.setItem(tokenKey, token);
  talk.disabled = true;
  talkLabel.textContent = "Connecting…";
  setVoiceState("connecting");
  status.textContent = "Connecting…";
  voiceSessionId = crypto.randomUUID();
  conversation = "";
  currentRole = "";
  handled.clear();
  transcriptFragments.length = 0;
  lastDelegationOffsetMs = -1;
  transcript.textContent = "";
  currentMessageText = null;
  transcriptEmpty.hidden = false;
  document.querySelector("#backendResult").textContent = "";
  document.querySelector("#backendResultCard").hidden = true;
  try {
    peer = new RTCPeerConnection();
    peer.ontrack = event => {
      audio.srcObject = new MediaStream([event.track]);
      audio.play().then(() => traceControl("player", "playing")).catch(() => {
        traceControl("player", "play_rejected");
        status.textContent = "Tap Start again to allow audio.";
      });
    };
    peer.onconnectionstatechange = () => {
      if (peer?.connectionState === "failed") cleanup("Voice connection failed.");
    };
    microphone = await navigator.mediaDevices.getUserMedia({
      audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}
    });
    microphone.getTracks().forEach(track => peer.addTrack(track, microphone));
    events = peer.createDataChannel("oai-events");
    const channel = events;
    events.onmessage = ({data}) => {
      if (events !== channel) return;
      const event = JSON.parse(data);
      if (handleProgressEvent(event)) return;
      traceControl("received", event.type, event.client_event_id || event.error?.client_event_id || event.event_id);
      if (event.type === "session.started") {
        ready = true;
        traceLifecycle("session_started");
        sessionStartedAt = lastActivityAt = Date.now();
        sessionTimer = setInterval(updateUsage, 1000);
        updateUsage();
        talk.disabled = false;
        talk.classList.add("live");
        talkLabel.textContent = "End";
        talk.setAttribute("aria-label", "End conversation");
        setVoiceState("live");
        mute.hidden = false;
        status.textContent = "Listening…";
        recoverResults().catch(error => { status.textContent = error.message || String(error); });
        recoveryTimer = setInterval(() => {
          recoverResults().catch(() => traceControl("backend", "result.recovery_failed"));
        }, 2000);
      } else if (event.type === "session.input_transcript.delta") {
        markActivity();
        recordTranscript("You", event);
        if (!muted) status.textContent = "Listening…";
      } else if (event.type === "session.output_transcript.delta") {
        markActivity();
        recordTranscript("Jarvis", event);
        status.textContent = muted ? "Microphone muted — Jarvis is speaking…" : "Jarvis is speaking…";
      } else if (event.type === "session.commentary.appended" && pendingNarrationEventId &&
                 event.client_event_id === pendingNarrationEventId) {
        finishNarration("completed").catch(error => {
          status.textContent = error.message || String(error);
        });
      } else if (event.type === "session.delegation.created") {
        markActivity();
        const id = event.delegation?.id;
        if (id && !handled.has(id)) {
          handled.add(id);
          const upperOffsetMs = Number.isFinite(event.offset_ms) ? event.offset_ms : null;
          const lowerOffsetMs = lastDelegationOffsetMs;
          if (upperOffsetMs !== null) lastDelegationOffsetMs = Math.max(lastDelegationOffsetMs, upperOffsetMs);
          const fallbackLatest = latestUserLine();
          responsesDelegations.set(id, {lower: lowerOffsetMs, upper: upperOffsetMs,
                                        fallbackLatest, sessionId: voiceSessionId,
                                        responseId: event.response_id});
          traceLifecycle("delegation_created", {delegation_id: id, response_id: event.response_id});
        }
      } else if (event.type === "response.event") {
        handleResponsesEvent(event);
      } else if (event.type === "session.closed") {
        cleanup("Conversation ended.");
      } else if (event.type === "error") {
        const message = event.error?.message || "GPT-Live session failed.";
        const clientEventId = event.client_event_id || event.error?.client_event_id;
        if (clientEventId && clientEventId === pendingNarrationEventId) {
          finishNarration("failed").catch(() => {});
          status.textContent = `Narration failed: ${message}`;
        } else if (!message.toLowerCase().includes("history compaction is disabled")) {
          cleanup(message);
        }
      }
    };
    events.onclose = () => { if (events === channel && !closing) cleanup("Disconnected."); };

    const offer = await peer.createOffer();
    await peer.setLocalDescription(offer);
    if (peer.iceGatheringState !== "complete") {
      await new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error("Timed out gathering connection details.")), 10000);
        peer.onicegatheringstatechange = () => {
          if (peer.iceGatheringState === "complete") { clearTimeout(timeout); resolve(); }
        };
      });
    }
    const sdp = peer.localDescription?.sdp;
    if (!sdp) throw new Error("Safari did not create a local voice offer.");
    const response = await fetch("/api/session", {
      method: "POST",
      headers: {"Authorization": `Bearer ${token}`, "Content-Type": "application/json"},
      body: JSON.stringify({sdp}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Session returned ${response.status}`);
    await peer.setRemoteDescription({type: "answer", sdp: result.transport.sdp});
  } catch (error) {
    cleanup(error.message || String(error));
  }
}

function stop(reason = "Conversation ended.") {
  if (!ready || closing) return;
  closing = true;
  talk.disabled = true;
  talkLabel.textContent = "Ending…";
  setVoiceState("ending");
  status.textContent = reason === "Conversation ended." ? "Ending…" : reason;
  send({type: "session.close"});
  setTimeout(() => { if (closing) cleanup(reason); }, 3000);
}

function closeImmediately() {
  if (ready) send({type: "session.close"});
  if (peer || microphone) cleanup("Conversation ended.");
}

talk.onclick = () => ready ? stop() : start();
mute.onclick = () => setMuted(!muted);
window.addEventListener("pagehide", closeImmediately);
