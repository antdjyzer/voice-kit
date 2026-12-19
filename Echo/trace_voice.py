"""Read the latest voice session's control timeline without printing speech or audio."""
import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path


def records(path):
    if path.exists():
        with path.open() as stream:
            for line in stream:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue  # A writer may still be appending the last record.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=Path.home() / 'Library/Application Support/Jarvis/Echo')
    parser.add_argument('--session', help='voice session UUID (default: latest session with a job)')
    args = parser.parse_args()
    database = args.state / 'delegations.sqlite3'
    with sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        session = args.session
        if not session:
            newest = db.execute('SELECT session_id FROM jobs ORDER BY created DESC LIMIT 1').fetchone()
            if not newest:
                return
            session = newest['session_id']
        jobs = db.execute('SELECT id,delegation_id,relay_id,status,delivery,delivery_id FROM jobs WHERE session_id=? ORDER BY created', (session,)).fetchall()
    print('Session:', session)
    ids = {j['relay_id'] for j in jobs}
    job_ids = {j['id'] for j in jobs}
    items = {j['delegation_id'] for j in jobs}
    deliveries = {j['delivery_id'] for j in jobs if j['delivery_id']}
    timeline = []
    for job in jobs:
        print(job['delegation_id'], job['relay_id'], job['status'], 'delivery:', job['delivery'])
    for path in sorted(args.state.glob('events.jsonl*')):
        for e in records(path):
            if (e.get('session') != session and e.get('job_id') not in job_ids
                    and e.get('id') not in items and e.get('delivery_id') not in deliveries):
                continue
            d = e.get('data', {})
            kind = d.get('type') or e.get('kind') or e['event']
            if kind.endswith('.delta') or kind == 'session.usage.updated':
                continue
            ids_only = [e.get('id'), e.get('delivery_id'), e.get('delegation_id'), e.get('event_id'), d.get('client_event_id'), d.get('event_id'), e.get('outcome')]
            timeline.append((e['at'], 'adapter', kind, ' '.join(str(v) for v in ids_only if v)))
    for e in records(args.state / 'owner-relay.log'):
        if e.get('id') in ids:
            timeline.append((e['at'], 'relay', e['event'], e['id']))
    for at, component, event, detail in sorted(timeline):
        print(datetime.fromtimestamp(at).strftime('%H:%M:%S.%f')[:-3], component, event, detail)


if __name__ == '__main__':
    main()
