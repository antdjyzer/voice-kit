# Voice profiles

Open **Jarvis Admin.command** from the repository root on the Mac, or run
`python3 -m Admin.server`. Keep the terminal open while editing. The launcher
opens a loopback URL with a temporary admin credential. Treat that URL as
private. The editor validates changes and writes local configuration files.
It cannot deploy or read conversations. Stop the server with Ctrl-C.

- `profiles.json` holds tool allowlists and the inventory of devices, rooms,
  interfaces and environments. A device profile applies to anyone using it.
- `models.json` sets the voice and model defaults.
- `prompts/jarvis.md` gives GPT Live the common voice instructions. The
  `{{capabilities}}` slot lists only authorised tools. Use plain-language
  delegation instructions for GPT Live 1.1. The selected profile adds one short file from `prompts/profiles/`.
- `tools.json` supplies one description per existing function. Jarvis gets
  the enabled descriptions. Luna gets the same descriptions in its function
  schemas and uses `prompts/luna.md` to select a function. With no tools
  enabled the session omits delegation entirely.
- `prompts/tools/henry.md` is the editable request guidance under **Tools**.
  The relay appends the conversation, latest request, related work, any
  fresh evidence, read-only restrictions and private delivery protocol.
  Henry chooses his own specialists. No template placeholders are needed.

The **Prompts** preview compiles the draft for a selected device using the
same code as the website, Echo and Android. It omits runtime data such as
clocks, transcripts and retained results.

Henry requires both the Owner profile and its Henry permission. The single
`family_calendar` permission enables all read-only Family questions including
today, tomorrow, ranges, search, overlaps and session-scoped details.
There is no change history. GPT Live uses
`prompts/tools/family-live.md`. Luna uses `prompts/tools/family.md`. See [Family tests and limits](../../docs/FAMILY-CALENDAR.md).
Household and Guest cannot
read or acknowledge Henry jobs or receive the office's saved results. The kit has no shared history store.

On authenticated voice startup, Echo and the website warm the private
five-minute Family cache for enabled dates only. When both days are missing
the reader makes one two-day query. There is no background polling.
The answer covers Family only, including for implicit plans questions.

Keep calendar data in the read-only Family path. Enforce access limits independently at each backend.

## Voice progress

For a verified milestone Henry can return a standalone pending message using
the original request ID, for example

```xml
<voice-result id="REQUEST_ID" status="pending">Step 3 of 10</voice-result>
```

The relay accepts interim commentary for this purpose. Only a final reply can
close the job. The clients accept increasing counts below a fixed total in
the original owner session when a single job is outstanding. Ordinary pending
text stays private. Progress never acknowledges a result or causes another
dispatch.

Each step goes to GPT Live once. Use `session.commentary.append` for a
useful spoken update and `session.thinking.append` for quiet context when
the conversation is busy or another update was just spoken. Jarvis spaces
spoken updates at least 15 seconds apart and skips reports over a minute old.
These timing choices are local to Jarvis.

[Responses delegation](https://developers.openai.com/api/docs/guides/live-delegation#steer-the-live-conversation-from-your-application)
requires `delegation_id: null` on these appends. Match the expected event
type and `client_event_id` or the error's `client_event_id` separately from
tool calls and final results. [An acknowledgement tracks context delivery](https://developers.openai.com/api/docs/guides/live-conversations#understand-when-context-reaches-the-model).
Use output transcripts and audio to assess speech and playback.

## Rollout and pairing

Build and test the Bridge and Echo adapter after a configuration change.
Also test and deploy the website and owner relay alongside them.
Each environment uses a separate relay and job ledger.
Android also needs the updated tablet proxy to use an individual credential.
See the root README for deployment boundaries.
Inspect the inventory before deployment, especially the location of the
live speaker. The editor lists configured devices, not discovered hardware.

Older shared tokens retain Household access. They cannot authenticate an
owner. Finish outstanding voice jobs before rollout. Old browser results
keyed by untrusted client IDs are not reassigned automatically.

After deploying matching service builds, use the local terminal on the Mac.
Run `python3 -m Admin.pair DEVICE_ID` for each device, using its ID from
the device editor. This replaces its credential. Keep tokens outside Git.

- For a browser such as `sample-web` or `staging-web`, open the printed HTTPS
  link on that device. It is single-use and valid for 15 minutes. Pair one
  browser at a time. Creating another link replaces the outstanding link.
- For `sample-tablet`, the command writes a private upstream token in the tablet
  state directory. Restart the updated proxy when idle.
- For an Echo, securely install the generated file as the controller's
  `adapter.token` for that route. The current controller supports a single
  office route. Do not copy an owner token to a shared speaker. Switching
  environments requires the matching credential.
- Revoke with `python3 -m Admin.pair DEVICE_ID --revoke` before removing
  or reassigning a device. End active conversations first. A change of
  profile, interface or environment requires pairing again.

Only the credential hash is stored in the private registry. Live and staging
have separate registries. The registry does not identify individual speakers.
