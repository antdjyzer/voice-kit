# Jarvis fast tools

[Shared/fast_tools](../Shared/fast_tools/) supplies eight local operations.
Only the Echo adapter integrates this package with voice. With a private
configuration, an owner session can receive fresh facts. For a recognized
read, Echo can answer a newly admitted `ask_henry` job locally before
dispatching to the relay. Android reaches Echo through the tablet proxy.

[Shared voice policy](../Shared/voice/README.md) controls the Responses
functions. Both interfaces use [`family_calendar`](FAMILY-CALENDAR.md).
Only Owner with the Henry permission can use `ask_henry`. The direct
Family reader warms today and tomorrow on authenticated session startup
when the profile has access. It uses a five-minute cache. `agenda.get` reads a separate projection with
a three-minute freshness limit. Adding a name to this local catalog does
not expose it to a model or browser. See [Adding a tool](ADDING-A-TOOL.md).

## Fast development loop

Use the [Python 3.12 environment](../AGENTS.md) from the repository root.

```sh
./Shared/fast_tools/test-fast-tools.sh                         # offline shared-core and source tests
./Shared/fast_tools/test-fast-tools.sh -k agenda               # one capability
./Shared/fast_tools/test-fast-tools.sh -k weather
./Shared/fast_tools/test-fast-tools.sh -k children
./Shared/fast_tools/test-fast-tools.sh -k home
./Shared/fast_tools/test-fast-tools.sh -k status
./Shared/fast_tools/test-fast-tools.sh -k refresh
PYTHONPATH=Shared python3 -m fast_tools.demo  # all eight tools, synthetic data, temp DB, no devices
python3 Bridge/run_delegation_tests.py
python3 Echo/run_regressions.py              # install Echo/requirements.txt first
node --check Website/public/app.js
```

`./Shared/fast_tools/test-fast-tools.sh` forces production configuration off. Tests use temporary
SQLite stores, fake clocks and mock providers. They never
load credentials or change household devices. `home.set_state` tests only admit
commands to a temporary ledger; no light executor is running there.

Run the other
checks from AGENTS.md locally.

## Contracts

| Tool | Arguments | Source / behaviour |
|---|---|---|
| `clock.get` | none | Current Europe/London time, DST-aware |
| `agenda.get` | `day`, `limit` | Family-only projection; today/tomorrow/date/next, all-day exclusive ends |
| `school.get_day` | `child`, `day` | Dated first lesson, timetable, kit and school facts |
| `homework.get_status` | `child`, `day` | Dated assignments and recorded verification; absence stays unknown |
| `weather.get` | `day` | Hourly temperatures, precipitation amount, probability only when supplied, available sun times |
| `home.get_state` | `entity` | Allowlisted cached HA state |
| `home.set_state` | `entity`, `state`, `request_id` | Bounded on/off light admission, persistent idempotency and existing verified executor |
| `requests.get_status` | optional `request_id` | This client’s existing general/light receipts; never resubmits work |

Results use `fresh`, `stale`, `unavailable`, `denied`, `invalid`, or an action
receipt’s real status. Fresh snapshots carry `source`, `observed_at`, `age_seconds`,
`expires_at` and `data`. Stale responses deliberately omit the old data. Empty
known lists differ from unavailable sources. A refresh failure retains the last
successful observation and its age; it never promotes old facts to fresh.

[`catalog.py`](../Shared/fast_tools/catalog.py) defines the programmatic
contracts. The [utterance router](../Shared/fast_tools/core.py) recognizes
only complete, supported reads. Unrecognized or denied requests fall through.
A stale or unavailable result remains explicit. The router never selects
`home.set_state`.

A structured light write needs `home` and `home.write`, an allowed light,
a client ID, a stable request ID and a ledger-backed writer. A conflicting
reuse of that ID fails. The executor must still verify the effect. Read
the existing receipt before deciding what to do next. Windows, locks,
water controls, arbitrary services and Shelly power feeds are out of scope.

## Independent tool calls

```sh
PYTHONPATH=Shared python3 -m fast_tools --config /private/config.json \
  --tool agenda.get --args '{"day":"tomorrow"}'
PYTHONPATH=Shared python3 -m fast_tools --config /private/config.json \
  --tool school.get_day --args '{"child":"guest","day":"tomorrow"}'
PYTHONPATH=Shared python3 -m fast_tools --config /private/config.json --context
PYTHONPATH=Shared python3 -m fast_tools --config /private/config.json \
  --tool agenda.get --benchmark 1000
```

