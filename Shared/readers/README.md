# Jarvis-owned source readers

These are copies in the Jarvis repository. Changes to OpenClaw skills no longer
change the website, Echo or owner relay implicitly. Conversely, editing these
files does not deploy a running Jarvis service.

| Jarvis copy | Origin at import | Call site |
| --- | --- | --- |
| `calendar/icloud-caldav.py`, `calendar/requirements.lock` | Read-only Family reader | `Shared/calendar_today.py` |
| `student/today-summary.py` | Example spelling-progress skill, 22 November 2026 | `Echo/freshness.py` |
| `student/ttrs_stats.py` | Example ttrs-stats skill, 22 November 2026 | `Echo/freshness.py` |
| `student/words.ts` | Synthetic word sample | `student/today-summary.py` |

The Family reader is called in `json Family 1 <London-date>` mode and has a
five-minute cache in `Shared/calendar_today.py`. `Echo/freshness.py` invokes
the two Student readers for dated, read-only evidence, with a bounded timeout and
schema checks. The calendar helper accepts only bounded JSON reads of Family.
Use a dedicated account with read-only access to that calendar.
TTRS returns HTTP 403 during its evening curfew, beginning at about 20:30
Europe/London. Jarvis treats that as unavailable evidence, not zero activity
or a credential failure; the reader's existing retry time is 07:00.

## Private setup

The Family iCloud app password is read from the existing macOS login Keychain
item `ai.openclaw.jarvis-family-calendar` / `owner` on a cache miss. The
CalDAV username is read from the private
`~/Library/Application Support/Jarvis/CalendarTool/icloud-username` file
(mode `0600`). Neither value belongs in Git. The
two Student readers use private JSON credentials under
`~/Library/Application Support/Jarvis/Readers/credentials/`. Keep that
directory mode `0700` and both files mode `0600`:

```sh
private_dir="$HOME/Library/Application Support/Jarvis/Readers/credentials"
mkdir -p "$private_dir"
chmod 700 "$private_dir"
install -m 600 "$HOME/.openclaw/credentials/spellingninjas-student.json" "$private_dir/spellingninjas-student.json"
install -m 600 "$HOME/.openclaw/credentials/ttrs-student.json" "$private_dir/ttrs-student.json"
```

That one-time copy is for existing installations. Subsequent token refreshes
write Jarvis's private spelling credential file. Never commit or log its
contents. The TTRS JSON remains a private local credential, so a new Mac still
needs credential provisioning even though the source scripts are in Git.

## Updating

Edit and review the Jarvis copies here. Run the Shared calendar tests, Bridge
delegation suite and Echo regressions from the root README. Calendar changes
require the full Bridge install and Echo adapter deploy. Student reader changes
require the Echo adapter and owner relay deploys. Compare a live read against
the previous implementation when changing API logic. The older OpenClaw
scripts are no longer the Jarvis source of truth.

The supplied words.ts is synthetic. Configure your authorised client ID and token URL in a private credentials file for the optional student reader. The bundled example authentication endpoint is intentionally unreachable.
