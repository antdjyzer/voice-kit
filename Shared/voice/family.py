"""Read-only, bounded Family calendar queries shared by Bridge and Echo."""
from __future__ import annotations

from datetime import date, datetime, time as wall_time, timedelta
import fcntl
import json
import os
import re
import secrets
import threading
import time
import unicodedata

import calendar_today as family
from .query_schema import FIELDS, VIEWS

DAY = timedelta(days=1)
LONDON = family.LONDON
WEEKDAYS = 'monday tuesday wednesday thursday friday saturday sunday'.split()


class Clarify(ValueError):
    """Only application-owned messages are safe to return to the model."""


def day_for(value, base):
    if value == 'today':
        return base
    if value == 'tomorrow':
        return base + DAY
    if value in WEEKDAYS:
        return base + (WEEKDAYS.index(value) - base.weekday()) % 7 * DAY
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise Clarify('Which calendar date did you mean?')


def window(start, end, today, view, title):
    monday = today - today.weekday() * DAY
    saturday = monday + 5 * DAY
    if start == 'next_weekend':
        raise Clarify(f'Which weekend, {saturday:%d %B} to {saturday+DAY:%d %B} '
                      f'or {saturday+7*DAY:%d %B} to {saturday+8*DAY:%d %B}?')
    periods = {
        'this_week': (monday, monday + 6 * DAY),
        'rest_of_week': (today, monday + 6 * DAY),
        'next_week': (monday + 7 * DAY, monday + 13 * DAY),
        'this_weekend': (saturday, saturday + DAY),
        'following_weekend': (saturday + 7 * DAY, saturday + 8 * DAY),
    }
    if start in periods and not end:
        return periods[start]
    if not start and not end:
        if view in ('find', 'next'):
            return today, today + (89 if title else 30) * DAY
        raise Clarify('Which date or range should I check?')
    first = day_for(start, today)
    if abs((first - today).days) > 366:
        raise Clarify('Please choose dates within a year of today.')
    last = day_for(end, first if end in WEEKDAYS else today) if end else first
    if last < first or (last - first).days >= 31 or abs((last - today).days) > 366:
        raise Clarify('Please choose up to 31 consecutive days within a year of today.')
    return first, last


def time_bound(value):
    if not value:
        return None
    if value == 'after_school':
        raise Clarify('What time does school finish?')
    if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
        raise Clarify('What time should I use?')
    return wall_time.fromisoformat(value)