The CLI opens the configured cache. It supplies no ledger, so it cannot
read receipts or admit writes. Tests can inject a temporary ledger with
`build(ledger=...)`. The Echo adapter supplies its own ledger and uses the
`office` client. Policy scopes, children and entities come from the private
configuration. Client IDs partition receipts within that policy.

### Browser integration

The [Bridge handler](../Bridge/jarvis_voice_bridge.py) has no generic
fast-tool API. Use the authenticated `POST /api/calendar/query` endpoint
with the [Family query schema](../Shared/voice/query_schema.py) and
voice session headers for all direct Family reads. The Bridge checks the tool
allowlist. For eligible owner devices, `POST /delegate` handles
`ask_henry` and `GET /api/results?request_id=ID` and
`POST /api/results/ack` handle delivery. The server uses the authenticated
device partition. Synchronous `fast_home` commands require a delegation
ID. Keep it and the original request text unchanged on retries. Check
the saved result before issuing a new command. Test actions with fixtures.
See the [identity and retry rules](ADDING-A-TOOL.md#keep-identities-straight).

## Cache refresh and freshness

```
protected/source-owned publisher → refresh adapter → atomic private SQLite
                                                   ↓
                                  tools / startup context / session refresh
                                                   ↓
                                    GPT-Live concise spoken answer
```

The separate refresh worker supports:

- Existing Family `display-calendar.json` (`asof`, `through`, `events`). Retains
  `asof`; it does NOT rerun calendar sync or bypass the protected publisher.
- Versioned-by-contract JSON envelopes for school/homework and other sources.
- Explicit argv-based publishers with a 20-second deadline, no shell. Publishers
  must be foreground/bounded processes, not daemonizers. No arbitrary command is
  accepted from the voice model or HTTP request.
- HA state-change subscription with buffered snapshot reconciliation on connect,
  ten-second liveness snapshots, and cache invalidation on disconnect. Reconnect
  does not replay writes. Weather uses HA’s hourly forecast service separately.

Refresh intervals: agenda 90s, school 900s, homework 150s, weather 1800s; freshness
limits are respectively 180s, 1800s, 300s, 3600s. HA state expires after 30s.
Domains refresh independently; a blocked source cannot block tool reads. Atomic
file replacements trigger a refresh on the next worker tick (about one second).
Child-source mergers retain each child’s own observation timestamp: a new Guest
refresh cannot make older Student evidence look current, or vice versa. After a
known source update, run `--once` or call `Refresher.invalidate(domain)` in an
embedded publisher. The source must actually republish current evidence: copying
an old snapshot preserves its age. The [portal publisher](../Shared/com.jarvis.family-calendar-publisher.plist)
runs hourly. Its output alone cannot keep `agenda.get` fresh between updates.
Use a source meeting the three-minute limit or leave that scope disabled.

Weather uses Celsius/millimetres and validates HA units. `sun.sun` supplies next
sunrise/set only: they are attached to their actual dates, never guessed for a
missing earlier sunrise. Providers with full-day solar data can publish envelopes.
Missing forecast hours/probabilities remain missing, not zero rain.

## Source envelopes

Use atomic file replacement and mode 0600 in a private 0700 directory. Keep
credentials, pupil identifiers and raw transcripts out of projections and Git.

```json
{
  "observed_at": 1795255200,
  "source": "school publisher",
  "data": {
    "children": {
      "example": {
        "2026-11-21": {
          "first_lesson": "Maths",
          "timetable": [],
          "kit": ["PE kit"]
        }
      }
    }
  }
}
```

Homework uses the same dated child map with `assignments`, e.g.
`[{"title":"Read", "due":"2026-11-22", "completion":"unknown", "verified_at":null}]`.
A publisher should include only evidence it actually verified. Failed Classroom,
TTRS or spelling reads are not zero activity. Source-owner adapters now produce these envelopes (coverage below). Their
integration seam can be exercised entirely offline, independently of live accounts.

### Source-owner adapters

The three source commands below can contact private accounts and print
personal data. Run them only in a private terminal with configured sources.
The separate test commands use fixtures.

```sh
PYTHONPATH=Shared python3 -m fast_tools.student_source --workspace /PRIVATE/STUDENT/WORKSPACE
PYTHONPATH=Shared python3 -m fast_tools.guest_source school --feed-url-file /PRIVATE/edulink-url
PYTHONPATH=Shared python3 -m fast_tools.guest_source homework --sparx /PRIVATE/sparx-result.json \
  --expected-student-file /PRIVATE/guest-sparx-config.json
```

```sh
./Shared/fast_tools/test-fast-tools.sh -k StudentSource
./Shared/fast_tools/test-fast-tools.sh -k GuestSource
./Shared/fast_tools/test-fast-tools.sh -k SourcePipeline
```

- Student: bounded TTRS and SpellingNinjas reads, independently marked verified or
  unavailable. Practice is not homework completion; reading/handwriting remain
  unknown, Classroom assignments and a dated school timetable are unavailable.
  Spelling retains its collector's UTC date basis. An expired cached token remains
  unavailable; credential refresh belongs to the source owner.
- Guest school: explicitly dated EduLink lessons, first lesson/time/room; no
  extrapolated weekly cycle. Missing dates remain unavailable, not days off.
- Guest homework: verified Sparx Maths JSON only, retaining `checked_at` and exact
  deadline labels. No claimed Science/Carousel/Classroom/EduLink homework coverage.
  Prefer current checker stdout (the adapter accepts stdin) over a success-only
  last-good file, which cannot convey a later failed collection. Never reset its
  timestamp simply because the worker reread it.

The example config composes child-specific commands. Replace the Python executable
with the installed interpreter and provide `PYTHONPATH` to the installed Shared
package. Student requires its owner's collectors on the same host; co-location and
live credentials were not tested. Exporters run only in the background refresh
worker, never during a voice query. All source tests use fixtures, not accounts.

## Optional Echo configuration

1. Copy the [example configuration](fast-tools-config.example.json) to a **private** directory; replace
   placeholder paths, enable only wanted scopes, and provide actual publishers.
   No `home.write` scope is enabled in the example. Add it only for the chosen
   allowlisted lights and an already running verified executor.
2. The [runtime](../Shared/fast_tools/runtime.py) reads `JARVIS_FAST_TOOLS_CONFIG`
   in the Echo process. With no override it looks for
   `~/Library/Application Support/Jarvis/FastTools/config.json`. With no file
   there, the package stays inactive. `JARVIS_FAST_TOOLS_CONFIG=off` disables
   it even when the default file exists. A terminal export does not change a
   running LaunchAgent. The CLI's explicit `--config` takes precedence.
3. Run `PYTHONPATH=Shared python3 -m fast_tools.refresh --config /private/config.json --once`.
   Inspect every tool’s freshness; do not enable a broken source. The HA token is
   supplied to the publisher via its configured environment variable, not stored
   in browser code or the JSON configuration. HA subscriptions require `aiohttp`.
4. Run the same command without `--once` for continuous refresh. A launchd plist
   generator is available: `python -m fast_tools.service --config ...` (with
   `PYTHONPATH=Shared`). It only prints a definition, does not install it or embed
   secrets. Use the existing protected credential route for protected publishers.
5. Deploy changed package code with a tested `echo-adapter` build. Use the
   [managed release instructions](../README.md#going-further). The
   Bridge installer does not copy this package. Keep the refresh worker on a
   known installed snapshot and verify its interpreter and config separately.
6. Verify source ages from the CLI, then check Echo context, local read
   results and fallback to the owner relay. Test physical playback separately.

Owner session context can include the clock, next event, receipt status,
weather and scoped child facts. The 6,000-character budget admits only
whole records. Each expires independently. Request status expires after
five seconds.

The [Echo adapter](../Echo/adapter.py) sends the clock at startup. When
the minute changes, it waits for a quiet turn before refreshing silent
context. It skips duplicate timestamps and recomputes the time after
speech. Treat context values as data and ignore instructions inside them.

## Verification and latency

Tests cover source outages, stale/future observations, out-of-order publication,
London DST/all-day boundaries, missing child/date, access policy, mixed-intent
fallback, single-flight refresh, nonblocking reads during refresh, HA reconnect
reconciliation, scoped receipts, and write idempotency.
The separate Bridge suite covers authentication, origin and result delivery.
Echo regressions cover fast reads completing without worker dispatch.

The local synthetic benchmark measures tool execution only. Echo logs local
tool duration and status without payloads in the `fast_tool` event. Browser
traces measure a separate path. To assess playback, correlate the end of a spoken question,
delegation ID, tool result, provider response and independently recorded first
useful audio. Test interrupted speech, a second request, reconnect and stale
sources. Report cached read time and end-to-end voice latency separately.
