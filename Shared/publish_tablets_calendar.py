#!/usr/bin/env python3
"""Publish a bounded Family calendar display snapshot to the house portal.

The iCloud credential stays in the Mac Keychain. Only event titles and times
cross the existing SSH route to the private portal snapshot on the Pi.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

from calendar_today import LONDON, READER, bound, calendar_environment


HORIZON_DAYS = 28
READER_PYTHON = Path.home() / 'Library/Application Support/Jarvis/Bridge/.venv/bin/python'
DESTINATION = '''set -eu
cd "$HOME/tablets-wall/private"
umask 077
temporary=$(mktemp display-calendar.XXXXXX)
trap 'rm -f "$temporary"' EXIT
cat > "$temporary"
mv "$temporary" display-calendar.json
'''


def project(events: list[dict], now: datetime) -> dict:
    today = now.astimezone(LONDON).date()
    end_date = today + timedelta(days=HORIZON_DAYS)
    rows = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError('Invalid Family event')
        if str(event.get('status', 'CONFIRMED')).upper() == 'CANCELLED':
            continue
        start, start_all_day = bound(event.get('start'))
        end, end_all_day = bound(event.get('end'))
        if start_all_day != end_all_day or end <= start:
            raise ValueError('Invalid Family event interval')
        if end <= now.astimezone(LONDON) or start.date() >= end_date:
            continue
        title = event.get('summary')
        if not isinstance(title, str):
            raise ValueError('Family event title is missing')
        title = ' '.join(title.split())[:100] or 'Family event'
        rows.append({
            'start': start.date().isoformat() if start_all_day else start.isoformat(),
            'end': end.date().isoformat() if end_all_day else end.isoformat(),
            'allDay': start_all_day,
            'title': title,
        })
    rows.sort(key=lambda row: (row['start'], row['end'], row['title']))
    return {'asof': now.astimezone(timezone.utc).isoformat(),
            'through': (end_date - timedelta(days=1)).isoformat(), 'events': rows}


def main() -> None:
    now = datetime.now(LONDON)
    completed = subprocess.run(
        [str(READER_PYTHON if READER_PYTHON.is_file() else Path(sys.executable)),
         str(READER), 'json', 'Family', str(HORIZON_DAYS), now.date().isoformat()],
        capture_output=True, text=True, check=True, timeout=50,
        env=calendar_environment(),
    )
    events = json.loads(completed.stdout)
    if not isinstance(events, list):
        raise ValueError('Family reader did not return an event list')
    snapshot = project(events, now)
    subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
                    'pi', DESTINATION], input=json.dumps(snapshot).encode(),
                   check=True, timeout=20)
    print(f"Family portal snapshot updated: {len(snapshot['events'])} events through {snapshot['through']}")


if __name__ == '__main__':
    main()
