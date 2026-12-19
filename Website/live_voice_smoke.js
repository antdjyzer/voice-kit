#!/usr/bin/env node
// Optional real GPT Live/WebRTC smoke. Generated speech, read-only case, no tool stubs.
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const {spawn, spawnSync, execFileSync} = require("node:child_process");

const bridgeDir = path.join(__dirname, "..", "Bridge");
const chromeBinary = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const cases = JSON.parse(fs.readFileSync(path.join(bridgeDir, "delegation_test_cases.json"), "utf8"));
const name = process.argv[2] || "family_today";
const staging = process.argv.includes("--staging");
const auditPath = path.join(os.homedir(), staging
  ? "Library/Application Support/Jarvis/Staging/logs/bridge.jsonl"
  : "Library/Logs/Jarvis/bridge.jsonl");
const websiteUrl = staging ? "https://192.0.2.80:18776/" : "https://127.0.0.1:18766/";
const testCase = cases.find(item => item.name === name && item.voice_smoke === true);
if (!testCase) throw new Error(`No read-only voice smoke case named ${name}`);

function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }

async function until(check, timeoutMs, message) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const value = await check();
    if (value) return value;
    await delay(250);
  }
  throw new Error(message);
}

class Cdp {
  constructor(socket) {
    this.socket = socket;
    this.nextId = 0;
    this.pending = new Map();
    socket.addEventListener("message", event => {
      const message = JSON.parse(event.data);
      if (!message.id) return;
      const waiter = this.pending.get(message.id);
      if (!waiter) return;
      this.pending.delete(message.id);
      clearTimeout(waiter.timer);
      if (message.error) waiter.reject(new Error(`${waiter.method}: ${message.error.message}`));
      else waiter.resolve(message.result || {});
    });
  }

  send(method, params = {}, sessionId) {
    const id = ++this.nextId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`${method} timed out`));
      }, 10000);
      this.pending.set(id, {resolve, reject, timer, method});
      this.socket.send(JSON.stringify({id, method, params, ...(sessionId ? {sessionId} : {})}));
    });
  }

  close() { this.socket.close(); }
}

async function connect(url) {
  const socket = new WebSocket(url);
  await new Promise((resolve, reject) => {
    socket.addEventListener("open", resolve, {once: true});
    socket.addEventListener("error", reject, {once: true});
  });
  return new Cdp(socket);
}

function auditFor(clientId) {
  if (!fs.existsSync(auditPath)) return [];
  return fs.readFileSync(auditPath, "utf8").split("\n").flatMap(line => {
    try {
      const row = JSON.parse(line);
      return row.client_id === clientId ? [row] : [];
    } catch { return []; }
  });
}