def words(text):
    return set(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', text).casefold()))


def project_range(raw_events, first, last):
    if not isinstance(raw_events, list):
        raise ValueError('Invalid Family result')
    by_id = {}
    for raw in raw_events:
        if not isinstance(raw, dict):
            raise ValueError('Invalid Family event')
        if str(raw.get('status', '')).upper() == 'CANCELLED':
            continue
        start, _ = family.bound(raw.get('start'))
        # Project once, including overnight and multi-day events.
        day = max(first, start.date())
        if day > last:
            continue
        items = family.project([raw], day, keyed=True)
        if not items:
            continue
        item = items[0]
        key = item.pop('_key')
        if key in by_id and by_id[key] != item:
            raise ValueError('Conflicting occurrences')
        by_id[key] = item
    return by_id


def snapshot(first, last, cache_dir, clock, fetch):
    """Cache an entire verified interval atomically. Never combine partial day results."""
    folder = cache_dir / 'ranges'
    family.private_cache_dir(cache_dir)
    family.private_cache_dir(folder)
    path = folder / f'{first}_{last}.json'
    fd = os.open(folder / 'refresh.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() and not path.is_symlink() and not path.stat().st_mode & 0o077:
            try:
                old = json.loads(path.read_text())
                age = clock() - old['fetched_at']
                if (old.get('schema') == 2 and old.get('start') == str(first)
                        and old.get('end') == str(last) and isinstance(old['items'], dict)
                        and 0 <= age < family.TTL_SECONDS):
                    return old, True
            except (OSError, KeyError, ValueError, TypeError):
                pass
        raw = fetch(first, (last-first).days + 1)
        record = {'schema': 2, 'start': str(first), 'end': str(last),
                  'items': project_range(raw, first, last), 'fetched_at': clock()}
        family._write_cache(path, record)
        family.prune_expired(folder, '????-??-??_????-??-??.json', clock(), {path})
        return record, False


def instant(value):
    return datetime.fromisoformat(value).timestamp()


def clashes(events):
    """Return only positive intersections of timed entries, with a bounded payload."""
    output = []
    timed = [item for item in events if not item['all_day']]
    for i, earlier in enumerate(timed):
        for later in timed[i+1:]:
            end = min(earlier['end'], later['end'], key=instant)
            seconds = instant(end) - instant(later['start'])
            if seconds <= 0:
                break
            output.append({'events': [earlier['title'], later['title']], 'start': later['start'],
                           'end': end, 'minutes': seconds / 60})
            if len(output) == 12:
                return output
    return output


class CalendarSession:
    """References are random, scoped to one authenticated conversation and never persisted."""
    def __init__(self, *, cache_dir=family.DEFAULT_CACHE, clock=time.time, fetch=family.read_family):
        self.cache_dir, self.clock, self.fetch = cache_dir, clock, fetch
        self.refs = {}
        self.lock = threading.Lock()

    def query(self, args, tools):
        started = time.monotonic()
        if 'family_calendar' not in tools:
            raise PermissionError('Family calendar disabled')
        with self.lock:
            try:
                result = self._read(args)
            except Clarify as exc:
                result = {'status': 'needs_clarification', 'question': str(exc), 'cache_hit': None}
        return {'status': 'completed', 'source': 'family', 'timezone': 'Europe/London', **result,
                'elapsed_ms': round((time.monotonic() - started) * 1000, 1)}

    def _read(self, args):
        if (not isinstance(args, dict) or set(args) != set(FIELDS)
                or any(not isinstance(s, str) or len(s) > 100 for s in args.values())
                or args['view'] not in VIEWS):
            raise Clarify('Please specify the Family calendar question again.')
        args = dict(args)
        for field in ('start', 'end'):
            args[field] = args[field].strip().casefold().replace(' ', '_')
        if args['start'] in ('weekend', 'the_weekend'):
            args['start'] = 'this_weekend'
        view = args['view']
        title = words(args['title'])
        now = datetime.fromtimestamp(self.clock(), LONDON)
        today = now.date()
        after, before = time_bound(args['after']), time_bound(args['before'])
        if after and before and after >= before:
            raise Clarify('What start and end times should I use on the same day?')
        if view == 'detail':
            selected = self.refs.get(args['ref'])
            if not selected or any(args[k] for k in ('title', 'start', 'end', 'after', 'before')):
                raise Clarify('Which calendar event did you mean?')
            first, last, wanted = selected
        else:
            if args['ref'] or (args['title'] and not title) or (view == 'find' and not title):
                raise Clarify('Which event should I look for?')
            first, last = window(args['start'], args['end'], today, view, title)
        if first == last and first in (today, today + DAY):
            # Reuse the two dates warmed together on voice-session startup.
            try:
                daily, hit = family.day_snapshot(today, first, self.cache_dir, self.clock, self.fetch)
            except family.DateChanged:
                raise Clarify('The date just changed. Which date should I check?') from None
            keys = daily.get('keys')
            if keys is None:  # A previous build may have warmed the shared cache.
                keys = [family.occurrence({}, item)[0] for item in daily['events']]
            # The live Mac Bridge uses Python 3.9, before zip(strict=True).
            if len(keys) != len(daily['events']):
                raise ValueError('Mismatched calendar keys and events')
            items = dict(zip(keys, daily['events']))
            if len(items) != len(keys):
                raise ValueError('Conflicting occurrences')
            record = {'items': items, 'fetched_at': daily['fetched_at']}
        else:
            record, hit = snapshot(first, last, self.cache_dir, self.clock, self.fetch)
        now = datetime.fromtimestamp(self.clock(), LONDON)
        if now.date() != today:
            raise Clarify('The date just changed. Which date should I check?')
        if view == 'detail' and wanted not in record['items']:
            raise Clarify('That event is no longer in the checked dates. Which event should I look for?')
        events = []
        for key, item in record['items'].items():
            if view == 'detail' and key != wanted:
                continue
            if not title <= words(item['title']):
                continue
            start, end = instant(item['start']), instant(item['end'])
            if ((args['start'] == 'rest_of_week' or (view == 'find' and not args['start']))
                    and end <= now.timestamp()):
                continue
            at = datetime.fromtimestamp(start, LONDON).time()
            if (after or before) and (item['all_day'] or (after and at < after) or (before and at >= before)):
                continue
            state = 'finished' if end <= now.timestamp() else 'ongoing' if start < now.timestamp() else 'upcoming'
            events.append((key, {**item, 'state': state}))
        events.sort(key=lambda pair: (instant(pair[1]['start']), pair[1]['title']))
        if view == 'next':
            def next_start(all_day):
                return next((instant(e['start']) for _, e in events
                             if e['all_day'] == all_day and e['state'] == 'upcoming'), None)
            timed, all_day = next_start(False), next_start(True)
            if title:
                earliest = min((t for t in (timed, all_day) if t is not None), default=None)
                events = [(k, e) for k, e in events if instant(e['start']) == earliest]
            else:
                events = [(k, e) for k, e in events if e['state'] == 'ongoing'
                          or instant(e['start']) in (timed, all_day)]
        visible = []
        for key, event in events[:48]:
            ref = secrets.token_hex(5)
            self.refs[ref] = (first, last, key)
            visible.append({**event, 'ref': ref})
        self.refs = dict(list(self.refs.items())[-144:])
        coverage = {'days_checked': (last - first).days + 1}
        if title:
            coverage['attendance'] = 'Unconfirmed. Names in titles are clues only.'
        if title and not events:
            coverage['no_match'] = (f"No matching Family title in the {coverage['days_checked']} days "
                                    f"checked from {first:%d %B %Y} through {last:%d %B %Y}.")
        return {**coverage, 'view': view, 'from': str(first), 'through': str(last), 'now': now.isoformat(),
                'fetched_at': datetime.fromtimestamp(record['fetched_at'], LONDON).isoformat(),
                'cache_hit': hit, 'events': visible, 'total': len(events),
                'truncated': len(events) > len(visible), 'overlaps': clashes(visible),
                'change_history_available': False,
                'matching_titles': len(events) if title else None,
                'attendees_available': False}
