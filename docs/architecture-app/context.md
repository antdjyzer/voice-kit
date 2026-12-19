# How a turn travels through Jarvis

```mermaid
flowchart LR
  Admin[Local editor] --> Policy[Shared voice policy]
  Policy --> Bridge
  Policy --> Adapter[Echo adapter]
  Browser -->|session and tool calls| Bridge
  Browser <-->|WebRTC audio| Live[OpenAI Live]
  Android --> Proxy --> Adapter
  Controller[External Echo controller] --> Adapter
  Adapter <--> Live
  Bridge --> Tools[Authorised routes]
  Adapter --> Tools
  Tools --> Calendar[Calendar and cached reads]
  Tools --> HA[Home Assistant]
  Tools --> Jobs[Durable jobs]
  Jobs --> Relay[Owner relay]
  Relay --> Agent[OpenClaw]
  Jobs --> Results[Result delivery]
  Results --> Browser
  Results --> Adapter
```

## Conversation and permissions

The browser sends an SDP offer to Bridge/jarvis_voice_bridge.py. The bridge authenticates the device, compiles the session and exchanges the offer with the provider. [Website/public/app.js](../../Website/public/app.js) handles WebRTC and tool events. The [website](../../Website/) and [Bridge](../../Bridge/) can be released independently on a full installation. The long-lived API key stays on the server. Android uses Android/proxy.py and the Echo path. Echo/adapter.py handles streaming audio for an external controller.

Shared/voice/access.py resolves a credential to a device, environment and profile. A browser-supplied client ID cannot establish identity. The shared credential uses household permissions. Only the owner profile with ask_henry enabled may delegate. A paired device grants its capabilities to anyone speaking nearby. Admin/server.py writes policy files locally. Restart services to reload them.

## Three requests to trace

1. **“What is on tomorrow?”** The calendar tool uses Shared/voice/family.py and the calendar reader. Follow-ups use session references. Other cached sources use Shared/fast_tools and have their own freshness checks. Keep personal readers disabled until configured.
2. **“Dim the office lights to 50%.”** An authorised command can be recognised locally. Inspect Shared/light_commands.py, the bridge room table and Echo/light_executor.py before permitting writes. Replace all sample mappings. Shared/fast_home.py accepts HA_URL and HA_TOKEN. Use a dedicated test light and check state after execution. An uncertain outcome must not be replayed blindly.
3. **“Investigate this and report back.”** Agent work can outlive the audio turn. Follow Shared/voice_jobs.py, Echo/durable_jobs.py and Echo/relay.py. A pending receipt means admission only. Result delivery and acknowledgement are separate. Interrupting speech does not cancel admitted work. Keep SQLite state, traces and transcripts private.

## Runtime dependencies

Browser jobs and strict light commands use the same per-environment Echo/delegations.sqlite3 ledger as the adapter. Keep the Echo worker running even without a physical speaker. Other supported browser commands use synchronous fast_home. Android and the speaker compete for a single active adapter connection. The owner relay uses a local socket, a spool and owner_gateway.mjs. Three workers handle parallel reads and one serializes actions.

## Bringing Hermes

Henry is the sample agent name. The included relay uses OpenClaw sessions. Start with the tool-free demo. For Hermes, inspect Echo/relay.py and the owner services, then implement a transport for your installed Hermes interface. Preserve request IDs, conversation isolation, read-only constraints, timeout handling and correlated completion. Test with a fake backend first, including duplicate delivery, restart and a denied household request. Keep Home Assistant writes disabled until verified. No Hermes adapter is bundled.

## Deployment boundary

Deploy contains reference staging and live layouts. Device credentials, job stores, TLS material and service accounts must be separate. Never expose the raw bridge or editor to the internet. Run the local demo for evaluation. Production installation needs site-specific networking, pairing, service supervision and provider access.

## Access review

- Both Guest and Household have Family calendar read access in the sample. Remove that permission before pairing shared devices if events must stay private.
- Browser results are partitioned by authenticated identity. Owner Echo and Android endpoints share an office delivery queue. The next connected owner endpoint can receive a retained answer from the other device. Keep both in a trusted space or isolate their queues before use.
- Echo/owner_gateway.mjs requests operator.admin for chat.send. Review and authorise that separately on your own gateway. Read-worker prompts guide behaviour without enforcing backend isolation. Enforce least privilege at the backend and keep admin authority away from shared rooms.
- The optional architecture chat uses a separate relay session and local history. Open index.html directly for the offline diagram. Keep the server disabled until its host, route permissions and private access are configured.
