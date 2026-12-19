// Focused browser protocol test. No microphone, network, or production state.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const crypto = require("node:crypto");
const path = require("node:path");

const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {
    dataset: {}, style: {}, hidden: false, textContent: "", content: "",
    scrollHeight: 0, scrollTop: 0, clientHeight: 0, children: [],
    classList: {add() {}, remove() {}, toggle() {}},
    setAttribute() {}, removeAttribute() {}, addEventListener() {},
    append() {}, close() {}, showModal() {},
  });
  return elements.get(selector);
}
const storage = new Map();
storage.set("former-voice-token", "test-token");
storage.set("former-voice-client-id", "old-client-id");
const sent = [];
const calls = [];
let calendarFails = false;
const steps = [3, 3, 2, 10, 4, 5];
const fetch = async (url, options = {}) => {
  calls.push([url, options]);
  if (url === "/build.json") return {ok: true, status: 200,
    json: async () => ({component: "website", build_id: "20000101T000000000000Z-aaaaaaaaaaaa",
                      built_at: "2026-11-22T22:16:59Z"})};
  if (url === "/api/trace" || url === "/api/results/ack") return {ok: true, status: 200};
  if (url === "/api/calendar/query") return {
    ok: !calendarFails, status: calendarFails ? 503 : 200,
    json: async () => calendarFails ? {error: "Family calendar is unavailable"}
      : {result: {source: "family", from: JSON.parse(options.body).start === "tomorrow" ? "2026-11-23" : "2026-11-22", events: [], cache_hit: true, elapsed_ms: 1}},
  };
  if (url === "/delegate") return {
    ok: true, status: 202,
    json: async () => ({pending: true, request_id: "job-1"}),
  };
  if (url.startsWith("/api/results?") && !url.includes("request_id=")) return {
    ok: true, status: 200,
    json: async () => ({results: [{request_id: "job-2", status: "completed",
      reply: "Recovered result.", delegation_id: "delegation-old",
      response_id: "response-old", call_id: "call-old"}]}),
  };
  if (url.startsWith("/api/results?") && steps.length) return {
    ok: true, status: 200,
    json: async () => ({pending: true, request_id: "job-1",
      result: {status: "waiting", progress: {done: steps.shift(), total: 10}}}),
  };
  if (url.startsWith("/api/results?")) return {
    ok: true, status: 200,
    json: async () => ({pending: false, request_id: "job-1", reply: "Verified result.",
                        result: {status: "completed"}}),
  };
  throw new Error(`Unexpected fetch: ${url}`);
};
const context = vm.createContext({
  document: {querySelector: element, querySelectorAll: () => [], createElement: element,
             documentElement: {dataset: {}}},
  window: {isSecureContext: true, matchMedia: () => ({matches: false, addEventListener() {}}),
           addEventListener() {}},
  localStorage: {getItem: key => storage.get(key) || null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: key => storage.delete(key), key: index => [...storage.keys()][index] || null,
    get length() {return storage.size;}},
  location: {hash: "", hostname: "localhost"},
  crypto, fetch, URLSearchParams,
  setTimeout: (callback, _delay) => setTimeout(callback, 0),
  clearTimeout, setInterval, clearInterval, console,
});
vm.runInContext(fs.readFileSync(path.join(__dirname, "public/app.js"), "utf8"), context);
context.globalSent = sent;
vm.runInContext(`
  voiceSessionId = "session-1";
  ready = true;
  events = {readyState: "open", send: message => globalSent.push(JSON.parse(message))};
  responsesDelegations.set("delegation-1", {lower: -1, upper: 1000,
    fallbackLatest: "What's on my calendar today?", sessionId: "session-1"});
`, context);

