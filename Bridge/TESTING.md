# Jarvis delegation test suite

See [Family calendar scenarios](../docs/FAMILY-CALENDAR.md) for written conversations and follow-ups.

Run from the Jarvis checkout. The single command is:

```sh
/usr/bin/python3 Bridge/run_delegation_tests.py
```

The default run is offline and never calls OpenAI, Family calendar, OpenClaw,
or Home Assistant. It uses an isolated SQLite ledger, a temporary HTTP server,
synthetic Family events, and replayed browser events. A failure exits nonzero.

| Seam | Gate | What it proves |
| --- | --- | --- |
| Session configuration | Bridge unit tests | GPT Live requests delegated Responses tools and passes SDP through. |
| Tool selection | `--provider` | The real Responses model picks the expected function from shared cases. No function runs. |
| Browser event loop | Node replay | One completed call produces one tool output and continuation; IDs reach HTTP and trace records. |
| Calendar read | HTTP + cache tests | Auth, miss, hit, five-minute expiry, London date handling, and correlation IDs. |
| Henry admission and delivery | Isolated ledger test | One admission despite duplicate calls, verified result polling, ID retention, and ACK. |
| Synchronous home commands | [Mocked executor and temporary receipts](test_henry_admission.py) | Concurrent retries, ACK and restart preserve one execution. Conflicting requests are rejected and interrupted actions stay unverified. |
| Local HTTPS | [Disposable certificate chains](test_bridge_tls.py) | Strict server validation, unchanged keys across migration, repeat installs and recovery from incomplete files. |
| Spoken website path | `--voice` | Generated speech reaches GPT Live and the chosen read-only tool, then the audit chain is verified. |

Cases live in `delegation_test_cases.json`. Add a case there for each new tool routing
rule, then add a focused synthetic endpoint test for its effects. Set
`voice_smoke: true` only for read-only cases safe to run against live services.

## Offline gates

```sh
/usr/bin/python3 Bridge/run_delegation_tests.py
```

These check authenticated metadata ingestion, ID persistence, browser handling of
nested Responses events, duplicate completion suppression, tool output and
continuation, Henry result delivery, and recovery after a new session. The
browser test replays provider events; it does not ask a model to choose a tool.

## Real Responses tool choice

```sh
/usr/bin/python3 Bridge/run_delegation_tests.py --provider
/usr/bin/python3 Bridge/run_delegation_tests.py --provider --repeat 3
/usr/bin/python3 Bridge/run_delegation_tests.py --provider --case family_today
```

The probe uses the same model, instructions, and tool definitions as
the website configuration in `Shared/voice/`. It sends the selected text cases to the
Responses API and checks the returned function name and daily agenda arguments. It does **not** execute
`family_calendar` or `ask_henry`. Repeat it after a prompt/model change; use
`--repeat 3` when checking selection consistency. This checks the delegated
model directly, not GPT Live's handoff or browser WebRTC.
On 22 November 2026, one run selected the expected function in all four cases
(3.1 s, 2.7 s, 1.0 s, and 0.9 s respectively). This is one sample per case,
not a reliability estimate.

## Spoken website path

The automated read-only smoke uses macOS speech synthesis as a fake microphone
in headless Chrome. It checks that the deployed bridge, session configuration,
calendar reader, and JavaScript have the same hashes as the checkout before
starting. It needs the running website, Chrome, `say`, `ffmpeg`, the local
pairing token, and working OpenAI and Family credentials. It calls the real
Family calendar but never changes calendar or home state.

```sh
/usr/bin/python3 Bridge/run_delegation_tests.py --voice
```

The `calendar_tomorrow` case is also read-only and exercises the direct Family reader:

```sh
/usr/bin/python3 Bridge/run_delegation_tests.py --voice --case calendar_tomorrow
# After this branch is installed on staging:
node Bridge/live_voice_smoke.js calendar_tomorrow --staging
```

For other routing or physical audio playback, use a manual
website session and the metadata verifier below. The automated smoke validates
the provider and application events, not sound heard through a speaker.

Start a fresh website voice session for each case, then speak one request:

1. “What’s on my Family calendar today?” → `family_calendar` with start `today`.
2. “What’s on my calendar tomorrow?” → `family_calendar` with start `tomorrow`.
3. “What’s the weather today?” → `ask_henry`.

After the call completes, check the saved metadata chain:

```sh
/usr/bin/python3 verify_voice_trace.py --expected-tool family_calendar
/usr/bin/python3 verify_voice_trace.py --expected-tool ask_henry --require-delivery
```

The verifier defaults to the latest traced session; pass `--session-id ID` to
check an older one. It requires exactly one selected tool, matching
`delegation_id`, `response_id`, and `call_id` on the browser trace and bridge
endpoint, one tool output, and one Responses continuation. The Henry delivery
option also checks result readiness or recovery and narration acknowledgment,
including when recovery happens in a later website session. The bridge stores
the call mapping beside its existing web results and removes it on result ACK.

The new `voice_trace` records contain identifiers, event names, tool names,
request IDs, and statuses. They contain no transcript, calendar events, tool
arguments, or credentials. Existing bridge audit routes have their established
logging behavior. Audio playback still requires listening to the website;
the verifier confirms provider and application events, not what a speaker
physically played.

Earlier source checkpoints remain in Git history. The running bridge reports Responses;
the installed bridge and JavaScript hashes match source. An authenticated
Family calendar read with synthetic delegation, response, and call IDs
returned successfully, and the deployed audit recorded the same three IDs.
