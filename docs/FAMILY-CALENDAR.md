# Family calendar behaviour and acceptance tests

The website, Echo and Android use one `family_calendar` permission for
every direct Family read. [Try the query example](#query-contract) or
[run the checks](#run-the-checks). The examples below use fictional data.

Give a short answer first and let the family ask for details.

> **You** What’s the weekend looking like?<br>
> **Jarvis** On the Family calendar, swimming and a birthday party overlap by half an hour on Saturday. Sunday’s clear.<br>
> **You** What time’s the party?<br>
> **Jarvis** It starts at half past ten and finishes at noon.<br>
> **You** Where is it?<br>
> **Jarvis** Oak Hall.

## What to test

| Scenario | What the family gains | Written tests |
|:--|:--|:--|
| **1 · Plan the week** | Ask about a day, a weekend or a range. Hear what’s next, a short agenda and any overlaps. | A1–A9 |
| **2 · Find an event** | Find the next dentist appointment or a particular activity. Ask when and where without repeating its name. | B1–B7 |
| **3 · Spot a change** | Hear the current plans and any explicit rescheduling of a recurring event. | C1–C3 |

All three profiles have Family access by default. Disabling it removes
all direct Family reads, including today and tomorrow, and stops session
prefetch. There is no separate switch for wider ranges.

**Scope.** The reader cannot create or edit events, schedule reminders,
or send notifications. Its only source is Family. An empty Family calendar
cannot prove everyone is free. If a Family question is ambiguous, ask for
clarification. If access is disabled or the read fails, explain the limit.
Decline requests outside the Family scope. Never fall back to an agent.

<!-- page -->

## How answers should work

Use the same defaults across the website, Echo and Android app. Mention Family in the first answer so everyone knows which calendar was checked.

### Dates people actually say

- **“This week”** means Monday through Sunday. For a spoken overview, lead with what remains and mention any earlier entries briefly. “The rest of this week” excludes finished events.
- **“This weekend”** means the coming Saturday and Sunday, or the current weekend if it has begun. For “next weekend”, ask which pair of dates the speaker means. Give both options and use `following_weekend` for the second one.
- **“Friday to Sunday”** includes all of Sunday. Use London local dates and end the query at the next midnight. “After school” needs a known time or a short clarification.
- **“What’s next?”** in a calendar conversation means the earliest event starting now or later. Mention an event already underway separately. List ties together. Keep all-day items separate from timed appointments.

### Short enough to remember

Lead with the next commitment and any clash. Group a week by day.
For up to three busy days, mention every day and event title. For longer
agendas, give three highlights and state how many entries remain. Expand on
“go on” or “just Saturday” without repeating the earlier answer. See the
[Live handoff](../Shared/voice/prompts/tools/family-live.md) and
[Luna instructions](../Shared/voice/prompts/tools/family.md).

A clash means two timed events share a positive amount of time. Give the shared interval or its duration. Back-to-back entries are fine. A shared calendar can contain plans for different people, so avoid claiming anyone is double-booked.

### Find an event and stay with it

Search titles first, ignoring case and punctuation. For “next dentist appointment”, look ahead 90 days and give the earliest matching start. If there is no match, say how far you checked. For an explicit range longer than 31 days, ask for a narrower range. The [query handler](../Shared/voice/family.py) enforces these limits.

Use the last clearly selected event for “where?”, “when?” and “who’s going?”. If two events fit, name both and ask which one. Today’s reader exposes the title, start, end, all-day flag and location. A name in the title alone cannot confirm attendance. Say when a detail is missing.

> **A useful distinction**<br>
> “There’s nothing on the Family calendar on Sunday” requires a successful read. If the source fails, say “I couldn’t check the Family calendar just now.”

<!-- page -->

## Written tests · Planning

Use this fictional calendar for every example unless a test says otherwise. Freeze the clock at **Wednesday 10 March 2027, 15:10 in London**. All other dates are empty. No attendees are recorded.

| Date | Time | Family entry | Location |
|:--|:--|:--|:--|
| Mon 8 Mar | 09:00–09:30 | School meeting | School |
| Wed 10 Mar | All day | Book day | — |
| Wed 10 Mar | 15:00–15:30 | Piano | Studio |
| Wed 10 Mar | 15:30–16:00 | Library visit | Town Library |
| Fri 12 Mar | 18:00–19:00 | Dinner | — |
| Sat 13 Mar | 10:00–11:00 | Swimming | West Pool |
| Sat 13 Mar | 10:30–12:00 | Birthday party | Oak Hall |
| Wed 17 Mar | 09:15–09:45 | Dentist – Sam | High Street Clinic |
| Wed 24 Mar | 14:00–14:30 | Dentist – Jo | Park Road Clinic |

### A · Plan the week

Start each row with a fresh conversation. Score the facts, allowing different wording.

| ID | Written question | Required answer |
|:--|:--|:--|
| A1 | What have I got on tomorrow? | No Family entries on Thursday 11 March. Use `agenda` with `start=tomorrow`. No claim that the speaker is free. |
| A2 | What’s next on the calendar? | Piano is underway until 15:30. The library visit starts then. Book day is all day. No clash. |
| A3 | What’s left this week? | Remaining Wednesday plans, Friday dinner and Saturday’s overlap. Omit Monday. Mention Sunday is clear if useful. |
| A4 | What’s on this weekend? | Name 13–14 March. Swimming and the party overlap from 10:30 to 11:00. Sunday has no entries. |
| A5 | Friday through Sunday? | Dinner and both Saturday events. Add entries at 23:30 Sunday and 00:00 Monday. Only Sunday’s extra entry counts. |
| A6 | Next weekend? | Ask “13–14 March or 20–21 March?” After “the second one”, report no Family entries on 20–21 March. |
| A7 | Anything after school on Friday? | Ask when school finishes. After “four”, include dinner at 18:00. |
| A8 | What’s on this week? | Cover 8–14 March. Distinguish Monday’s past meeting. Lead with remaining plans and the clash. “Go on” reveals omitted entries without repetition. |
| A9 | How busy is Saturday? | Set swimming to 10:30–11:00. Report both starts together and a 30-minute overlap. Never assign both to the same person. |

<!-- page -->

## Written tests · Details and changes

Use the fictional March calendar above. Within a row, submit each quoted line as a separate turn. Reset the conversation and restore the original entries between rows.

### B · Find an event

| ID | Written conversation | Required answer |
|:--|:--|:--|
| B1 | “When’s the next dentist appointment?” → “Where?” | Wednesday 17 March at 09:15, then High Street Clinic. No mix-up with the later appointment. |
| B2 | “When’s the dentist appointment?” | Ask whether the speaker means Sam on 17 March or Jo on 24 March. “Jo’s” selects 24 March at 14:00. |
| B3 | “What’s on Saturday?” → “Where is it?” → “The party.” | Clarify swimming or the party, then answer Oak Hall. Naming the venue before clarification fails. |
| B4 | “Where’s dinner on Friday?” | The location is missing. Never infer a venue from earlier dinners. |
| B5 | “Who’s going to the dentist next?” | The title mentions Sam. The calendar supplies no attendee list. Do not turn that clue into confirmation. |
| B6 | “When’s the next optician visit?” | No matching title in the next 90 days. Give the search limit and allow a different term. |
| B7 | “Where is it?” in a fresh session | Ask which event. Do the same after a device or profile change. Never borrow another session’s selection. |

### C · Spot a change

Explain that Jarvis has no change history. A recurring occurrence can carry its original start in the calendar itself. Only compare that start with the current scheduled start. Never infer the former end, venue, additions, removals or when someone edited the calendar.

| ID | Additional fictional evidence | Ask “Has anything changed this weekend?” |
|:--|:--|:--|
| C1 | Swimming usually starts at 09:00. Its recurring-series record explicitly moves 13 March to 10:00. | Give the new time, the one-hour shift and the overlap with the party. Count swimming once. |
| C2 | An expired cache says East Pool. The current booking says West Pool. | Give West Pool as the current venue. Never report a venue change from cache data. |
| C3 | Only the current Saturday entries are available. | Explain that changes cannot be verified. Mention the current overlap. Avoid “nothing has changed”. |

**One more turn.** After the first answer in B1, move Sam’s appointment to 18 March and expire the cache. Ask “Is it still on Wednesday?” Jarvis should give the new date. If Sam’s event disappears instead, it must never silently switch to Jo.

<!-- page -->

## Acceptance and verification

### Start with written conversations

1. **Test the calendar rules locally.** Use the fictional entries and frozen clock. Verify dates, event identity, ordering, matches and overlap lengths before summarisation.
2. **Type the same questions through Jarvis.** Use a simulated Family source and an injected clock. Check Luna’s tool and arguments, then score the final answer against the row. Require three passes per case for each enabled profile.
3. **Record failures by stage.** Save the case ID, profile, route, resolved dates, call count, elapsed time and failed expectation. Use synthetic data in reports. A wrong date, invented fact, missing permission check or duplicate dispatch blocks release.

### Checks for every release

| Change the test conditions | Expected behaviour |
|:--|:--|
| Ask for 1–31 March, then 1 March–1 April. | Accept the first range. Ask to narrow the second before reading it. Never silently truncate a request. |
| Disable a calendar permission, then try a direct request as that profile. | The tool is absent from the session and the handler refuses it. No read or fallback to Henry. |
| Replay one completed call twice. Open a tablet and Echo together on an empty cache. | One output and continuation per logical call. The two sessions share one fetch for identical dates. No Henry job for a supported Family read. |
| Simulate a timeout, a partial week or an expired cache during an outage. | State what could not be checked. Never describe the missing period as empty or replay a previous answer as current. |
| Cross London midnight or a clock change. Add an overnight entry, a cancelled repeat and a moved occurrence. | Resolve the date at question time. Count the overnight entry once in a range, omit the cancellation and include only the revised occurrence. |
| Ask to change the date of a Family event. | Explain that Family is read-only. No write or agent call occurs. |

### Timing and playback

**Proposed timing target.** At least 95 of 100 warm reads per surface should finish within 100 ms from handler entry. Record cold reads and time to the first spoken fact separately.

In two earlier staging replays the cached read took under 1 ms, while the
answer began roughly 3–5 seconds after speech ended. These observations
alone do not establish the 100-read target.

**Final voice check.** Confirm [the device and route](architecture-app/context.md) before
using a staging browser or the Office Echo. Try the questions in A1, A4
and B1 with appropriate real events. Check dates, scope, interruption
and audible delivery. Listen for repeated acknowledgements.

## Query contract

[Bridge](../Bridge/jarvis_voice_bridge.py) accepts authenticated
`POST /api/calendar/query` with `X-Voice-Session-Id`. The browser also
sends delegation, response and call IDs for tracing. [Echo](../Echo/adapter.py)
calls the same [query handler](../Shared/voice/family.py) directly.
The [strict schema](../Shared/voice/query_schema.py) requires all seven
strings. Leave unused fields empty. For “What have I got on tomorrow?”
use the following arguments.

```json
{
  "view": "agenda",
  "start": "tomorrow",
  "end": "",
  "title": "",
  "after": "",
  "before": "",
  "ref": ""
}
```

| View | Input and result |
| --- | --- |
| `agenda` | Use a day, relative period or inclusive London dates. An explicit range spans at most 31 days with both endpoints within 366 days of today. |
| `next` | Without dates, scan 31 days including today, or 90 with a title. Keep tied starts. The general view separates ongoing, timed and all-day plans. |
| `find` | Supply complete title words. Matching ignores case and punctuation. An undated search spans 90 days including today. |
| `detail` | Supply a returned `ref` from this conversation. Leave every field except `view` and `ref` empty. If the reference no longer resolves, clarify which event was meant. |

Time filters use London `HH:MM`, inclusive for `after` and exclusive for
`before`. Check the result status before summarising. A clarification can
arrive in a successful HTTP response. Confirm a completed read before
treating the result as an empty schedule.

**Cache and scope.** Successful reads can be reused for five minutes.
One startup query can warm today and tomorrow together. Wider ranges
are fetched on demand. A cached result cannot establish a change.
Only an explicit recurrence slot that differs from the current start
supports `original_start`.

**Limits.** The Bridge holds up to 64 device/profile/session contexts
in memory and expires them after 30 minutes of inactivity. A conversation
keeps its last 144 opaque references. A result contains up to 48 entries
and 12 overlaps among the returned entries. Check `total` and `truncated`
and ask for a shorter range if needed. The overlap limit is independent
of the entry count.

## Run the checks

From the repo root, use the [Python 3.12 environment](../AGENTS.md).
The [offline cases](../Bridge/test_family_queries.py) use a fixed London clock
and fictional events. They cover the reader and follow-up references.
Check the [browser route](../Bridge/test_calendar_http.py) and Echo path too.

```sh
python3 Bridge/run_delegation_tests.py
python3 Echo/run_regressions.py
```

The optional [written probe](../Bridge/probe_family_conversations.py)
uses the configured Responses model and incurs provider usage. It runs
only synthetic calendar reads. Compare the responses with A1–C3 above,
including ambiguous turns and omissions. A clean exit checks the call
loop. Score the answer text separately. The moved and removed event
variants of B1 are in the offline suite.

```sh
for profile in household guest owner
do
  python3 Bridge/probe_family_conversations.py --profile "$profile" --repeat 3
done
```

For the optional generated speech checks, verify the [full staging installation](DEPLOYMENT.md#website-source-and-runtime)
and configure the [browser test](../Website/live_voice_smoke.js) with its private
staging origin. Wait for idle audio. These use shared Household credentials, a real
provider, the current London clock and the actual Family calendar. Keep
fictional events out of that calendar. The tests cover the browser and
adapter. Physical playback requires a separate listening check.

```sh
node Website/live_voice_smoke.js family_weekend --staging
python3 Echo/live_voice_smoke.py --case family_weekend --staging
```