async function main() {
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.match(element("#buildInfo").textContent, /Build aaaaaaaa · 22 Nov 2026/);
  assert.equal(storage.get("jarvis-voice-token"), "test-token");
  assert.equal(storage.get("jarvis-voice-client-id"), "old-client-id");
  assert.equal(storage.has("former-voice-token"), false);
  assert.equal(storage.has("former-voice-client-id"), false);
  // Reuse the same lexical context for assertions and event delivery.
  const run = source => vm.runInContext(source, context);
  run(`responsesDelegations.set("delegation-1", {lower: -1, upper: 1000,
    fallbackLatest: "What's on my calendar today?", sessionId: "session-1"});`);
  for (const start of ["today", "tomorrow"]) {
    const args = {view: "agenda", start, end: "", title: "", after: "", before: "", ref: ""};
    const item = {name: "family_calendar", call_id: start, arguments: JSON.stringify(args)};
    const result = await run(`responsesTool("delegation-1", ${JSON.stringify(item)})`);
    assert.equal(result.status, "completed");
    assert.equal(result.source, "family");
    assert.equal(result.from, start === "tomorrow" ? "2026-11-23" : "2026-11-22");
    const requests = calls.filter(([url, opts]) => url === "/api/calendar/query" &&
      opts.headers["X-Voice-Call-Id"] === start);
    assert.equal(requests.length, 1);
    assert.deepEqual(JSON.parse(requests[0][1].body), args);
  }
  const query = {view: "find", start: "", end: "", title: "dentist", after: "", before: "", ref: ""};
  const request = {name: "family_calendar", call_id: "range-1", arguments: JSON.stringify(query)};
  const range = await run(`responsesTool("delegation-1", ${JSON.stringify(request)})`);
  assert.equal(range.status, "completed");
  const rangeCalls = calls.filter(([url, opts]) => url === "/api/calendar/query" && opts.headers["X-Voice-Call-Id"] === "range-1");
  assert.equal(rangeCalls.length, 1);
  assert.deepEqual(JSON.parse(rangeCalls[0][1].body), query);
  assert.equal(rangeCalls[0][1].headers["X-Voice-Call-Id"], "range-1");
  assert.equal(rangeCalls[0][1].headers["X-Voice-Session-Id"], "session-1");
  assert(!calls.some(([url, options]) => url === "/api/trace" && options.body.includes("dentist")));
  const injected = await run(`responsesTool("delegation-1", ${JSON.stringify({...request, name: "ask_henry"})})`);
  assert.equal(injected.status, "unavailable");
  assert(!calls.some(([url]) => url === "/delegate"));
  calendarFails = true;
  const failed = await run(`responsesTool("delegation-1", {
    name: "family_calendar", call_id: "call-failed", arguments: "{}"})`);
  assert.equal(failed.status, "unavailable");
  calendarFails = false;

  run(`handleResponsesEvent({type:"response.event", delegation_id:"delegation-1",
    event:{type:"response.created", response:{id:"response-1"}}});`);
  run(`handleResponsesEvent({type:"response.event", delegation_id:"delegation-1",
    event:{type:"response.output_item.done", item:{type:"function_call",
      name:"family_calendar", call_id:"call-1", arguments:"{}"}}});`);
  const completed = `handleResponsesEvent({type:"response.event", delegation_id:"delegation-1",
    event:{type:"response.completed", response:{id:"response-1"}}});`;
  run(completed);
  run(completed);
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(sent.filter(event => event.type.startsWith("response.")).map(event => event.type),
                   ["response.item.create", "response.create"]);
  assert.equal(JSON.parse(sent[0].item.output).source, "family");
  const trace = event => calls.filter(([url]) => url === "/api/trace")
    .map(([, options]) => JSON.parse(options.body)).find(record => record.event === event);
  assert.deepEqual([trace("tool_selected").delegation_id,
                    trace("tool_selected").response_id,
                    trace("tool_selected").call_id,
                    trace("tool_selected").tool],
                   ["delegation-1", "response-1", "call-1", "family_calendar"]);
  assert.equal(trace("tool_output_sent").call_id, "call-1");
  const calendarRequest = calls.find(([url, options]) => url === "/api/calendar/query" &&
    options.headers["X-Voice-Call-Id"] === "call-1");
  assert.equal(calendarRequest[1].headers["X-Voice-Response-Id"], "response-1");

  run(`responsesDelegations.set("delegation-2", {lower: 1000, upper: 2000,
    fallbackLatest: "Turn off the office lights", sessionId: "session-1",
    responseId: "response-2"});`);
  const henry = await run(`responsesTool("delegation-2", {
    name: "ask_henry", call_id: "call-henry", arguments: "{}"})`);
  assert.equal(henry.status, "pending");
  assert.equal(henry.message, undefined);
  assert.equal(JSON.parse(calls.find(([url]) => url === "/delegate")[1].body).latest,
               "Turn off the office lights");
  const henryBody = JSON.parse(calls.find(([url]) => url === "/delegate")[1].body);
  assert.equal(henryBody.delegation_id, "delegation-2");
  assert.equal(henryBody.response_id, "response-2");
  assert.equal(henryBody.call_id, "call-henry");
  for (let i = 0; i < 100 && !run("pendingNarrationEventId"); i++) {
    await new Promise(resolve => setTimeout(resolve, 2));
  }
  const speech = sent.filter(event => event.type === "session.commentary.append");
  assert.deepEqual(speech.map(event => event.content), ["Step 3 of 10 is done. Still working.", "Verified result."]);
  assert.match(speech[0].event_id, /^progress-/);
  const quiet = sent.filter(event => event.type === "session.thinking.append");
  assert.deepEqual(quiet.map(event => event.content), ["Step 4 of 10 is done. Still working."]);
  assert.equal(quiet[0].delegation_id, null);
  assert.equal(run("pendingProgress.size"), 2);
  context.stepId = speech[0].event_id;
  context.quietId = quiet[0].event_id;
  assert.equal(run('handleProgressEvent({type:"session.thinking.appended",client_event_id:stepId})'), false);
  assert.equal(run('handleProgressEvent({type:"error",error:{client_event_id:stepId}})'), true);
  assert.equal(run('handleProgressEvent({type:"session.thinking.appended",client_event_id:quietId})'), true);
  assert.equal(run("pendingProgress.size"), 0);
  assert.equal(run("ready"), true);
  assert.equal(calls.filter(([url]) => url === "/delegate").length, 1);
  assert.equal(run("pendingNarrationEventId"), speech[1].event_id);
  assert.equal(calls.filter(([url]) => url === "/api/results/ack").length, 0);
  assert.equal(sent.find(event => event.type === "session.commentary.append").delegation_id, null);
  const resultReady = calls.filter(([url]) => url === "/api/trace")
    .map(([, options]) => JSON.parse(options.body)).find(record => record.event === "result_ready");
  assert.deepEqual([resultReady.delegation_id, resultReady.response_id,
                    resultReady.call_id, resultReady.request_id],
                   ["delegation-2", "response-2", "call-henry", "job-1"]);
  await run(`finishNarration("completed")`);
  const narrationAck = calls.filter(([url]) => url === "/api/trace")
    .map(([, options]) => JSON.parse(options.body)).find(record => record.event === "narration_ack");
  assert.equal(narrationAck.call_id, "call-henry");
  await run(`recoverResults()`);
  const recovered = calls.filter(([url]) => url === "/api/trace")
    .map(([, options]) => JSON.parse(options.body)).find(record => record.event === "result_recovered");
  assert.deepEqual([recovered.delegation_id, recovered.response_id,
                    recovered.call_id, recovered.request_id],
                   ["delegation-old", "response-old", "call-old", "job-2"]);
  console.log("Website Responses tool loop passed");
}
main().catch(error => { console.error(error); process.exitCode = 1; });
