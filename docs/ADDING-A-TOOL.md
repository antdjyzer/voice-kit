# Add or extend a Jarvis tool

Start with the request that should change and the similar requests that
must keep working. Follow a turn from the live voice model (GPT Live) to
the tool selection model (Luna), then through the handler and back to the
client. A correct handler can still produce a poor experience if the model
never calls it, selects a competing tool or loses the reply.

**Start offline.** The [website demo](../Bridge/demo.py) disables all tools.
Use the mocked Bridge and Echo tests below to exercise real dispatch code
with fictional data. Only enable live checks in your own private installation.
Henry is the sample OpenClaw agent. The [system walkthrough](architecture-app/context.md)
shows which services each route needs.

| If you're changing… | Start here |
| --- | --- |
| A feature of an existing tool | Keep its name and permission if the scope still fits. [Write a pair of evals](#add-routing-evals) that distinguish old and new behaviour. |
| A new source, permission or action | Fill in the contract below. [Choose the route](#choose-the-route) and walk through the [new tool example](#example-of-a-new-tool). |
| Only the words that trigger a tool or how it answers | [Find the responsible prompt](#which-prompts-to-edit). Compare tool choice **and** the final answer on the same examples before and after. |

Then [implement the change](#implement-the-change), [test each seam](#test-each-seam)
and [verify the installed paths](#stage-deploy-and-accept). Run commands
from the repository root in the [offline test environment](../AGENTS.md#full-offline-suite).

## Copy this contract into the change description

Use synthetic examples and configuration keys. Keep real names, device
identifiers, transcripts, tokens, audit files and service addresses out
of the issue, pull request and test fixtures.

```text
Name and user request examples:
Read or write, source owner and permission to use it:
Profiles, example device aliases and environments:
Affected surfaces (direct website, embed, Echo, Android):
Exact data scope (calendar, child, account, date, timezone):
Inputs, strict JSON schema and server-side validation:
Output schema, provenance, freshness limit, and unavailable/stale result:
Requests that should use it, use another tool, or need no tool:
Required clarification or confirmation before a write:
Idempotency key, durable receipt and how to verify completion:
Private data allowed in model output, audit metadata, and UI:
Source fixture, model-choice cases, protocol replay, live read-only case:
Affected build components, test environment, rollback plan:
```

Write at least one **positive**, one **near-miss**, one **unavailable**, and one
**repeat/duplicate** example. For a write, include an ambiguous request, a
permission denial, and a restart or timeout after admission. Define what the
tool can prove. Only a successful read can establish that a list is empty.

## Choose the route

| Route | Example | When to choose it |
| --- | --- | --- |
| Extend a direct read | [`family_calendar`](FAMILY-CALENDAR.md#query-contract) supports agenda, search, next event and detail under one permission. | Same source, access and read-only guarantees. Keep old arguments and follow-ups working. A new way of asking may only need a prompt and eval. |
| New direct read | Follow the Family pattern for a separate source such as a dated school timetable. | The lookup needs its own scope or permission and can complete during the turn. Bypass the job ledger. |
| Existing owner workflow | `ask_henry` takes the original request. The website can route it to `voice_worker`, `light` or synchronous `fast_home`. | Work already covered by Henry's permissions, including long tasks, mixed requests and writes. A queued receipt cannot prove completion. |
| Local fast tool | [`school.get_day`](fast-tools.md#contracts) can serve an admitted Echo request from a configured projection. | Optimise a supported read behind `ask_henry`. Adding a catalog entry here leaves both models' function lists and the website unchanged. |
| New structured write | A dedicated handler with its own persisted receipt and verified delivery. | Define confirmation, admission, conflict, timeout and recovery behaviour first. Never turn a read permission into write access. |

First check the [profile and device inventory](../Shared/voice/profiles.json).
An allowlist applies across interfaces. Only the `owner` profile with `ask_henry`
enabled can use Henry. If no allowed tool covers a request, explain the
limitation. Enforce the same limits at the backend.
With no enabled tools, omit delegation. Treat every speaker on a device
as having that device's access.

“What have I got on tomorrow?” selects `family_calendar` with `view=agenda`
and `start=tomorrow` for **Family only**, using London dates. Ask for
clarification when needed. A failed, ambiguous or disabled Family lookup
must never trigger `ask_henry`. For a nearby example, “What’s the weather
tomorrow?” also contains a date but needs the weather source.

Keep quick reads silent until the answer. Check that an earlier reply
cannot answer a new relative-date question. Warm today and tomorrow only
when the profile has Family access. One query covers both on a cold cache.

Do not expose credentials, arbitrary file paths, user-chosen scopes, or
raw URLs as model arguments.

### Examples for an owner device with Henry enabled

| Request | Sensible first route | Source and boundary to check |
| --- | --- | --- |
| “Add milk to my shopping list” | Use `ask_henry` for a permitted write. | Confirm the target list, persist one request ID before mutation and read back the item or report uncertainty. Use a fake list in tests. |
| “What's the next lesson on my timetable?” | Currently `ask_henry`. A future direct read would need a current dated EduLink projection. | [Timetable reader](../Shared/fast_tools/guest_source.py) and `school.get_day` show the source shape. Define “next” in London time. Never extrapolate a stale timetable. |
| “How much spelling practice did the assigned pupil complete today?” | Currently `ask_henry`. A future direct read could return verified spelling evidence. | Keep attempts, correctness, source date and observation time from the [homework reader](../Shared/fast_tools/student_source.py). An unavailable source cannot prove zero activity. A 403 from the separate TTRS source means unavailable. |

The homework refresh worker expects collectors in a configured OpenClaw
workspace. The [bundled readers](../Shared/readers/README.md) include
synthetic sample data. Verify the source, path and permissions in each
consuming build before offering a live lookup.

## Trace the current paths before editing

```mermaid
flowchart LR
  W[Direct website] --> B[Browser Responses handler]
  P[Optional portal embed] --> W
  B --> H[Authenticated Bridge endpoint]
  H --> F[Direct Family reader]
  H --> S[Synchronous home controls]
  H --> R[Durable ledger]
  E[Echo speaker] --> A[Echo adapter Responses handler]
  D[Android app] --> T[Tablet TLS proxy] --> A
  A --> F
  A --> R
  R --> O[Owner relay and OpenClaw Henry]
```

An optional embedding portal uses the same [browser client](../Website/public/) and Bridge
API as the direct website. Test iframe permissions, secure context,
microphone access, pairing and browser storage in the host portal. If a
separate calendar widget uses `family-publisher`, check that snapshot
independently of the voice reader. The kit does not include a portal.

Android sends audio through the tablet proxy to the Echo adapter. The proxy
supplies its upstream credential. Verify the tablet's upstream identity before
testing a profile. A backend-only change normally leaves the APK,
proxy and EchoMuse overlay unchanged. The Bridge and Echo both consume
shared voice policy, including for profiles assigned to only one interface.

## Add routing evals

Write down the expected function, arguments and answer **before** tuning
the prompt. [Compare the existing cases](#compare-model-choices-across-tools)
before and after with the same [models](../Shared/voice/models.json),
profiles and fixtures. Keep old cases unless the contract deliberately
changes. Explain any changed expectation in review.

### Example of a new tool

Consider a proposed `school_day` function for one pupil. Its direct read
would be separate from the existing `school.get_day` fast tool behind Henry.

1. Start with a fictional timetable. Accept only `day` (`today` or
   `tomorrow`). Resolve the pupil from trusted configuration. Reject a
   supplied `child`. A stale or missing feed cannot prove a day off.
2. Give Luna a precise description, for example “Read the assigned pupil's
   timetable for today or tomorrow. Excludes Family plans, homework and
   sending messages.” Test with the competing tools still enabled.
3. For “What's my first lesson tomorrow?” expect `school_day`,
   `{"day":"tomorrow"}`, one read and a verified lesson. Keep “What have I
   got on tomorrow?” with Family and “Email me my timetable” with the
   authorised owner workflow. Use a fake sender.
4. Add a test with the timetable permission removed. Its description
   should disappear and forged calls on both paths should reach neither
   source nor job queue.

### Example of extending an existing tool

Suppose you're teaching Family search to distinguish “next” from a request
for any matching appointment. Start with the fictional calendar in
[tests B1 and B2](FAMILY-CALENDAR.md#written-tests--details-and-changes).

| Request | Expected choice | What else must hold |
| --- | --- | --- |
| “When's the **next** dentist appointment?” | `family_calendar`, `view=next`, `title=dentist` | Give Sam's 17 March appointment. “Where?” refers to that event. |
| “When's the dentist appointment?” | `family_calendar`, `view=find`, `title=dentist` | Offer both dates. “Jo's” selects 24 March. |
| “What’s the **weather** tomorrow?” | `ask_henry` only with owner access | A date alone must not trigger the Family reader. |
| “Where is it?” in a fresh session | Ask which event | No lookup using a reference from another session. |

### Add a single-turn case

Both [Bridge](../Bridge/probe_model_choice.py) and
[Echo](../Echo/probe_echo_model_choice.py) use
[`Bridge/delegation_test_cases.json`](../Bridge/delegation_test_cases.json).
Append an object like this to its array. Pair it with the existing
`family_dentist` row and add `"expected_arguments": {"view": "next", "title": "dentist"}`
to that row to catch a swap between the two views.

```json
{
  "name": "dentist_choices",
  "utterance": "When's the dentist appointment?",
  "expected_tool": "family_calendar",
  "expected_arguments": {"view": "find", "title": "dentist"},
  "expected_route": "family_calendar",
  "voice_smoke": false
}
```

- Use a unique `name` and a synthetic `utterance`. Both loaders reject an
  `expected_tool` until you [register the name](#implement-the-change) in
  `HANDLERS`. Both probes require exactly one function call. Put no-call,
  clarification and multi-turn expectations in conversation tests.
- `expected_arguments` is optional. Both probes drop **all falsy values**
  from the returned arguments, then compare the entire remaining object.
  Omit unused Family strings here. Test the [complete request](FAMILY-CALENDAR.md#query-contract)
  separately, especially if `false`, `0` or an empty value matters.
- `expected_route` is the Bridge audit route, such as `family_calendar`
  or `voice_worker`. The browser voice smoke checks it. The model probes
  never reach the endpoint.
- Start with `voice_smoke: false`. Only opt in a safe read after checking
  the installed handler, credentials and [trace verifier](#stage-deploy-and-accept).
  A true flag permits a real call. Keep writes out of voice smoke tests.

For a new name, update the [exact set of covered tools](../Bridge/test_model_choice.py)
and the [two-entry catalog fixture](../Bridge/test_voice_profiles.py).
Pin important old and new pairs in
[Echo's case tests](../Echo/test_echo_model_choice.py). Check both loaders
and mocked provider requests offline.

```sh
python3 -m unittest discover -s Bridge -p test_model_choice.py -q
python3 -m unittest discover -s Echo -p test_echo_model_choice.py -q
```

### Check the result and the next turn

Pair a routing case with a deterministic test. In
[`test_family_queries.py`](../Bridge/test_family_queries.py), use `fixture()`,
`NOW` and `args()` to check the selected events, status and follow-up
reference. Repeat with a missing event, an expired cache and a fresh
session. For another source, inject its own clock and fictional records.

**Check the route even when the model chose correctly.** For example,
`office_lights_status` expects `ask_henry`. In
[`HomeReceiptTests`](../Bridge/test_henry_admission.py), pass the case's
`utterance` as `latest` to `self.request` and compare the returned `route`
with `expected_route`. The mocked Bridge takes `fast_home` for that wording.
The sample currently lists `voice_worker`. Neither choice probe catches
this discrepancy and this case has voice smoke disabled. A contributor
can reproduce it without credentials by adding this test to
`HomeReceiptTests`. The fixture replaces the home executor with a mock.

```python
def test_status_route_matches_case(self):
    from probe_model_choice import load_cases
    case = next(c for c in load_cases() if c["name"] == "office_lights_status")
    status, result = self.request(body=dict(self.body, latest=case["utterance"]))
    self.assertEqual(status, 200)
    self.assertEqual(result["route"], case["expected_route"])
```

Run `python3 -m unittest discover -s Bridge -p test_henry_admission.py -q`.
The new assertion should fail with the bundled case. If your intended
behaviour is a synchronous status check, set `expected_route` to
`fast_home` for this case in your copy and rerun. If the request must be
queued, change the routing logic instead. Keep the assertion to protect
that decision.

For a written Family eval, add the turns under one ID in
[`CASES`](../Bridge/probe_family_conversations.py), document the expected
facts in [Family acceptance](FAMILY-CALENDAR.md#acceptance-and-verification)
and use the same ID in the offline test. The written probe uses a real
model with a fake Family source. Score the printed answers against the
expected facts, including omissions and uncertainty. A clean exit only
checks the call loop. Currently `conversation()` requires at least one call
except for `B7`, where it accepts either outcome. For a new no-call case,
update that guard and assert zero calls explicitly. For another tool, use
a fake handler and reject any unexpected function before dispatch.

## Which prompts to edit

Find the first wrong decision. Check the selected device's draft
in **Admin → Prompts → Preview assembled startup instructions**. The
[compiler](../Shared/voice/__init__.py) assembles the same policy for both
transports. Preview omits runtime context such as clocks and transcripts.

| Symptom or change | Edit under [Shared/voice/](../Shared/voice/) |
| --- | --- |
| A request matches two tools, or neither description covers it | Start with [tools.json](../Shared/voice/tools.json). State what the tool can do, its limits and the nearest exclusion. Review the competing description too. The same text feeds GPT Live's `{{capabilities}}` and Luna's function descriptions. |
| GPT Live misses the handoff, delegates twice or speaks too early | Put tool-specific triggers and spoken behaviour in a gated prompt like [family-live.md](../Shared/voice/prompts/tools/family-live.md). Change [jarvis.md](../Shared/voice/prompts/jarvis.md) only for shared delegation, interruption or speech rules. Preserve `{{capabilities}}`. |
| Luna picks the wrong view, retries, or overstates a result | Align field descriptions in the [schema](../Shared/voice/query_schema.py) with guidance like [family.md](../Shared/voice/prompts/tools/family.md). [luna.md](../Shared/voice/prompts/luna.md) sets cross-tool selection and pending-result rules. |
| Tone for one profile changes | Edit [prompts/profiles/](../Shared/voice/prompts/profiles/). Enforce access in [profiles.json](../Shared/voice/profiles.json) and the handlers. |
| Henry mishandles an already admitted request | [henry.md](../Shared/voice/prompts/tools/henry.md) guides the owner relay after selection. Test [relay behaviour](../Echo/test_relay.py) and include `owner-relay` in the build. |

For the dentist example, check the schema's `view` description and Luna's
Family guidance first. If GPT Live already delegates both questions, the
shared voice prompt can stay unchanged.

**A new Markdown file alone has no effect.** Add its key to `read_prompts`,
append it in `compile_voice` only when the tool is enabled, and label it in
[`Admin/app.js`](../Admin/app.js) under `prompts()`. Test that the text
disappears with the permission. The Mac launcher saves in this checkout.
For optional [network editors](../Admin/network.py), verify the target
environment and draft checkout before saving. Keep personal edits in a
private copy.

## Implement the change

1. **Source and validation.** Put shared logic behind a bounded reader
   like [`CalendarSession.query`](../Shared/voice/family.py). Check permission,
   exact keys, types, bounds and session references before reading. Derive
   account and scope on the server. Return only the facts needed, their
   source, time coverage and limitations. Distinguish clarification, empty,
   stale and unavailable. Rereading a snapshot must preserve its original
   observation time. Keep credentials in private configuration or Keychain.
   For a [fast tool](fast-tools.md#fast-development-loop), also check its
   source adapter, `catalog.py`, `core.py`, runtime policy and refresh path.
2. **Schema and registration.** For an existing feature, change only the
   affected fields and matching validator. Replay old payloads. If the
   shape must change, plan for older clients during rollout. For a new
   function, [`HANDLERS`](../Shared/voice/__init__.py) and `tools.json` must
   have exactly the same names. `compile_voice` gives every function except
   Family a strict empty object today. Select the new schema explicitly,
   require every field and reject extra properties. Preserve the empty
   `ask_henry` arguments. It takes the original request from the transcript.
3. **Website and embed.** In [`responsesTool`](../Website/public/app.js), handle
   the name, argument guard, authenticated request, result and error message.
   Today only Family accepts non-empty arguments and other errors refer
   to Henry. Register the path in [`TOOL_ROUTES`](../Bridge/jarvis_voice_bridge.py)
   so `Handler.do_POST` checks `self.who.tools`. Give the endpoint its own
   branch and **return before the delegation code**. Block new mutations
   in `JARVIS_TEST_MODE`. Send [correlation IDs](#keep-identities-straight)
   separately from arguments.
4. **Echo and Android.** In [`Connection.responses_tool`](../Echo/adapter.py)
   keep the `self.who.tools` guard. Handle parameterised calls before the
   empty-arguments check. Run blocking reads with `asyncio.to_thread` and
   use the same validation and result shape as Bridge. A direct read must
   never enqueue a Henry job, even if the source fails.
5. **Actions and delivery.** Before any effect, confirm as required and
   persist a stable key tied to the original intent. Reject changed inputs
   under the same key. Save the verified outcome for delivery after a
   disconnect. Never repeat an uncertain action. Existing Henry polling,
   acknowledgement and saved results require owner access.
6. **Permissions and Admin.** Once both handlers work, add the name only to
   intended allowlists in [profiles.json](../Shared/voice/profiles.json).
   Add new functions to `tools` and `groups` in
   [Admin/app.js](../Admin/app.js). Check preview and save for allowed,
   denied and empty profiles. If the compiler imports a new module, include
   it in [the editor snapshot](../Admin/install_network.py) and check the
   [draft configuration](../Admin/network.py) before refreshing editors.

## Keep identities straight

| ID | Created by | What it correlates |
| --- | --- | --- |
| `voice_session_id` / Echo `session_id` | Browser or Echo adapter | One voice connection. A later connection may deliver an older result. |
| `delegation_id` | GPT Live | The request handed to the Responses decision model. |
| `response_id` | Responses | One delegated model response. |
| `call_id` | Responses | The function call and matching `function_call_output`. |
| `request_id` / Echo `job_id` | Local admission layer | Durable action/result, if one exists. A direct read may have no request ID. |
| Browser `client_id` | Browser local storage | Trace metadata only. The server derives the result partition from authenticated environment, profile and device. |

`POST /api/calendar/query` takes the [seven Family fields](FAMILY-CALENDAR.md#query-contract)
in JSON. Send `X-Voice-Session-Id` for the conversation and
`X-Voice-Delegation-Id`, `X-Voice-Response-Id` and `X-Voice-Call-Id`
for the trace. A clarification can return HTTP 200. Require a `completed`
result when testing a successful read. On `/delegate`, keep the original
IDs for correlation. Verify each path separately.

- **Queued website jobs and lights** use the server partition and a
  nonempty `delegation_id` to derive a stable request ID. A missing ID
  gets a fresh one. Check the existing receipt on an uncertain outcome.
- **Synchronous `fast_home`** requires a nonempty `delegation_id` of at most
  128 characters. The Bridge saves a receipt before calling Home Assistant.
  Repeating the ID and original `latest` text from the same authenticated
  device partition returns that receipt, even after ACK or a restart.
  Reusing the ID with different text returns HTTP 409. A new ID can run
  the action again.

  Poll `GET /api/results?request_id=ID` while the receipt is pending.
  If verification fails or the Bridge restarts mid-command, the result is
  `unverified`. Check the device state before issuing another command.
  Preserve `web-results.sqlite3` beside the Bridge audit log. An older
  release or a lost receipt database cannot protect against repeats.
  Use [mocked home commands](../Bridge/test_henry_admission.py) in tests.
- **Echo** uses `session_id:call_id` for admitted jobs and coalesces
  overlapping transcript spans. This does not guarantee safe retries
  across new sessions.

Keep `pending` and `pending_delivery` silent. Verify at most one initial
spoken acknowledgement for longer work. A [progress update](../Shared/voice/README.md#voice-progress)
can supply context to the original owner session. It cannot acknowledge
a result, prove playback or authorize another dispatch.

Trace one selected call through **selection → handler request → handler result
→ one function output with the same `call_id` → one Responses continuation**.
For an admitted job, additionally trace **pending receipt → verified result →
recovery if needed → narration acknowledgement**. A voice session closing
must not erase an admitted job. Logs should carry IDs, tool name, route,
status and timing. Keep credentials, full child records and raw transcripts
out of traces.

## Test each seam

Start with the row nearest your change. Keep the other routes in the
suite. A fixture that calls a Python handler directly cannot catch a
missing browser branch or a tool advertised to the wrong device.

| Seam | Tests to extend | What to assert |
| --- | --- | --- |
| Source and scope | [Family fixtures](../Bridge/test_family_queries.py), [cache](../Shared/test_calendar_today.py) or a focused source test | Check bounds, London midnight, freshness, empty vs unavailable and wrong account. Denied requests do no work, including prefetch. Follow-up references expire with their session. |
| Policy and editor | [Profiles](../Bridge/test_voice_profiles.py), [device access](../Bridge/test_device_access.py), [Admin](../Admin/test_server.py) | Update the fixture's complete catalog. Compare allowed, disabled and empty profiles on both surfaces, including preview and save. Shared tokens resolve to Household. A forged `client_id` cannot grant access or change result ownership. |
| Session payload | [Bridge](../Bridge/test_bridge.py), [session HTTP](../Bridge/test_session_http.py), [Echo](../Echo/test_responses_delegation.py) | Check the exact enabled names, descriptions, guidance and strict schema. Both suites assume only Family takes arguments. Extend those assertions for a new schema. An empty allowlist omits delegation. |
| HTTP and handler | [Calendar HTTP](../Bridge/test_calendar_http.py), [preview](../Bridge/test_preview_mode.py), [Echo dispatch](../Echo/test_responses_delegation.py) | Reject a bad token, wrong origin, disabled tool and injected scope. Check full arguments, result status and a failed source. No fallback job on a denied or failed Family read. Preview must block actions. |
| Responses events | [Browser replay](../Website/test_web_responses.js) and [Echo replay](../Echo/test_responses_delegation.py) | Replay `response.created` → `response.output_item.done` → `response.completed`. Duplicate the completion. Expect one dispatch and one `function_call_output` per `call_id`, then one `response.create` after all outputs. Test late events after disconnect. |
| Routing and admission | [Routing](../Echo/test_routing.py), [admission](../Echo/test_admission.py), [home commands](../Bridge/test_henry_admission.py) | Conversation and status checks create no new job. A mixed read/write never runs as a read. A duplicate delivery differs from an intentional later request. Exercise conflicting reuse, concurrent retries and restart with a fake executor. |
| Delivery and recovery | [Browser replay](../Website/test_web_responses.js), [Echo lifecycle](../Echo/test_completion_lifecycle.py), [receipts](../Echo/test_voice_receipts.py) | Check quiet pending receipts, interruption, reconnect, one verified result and acknowledgement. An uncertain timeout must never cause redispatch. |
| Trace | [Bridge](../Bridge/test_voice_trace.py) and [Echo](../Echo/test_echo_voice_trace.py) | Fail on missing or mismatched IDs, duplicate output or false completion. Check metadata for leaked arguments, event details, transcripts and secrets. |
| Tablet transport | [Android proxy](../Android/test_proxy.py) | Check unpaired access and failed adapter connections. Add APK tests for app or device changes. |

Run the [full offline checks](../AGENTS.md#full-offline-suite) before provider
tests. For a shared voice change, start with the commands below. The Bridge
runner discovers Shared tests and runs the browser replay. Use Python 3.12
with the [Echo dependencies](../Echo/requirements.txt) installed. If your
installed service uses a different interpreter, test it separately.

```sh
python3 Bridge/run_delegation_tests.py
python3 Echo/run_regressions.py
python3 -m unittest Admin.test_server -q
node --check Admin/app.js
```

### Compare model choices across tools

These **optional, paid provider checks** use the configured macOS Keychain
credentials. Use synthetic prompts and cases. Review what will be sent to
the provider before running them. The two choice probes send text to Luna without executing the selected tool.
They use the default `owner` profile and skip cases for tools it
lacks. A filtered case requested by name can report “Unknown case”.
Use profile fixtures for denied or empty tool sets.

```sh
# Run a known pair first. Substitute your new case and its nearest neighbour.
python3 Bridge/probe_model_choice.py --case what_have_i_got_on_tomorrow --case weather_tomorrow --repeat 3
python3 Echo/probe_echo_model_choice.py --case what_have_i_got_on_tomorrow --case weather_tomorrow --repeat 3

# Compare all eligible cases before and after the change.
python3 Bridge/probe_model_choice.py --repeat 3
python3 Echo/probe_echo_model_choice.py --repeat 3

# Written answers and follow-ups with fictional Family events.
python3 Bridge/probe_family_conversations.py --profile household --case B1 --case B2 --repeat 3
```

Check which cases actually ran. Compare failures by case, including
`office_lights_status`, the daily Family reads and the weather requests.
If the chosen tool matches but `ok` is false, check `expected_arguments`.
For Family changes, follow the [per-profile acceptance checks](FAMILY-CALENDAR.md#run-the-checks).
These probes skip GPT Live's initial handoff and physical audio.

## Stage, deploy and accept

The kit's default website deployment installs the **tool-free demo**. A
successful demo launch verifies the voice client only. Use offline
tests for tool behaviour and a [privately provisioned full stack](DEPLOYMENT.md#5-optional-full-stack-for-the-local-agent)
for installed tool checks.

1. Check [component inputs](../Deploy/components.py) **and** the copy steps
   in [Bridge](../Bridge/install-bridge.sh) and [Echo](../Echo/service.py).
   Test the [runtime snapshot](../Echo/test_reader_deployment.py) and check
   [receipts](../Deploy/manager.py) for new files. Build
   `bridge` and `echo-adapter` for shared voice changes, `website` for
   browser handlers and `owner-relay` for Henry guidance. Include the
   separately released `family-publisher` for changes to
   `Shared/calendar_today.py` or `Shared/readers/calendar/`.
   Check the [reader dependencies](../Shared/readers/README.md) as well.
2. Use the [build commands](../Deploy/manager.py) to test each artifact by
   its build ID. For example, run `python3 -m Deploy build bridge`, then
   `python3 -m Deploy test bridge BUILD_ID` with the returned directory name.
   In the [private deployment workflow](DEPLOYMENT.md), a passing feature
   branch push can replace shared staging. A passing push to `main` can
   update production. Confirm the installed revision, service health,
   device route and rollback target. Staging can trigger real actions.
3. Extend the verifiers before enabling a new voice smoke case.
   [Bridge](../Bridge/verify_voice_trace.py) needs `ROUTES` and a success
   check for the new result. `--require-delivery` applies to `ask_henry`.
   [Echo's smoke](../Echo/live_voice_smoke.py) accepts only Family cases.
   Its [verifier](../Echo/verify_echo_voice_trace.py) requires
   `status=completed` and `source=family` even with `--expected-tool`.
   Both verifiers expect one selection in a fresh session.
4. For an approved **read-only staging check**, these commands use generated
   speech, the real provider and the installed Family calendar. Both use
   shared Household credentials by default. Verify paired owner access
   separately. First configure the staging URL in your private copy of
   [the browser smoke test](../Website/live_voice_smoke.js). Its example
   address is reserved for documentation. Review the
   [browser prerequisites](../Bridge/TESTING.md#spoken-website-path).

   ```sh
   node Website/live_voice_smoke.js what_have_i_got_on_tomorrow --staging
   python3 Echo/live_voice_smoke.py --case what_have_i_got_on_tomorrow --staging
   ```

   The separate `python3 Bridge/run_delegation_tests.py --voice --case what_have_i_got_on_tomorrow`
   checks selected installed files before testing the **live** website.
   Run it only when that environment is explicitly in scope.

5. Check pairing, microphone, build label, interruption and audible results
   on the actual direct and embedded origins, speaker and tablet as applicable.
   For a manual browser turn, run
   `python3 Bridge/verify_voice_trace.py --expected-tool family_calendar --session-id ID --audit PATH_TO_AUDIT`
   with the matching environment's private audit file.
   For Echo, inspect [the session trace](../Echo/trace_voice.py).
   For Android, `python3 Android/smoke.py --wav WAV --output PRIVATE_JSON`
   exercises the transport once you configure the proxy address in
   [the Android smoke test](../Android/smoke.py). Keep recordings and
   results outside Git. Listen on the physical device to verify playback.
   Use fixtures for writes. Any live mutation needs an explicitly authorised
   disposable target and verified readback.

**In the change description**, record which requests changed, the cases
that stayed on their original tools, profiles, surfaces, pass counts and
any skipped checks. Distinguish offline fixtures, provider selection,
written answers, generated speech and physical playback. Record failures
by stage using synthetic examples. Resolve unexpected route changes,
permission leaks, duplicate effects and unsupported claims before release.
