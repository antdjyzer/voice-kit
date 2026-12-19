#!/usr/bin/env python3
"""Fetch a bounded JSON projection of the iCloud Family calendar."""
from datetime import date, datetime, timedelta
import json
import logging
import os
import sys
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Europe/London')


def encode(event):
    item = event.icalendar_component

    def bound(key):
        value = item.decoded(key)
        return {'dateTime' if isinstance(value, datetime) else 'date': value.isoformat()}

    return {
        'uid': str(item.get('uid', '')),
        'recurrence_id': item.decoded('RECURRENCE-ID').isoformat() if 'RECURRENCE-ID' in item else None,
        'summary': str(item.get('summary', '')),
        'start': bound('dtstart'),
        'end': bound('dtend'),
        'location': str(item.get('location', '')),
        'status': str(item.get('status', 'CONFIRMED')),
    }


def read(args):
    if len(args) != 4 or args[:2] != ['json', 'Family']:
        raise ValueError('Expected json Family DAYS YYYY-MM-DD')
    days = int(args[2])
    if not 1 <= days <= 90:
        raise ValueError('Expected a range of 1 to 90 days')
    start = datetime.combine(date.fromisoformat(args[3]), datetime.min.time(), TZ)
    end = start + timedelta(days=days)
    user = os.environ.get('JARVIS_CALDAV_USERNAME')
    password = os.environ.get('APPLE_APPLICATION_PASSWORD_OWNER')
    if not user or not password:
        raise RuntimeError('Family credentials unavailable')

    import caldav
    logging.getLogger('caldav').setLevel(logging.ERROR)
    client = caldav.DAVClient(url='https://caldav.icloud.com', username=user,
                              password=password, timeout=25, ssl_verify_cert=True,
                              require_tls=True, huge_tree=False, enable_rfc6764=False,
                              auth_type='basic')
    matches = [c for c in client.principal().calendars() if c.get_display_name() == 'Family']
    if len(matches) != 1:
        raise RuntimeError('Family calendar absent or ambiguous')
    events = matches[0].search(start=start, end=end, event=True, expand=True)
    rows = (encode(event) for event in events)
    return sorted((row for row in rows if row['status'].upper() != 'CANCELLED'),
                  key=lambda row: next(iter(row['start'].values())))


if __name__ == '__main__':
    try:
        print(json.dumps(read(sys.argv[1:])))
    except Exception as exc:
        print(f'Family read failed ({type(exc).__name__})', file=sys.stderr)
        sys.exit(1)