async function main() {
  if (!fs.existsSync(chromeBinary)) throw new Error("Google Chrome is required for the voice smoke");
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), "jarvis-voice-smoke-"));
  const clientId = `delegation-test-${crypto.randomUUID()}`;
  let chrome, cdp;
  try {
    const speech = path.join(temporary, "speech.aiff");
    const wav = path.join(temporary, "speech.wav");
    const say = spawnSync("/usr/bin/say", ["-v", "Daniel (English (UK))", "-o", speech,
                                           testCase.utterance], {encoding: "utf8"});
    if (say.status !== 0) throw new Error(`Could not synthesize voice fixture: ${say.stderr.trim()}`);
    const convert = spawnSync("/opt/homebrew/bin/ffmpeg", ["-y", "-loglevel", "error",
      "-i", speech, "-ar", "48000", "-ac", "1",
      "-sample_fmt", "s16", wav], {encoding: "utf8"});
    if (convert.status !== 0) throw new Error(`Could not create WAV fixture: ${convert.stderr.trim()}`);
    const token = execFileSync("/usr/bin/security", ["find-generic-password", "-w", "-s",
      "ai.openclaw.jarvis-voice-bridge", "-a", "client-token"], {encoding: "utf8"}).trim();
    const profile = path.join(temporary, "chrome-profile");
    chrome = spawn(chromeBinary, [
      "--headless=new", "--no-first-run", "--no-default-browser-check",
      "--remote-debugging-port=0", `--user-data-dir=${profile}`,
      "--remote-allow-origins=*", "--ignore-certificate-errors",
      "--use-fake-ui-for-media-stream",
      "--autoplay-policy=no-user-gesture-required", "about:blank",
    ], {stdio: "ignore"});
    const activePort = await until(() => {
      const file = path.join(profile, "DevToolsActivePort");
      return fs.existsSync(file) ? fs.readFileSync(file, "utf8").trim().split("\n") : null;
    }, 15000, "Chrome did not open its debugging port");
    cdp = await connect(`ws://127.0.0.1:${activePort[0]}${activePort[1]}`);
    const target = await cdp.send("Target.createTarget", {url: "about:blank"});
    const attached = await cdp.send("Target.attachToTarget", {targetId: target.targetId,
                                                                flatten: true});
    const session = attached.sessionId;
    await cdp.send("Runtime.enable", {}, session);
    await cdp.send("Page.enable", {}, session);
    await cdp.send("Page.addScriptToEvaluateOnNewDocument", {source: `
      navigator.mediaDevices.getUserMedia = async () => {
        const context = new AudioContext();
        const destination = context.createMediaStreamDestination();
        window.__delegationTestAudio = {context, destination};
        return destination.stream;
      };`}, session);
    const evaluate = async expression => {
      const result = await cdp.send("Runtime.evaluate", {expression, returnByValue: true,
                                                         awaitPromise: true}, session);
      if (result.exceptionDetails) throw new Error("Browser script failed");
      return result.result?.value;
    };
    await cdp.send("Page.navigate", {url: websiteUrl}, session);
    await until(() => evaluate("Boolean(document.querySelector('#talk'))"), 15000,
                "Jarvis website did not load");
    await evaluate(`localStorage.setItem("jarvis-voice-token", ${JSON.stringify(token)});
                    localStorage.setItem("jarvis-voice-client-id", ${JSON.stringify(clientId)});
                    location.reload();`);
    await until(() => evaluate("Boolean(document.querySelector('#talk') && document.querySelector('#token').value)"),
                15000, "Jarvis website did not load its pairing token");
    await evaluate("document.querySelector('#talk').click()");
    const started = await until(() => auditFor(clientId).find(row => row.route === "voice_trace"
      && row.event === "session_started"), 35000, "GPT Live did not start the browser session");
    const sessionId = started.voice_session_id;
    const speechBase64 = fs.readFileSync(wav).toString("base64");
    await evaluate(`(async () => {
      const audio = window.__delegationTestAudio;
      if (!audio) throw new Error("WebRTC audio track was not created");
      await audio.context.resume();
      const bytes = Uint8Array.from(atob(${JSON.stringify(speechBase64)}), c => c.charCodeAt(0));
      const buffer = await audio.context.decodeAudioData(bytes.buffer);
      const source = audio.context.createBufferSource();
      source.buffer = buffer;
      source.connect(audio.destination);
      source.start();
      return {seconds: buffer.duration, track_state: audio.destination.stream.getAudioTracks()[0].readyState};
    })()`);
    try {
      await until(() => auditFor(clientId).some(row => row.route === "voice_trace"
        && row.voice_session_id === sessionId && row.event === "response_continued"),
      90000, "GPT Live did not complete a delegated tool call");
    } catch (error) {
      const browserState = await evaluate("({status: document.querySelector('#status')?.textContent, " +
        "transcript: document.querySelector('#transcript')?.textContent?.slice(0, 200)})")
        .catch(() => ({}));
      const events = auditFor(clientId).filter(row => row.route === "voice_trace").map(row => row.event);
      throw new Error(`${error.message}; browser=${JSON.stringify(browserState)}; trace=${events.join(',')}`);
    }
    const verified = spawnSync("/usr/bin/python3", [path.join(bridgeDir, "verify_voice_trace.py"),
      "--expected-tool", testCase.expected_tool, "--session-id", sessionId, "--audit", auditPath],
    {encoding: "utf8"});
    if (verified.status !== 0) throw new Error(`Trace verification failed: ${verified.stdout.trim()}`);
    const result = JSON.parse(verified.stdout);
    assert.equal(result.route, testCase.expected_route);
    if (testCase.expected_tool === "ask_henry") {
      await until(() => auditFor(clientId).some(row => row.route === "voice_trace"
        && row.voice_session_id === sessionId && row.event === "narration_ack"
        && row.request_id === result.request_id), 150000,
      "Henry's completed result was not narrated and acknowledged");
      const delivered = spawnSync("/usr/bin/python3", [path.join(bridgeDir, "verify_voice_trace.py"),
        "--expected-tool", testCase.expected_tool, "--session-id", sessionId, "--audit", auditPath,
        "--require-delivery"], {encoding: "utf8"});
      if (delivered.status !== 0) throw new Error(`Delivery verification failed: ${delivered.stdout.trim()}`);
    }
    await evaluate("document.querySelector('#talk').click()");
    console.log(JSON.stringify({ok: true, case: name, session_id: sessionId,
      selected_tool: result.tool, route: result.route, delegation_id: result.delegation_id,
      response_id: result.response_id, call_id: result.call_id,
      delivery_checked: testCase.expected_tool === "ask_henry"}));
  } finally {
    cdp?.close();
    if (chrome && chrome.exitCode === null) {
      chrome.kill("SIGTERM");
      await Promise.race([new Promise(resolve => chrome.once("exit", resolve)), delay(5000)]);
    }
    for (let attempt = 0; attempt < 5; attempt++) {
      try { fs.rmSync(temporary, {recursive: true, force: true}); break; }
      catch (error) { if (attempt === 4) throw error; await delay(200); }
    }
  }
}

main().catch(error => { console.error(JSON.stringify({ok: false, case: name,
  error: error.message})); process.exitCode = 1; });
