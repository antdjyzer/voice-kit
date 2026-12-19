"""Single adapter-owned consumer; persist claim before sending, never resend a claim."""
import json
import sqlite3
import time
from contextlib import closing

import light_commands


def device_io():
    # The provider module is only loaded by the executing consumer.
    import fast_home
    token = fast_home.load_token()
    return lambda path, payload=None: fast_home.request(path, token, payload)


def execute(command, io):
    entity = command['entity']
    if entity not in light_commands.ROOMS.values():
        raise ValueError('Unknown lighting target')
    path = '/api/states/' + entity
    target = command['percent']
    action = command['action']
    state = io(path)
    if action in ('up', 'down'):
        old = state.get('attributes', {}).get('brightness')
        if state.get('state') == 'off':
            old = 0
        if type(old) is not int:
            raise ValueError('Brightness unavailable')
        target = max(0, min(100, round(old * 100 / 255) + (10 if action == 'up' else -10)))
        action = 'on' if target else 'off'
    if action not in ('on','off'):
        raise ValueError('Unknown lighting action')

    def matches(s):
        actual = s.get('attributes', {}).get('brightness')
        return s.get('state') == action and (action == 'off' or target is None or
            (type(actual) is int and abs(actual - target * 255 / 100) <= 1))

    if not matches(state):
        payload = {'entity_id': entity}
        if target and action == 'on':
            payload['brightness_pct'] = target
        io('/api/services/light/turn_' + action, payload)
        for attempt in range(8):
            state = io(path)
            if matches(state):
                break
            if attempt < 7:
                time.sleep(.25)
    verified = matches(state)
    evidence = {'entity_id':entity, 'state':state.get('state'), 'brightness':state.get('attributes',{}).get('brightness'),
                'expected_state':action, 'expected_percent':target, 'verified':verified, 'observed_at':time.time()}
    room = next(room for room, name in light_commands.ROOMS.items() if name == entity)
    setting = f'at {target}%' if action == 'on' and target is not None else action
    reply = f'The {room} lights are {setting}.' if verified else f'I could not verify the requested setting for the {room} lights.'
    return ('completed' if verified else 'unverified'), reply, evidence


def tick(path, factory=device_io):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        with db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT * FROM light_commands WHERE status='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return
            if time.time() - row['created'] > 120:
                db.execute("UPDATE light_commands SET status='expired',reply='This lighting request expired before execution.' WHERE id=?", (row['id'],))
                return
            # Another consumer must never overtake a live claim for this target.
            if db.execute("SELECT 1 FROM light_commands WHERE entity=? AND status='executing'", (row['entity'],)).fetchone():
                return
            db.execute("UPDATE light_commands SET status='executing' WHERE id=?", (row['id'],))
        try:
            status, reply, evidence = execute(row, factory())
        except Exception as exc:
            status, reply, evidence = 'unverified', 'I could not verify the lighting change.', {'error':type(exc).__name__}
        with db:
            db.execute("UPDATE light_commands SET status=?,reply=?,evidence=? WHERE id=?",
                       (status,reply,json.dumps(evidence),row['id']))
