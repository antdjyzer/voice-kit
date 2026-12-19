// Private owner voice client. This is launched by the independent login service,
// never from an OpenClaw agent's exec tool. Credentials remain on this Mac.
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { GatewayClient } from '/opt/homebrew/lib/node_modules/openclaw/dist/plugin-sdk/gateway-runtime.js';

if (process.env.OPENCLAW_SHELL) throw new Error('Owner voice client cannot run inside an agent shell');
const chunks = [];
for await (const chunk of process.stdin) {
  chunks.push(chunk);
  if (chunks.reduce((n, x) => n + x.length, 0) > 262144) throw new Error('Oversized request');
}
const { method, params } = JSON.parse(Buffer.concat(chunks).toString('utf8'));
const staging = process.argv[2] === '--staging';
if (process.argv.length !== (staging ? 3 : 2)) throw new Error('Invalid voice environment');
const root = staging ? 'agent:codex:voice-echo-office-staging' : 'agent:codex:voice-echo-office';
const targets = new Set([root, ...[1,2,3].map(n => `${root}-read-${n}`)]);
if (!staging) targets.add('agent:codex:voice-echo-owner-probe');
const ownerAlert = !staging && method === 'chat.send' && params.sessionKey === 'agent:codex:main' &&
  typeof params.message === 'string' && params.message.startsWith('[Voice completion recovery alert; no action authority]') &&
  params.deliver === false && params.suppressCommandInterpretation === true;
if (!['chat.send', 'chat.history'].includes(method) || (!targets.has(params.sessionKey) && !ownerAlert)) throw new Error('Voice route denied');
const config = JSON.parse(await readFile(`${homedir()}/.openclaw/openclaw.json`, 'utf8'));
if (config.gateway?.auth?.mode !== 'token' || typeof config.gateway.auth.token !== 'string') throw new Error('Expected existing token authentication');
// History inspection gets a read-only connection, not the action admission scopes.
const requiredScope = method === 'chat.history' ? 'operator.read' : 'operator.admin';
let client;
try {
  const result = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Voice Gateway request timed out')), 25000);
    const finish = (fn, value) => { clearTimeout(timer); fn(value); };
    client = new GatewayClient({
      url: `ws://127.0.0.1:${config.gateway.port || 18789}`,
      token: config.gateway.auth.token,
      clientName: 'cli', mode: 'cli', clientDisplayName: 'Henry Office owner voice client',
      // Require explicit local operator approval before enabling this ingress.
      // The SDK authenticates/pairs and the Gateway validates these scopes.
      scopes: method === 'chat.history' ? ['operator.read'] : ['operator.admin', 'operator.read', 'operator.write'],
      onHelloOk: async hello => {
        if (!hello.auth?.scopes?.includes(requiredScope)) return finish(reject, new Error('Requested scope was not granted'));
        try { finish(resolve, await client.request(method, params, {timeoutMs: 20000})); }
        catch (error) { finish(reject, error); }
      },
      onConnectError: error => finish(reject, error),
    });
    client.start();
  });
  process.stdout.write(JSON.stringify(result));
} catch (error) {
  // No exception stack, request text, or credential material in service logs.
  process.stderr.write('Authenticated voice Gateway request failed\n');
  process.exitCode = 1;
} finally {
  client?.stop();
}
