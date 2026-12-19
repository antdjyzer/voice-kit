"""Voice command admission. No device client, credentials, or device writes."""
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

ROOMS = {
    'office': 'light.office', 'kitchen': 'light.kitchen', 'living room': 'light.living_room',
    'lounge': 'light.living_room', 'dining room': 'light.dining', 'loft': 'light.loft',
    "student's room": 'light.students_room', "student's bedroom": 'light.students_room',
    "guest's room": 'light.guests_room', "guest's bedroom": 'light.guests_room',
    'bathroom': 'light.sample_bathroom', 'porch': 'light.porch',
}
ROOM = '(?:' + '|'.join(map(re.escape, ROOMS)) + ')'
TARGET = rf"(?:(?:the |my )?{ROOM} (?:lights?|lamps?)|(?:the )?(?:lights?|lamps?) in (?:the |my )?{ROOM}|them|those lights|it)"
NUMBER = {'ten':10, 'twenty':20, 'fifty':50, 'one hundred':100}
DB = Path.home() / 'Library/Application Support/Jarvis/Echo/delegations.sqlite3'


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS light_commands (
        id TEXT PRIMARY KEY, conversation TEXT NOT NULL, client TEXT, delegation TEXT,
        entity TEXT NOT NULL, action TEXT NOT NULL, percent INTEGER, created REAL NOT NULL,
        status TEXT NOT NULL, evidence TEXT, reply TEXT, acknowledged INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS light_focus (
        conversation TEXT PRIMARY KEY, entity TEXT, updated REAL, last_id TEXT)""")


def parse(text):
    text = re.sub(r'[,.!?]+', ' ', text.lower().replace('’', "'"))
    text = ' '.join(text.split())
    text = re.sub(r'^(?:(?:hey|jarvis|please|sorry|actually|i meant|oh yeah|eh|thanks|can you|could you) )+', '', text)
    # ASR can join an acknowledgement and the next request in one span.
    # Strip only observed non-imperative lead-ins, not arbitrary clauses.
    text = re.sub(r"^(?:hello just checking how you're doing |they've turned (?:off|on) now (?:eh )?)", "", text)
    text = re.sub(r"^(?:can|could) you ", "", text)
    text = text.removesuffix(' please')
    brightness = re.fullmatch(rf'(?:dim|set|turn) ({TARGET}) to (\d{{1,3}}|ten|twenty|fifty|one hundred)\s*(?:%|per ?cent)', text)
    if brightness:
        target, value = brightness.groups()
        percent = int(value) if value.isdigit() else NUMBER[value]
        if percent > 100:
            return None
        action = 'on' if percent else 'off'
    else:
        command = re.fullmatch(rf'(?:turn|switch) (?:(on|off|up|down) ({TARGET})|({TARGET}) (on|off|up|down))', text)
        if not command:
            return None
        before, right, left, after = command.groups()
        action, target, percent = before or after, left or right, None
    entity = next((entity for room, entity in ROOMS.items() if room in target), None)
    return entity, action, percent


def admit(db, identity, conversation, text, *, client=None, delegation=None):
    """Caller holds a write transaction; focus, supersession and insert commit together."""
    if db.execute('SELECT 1 FROM light_commands WHERE id=?', (identity,)).fetchone():
        return True
    now = time.time()
    prior = db.execute('SELECT entity, updated, last_id FROM light_focus WHERE conversation=?', (conversation,)).fetchone()
    intent = parse(text)
    if not intent:
        db.execute('DELETE FROM light_focus WHERE conversation=?', (conversation,))
        return False
    entity, action, percent = intent
    if not entity and prior and now - prior[1] <= 120:
        entity = prior[0]
    if not entity:
        db.execute("""INSERT INTO light_commands(id,conversation,client,delegation,entity,action,created,status,reply)
                      VALUES(?,?,?,?,?,?,?,'clarify','Which room’s lights did you mean?')""",
                   (identity,conversation,client,delegation,'',action,now))
        return True
    if prior and prior[0] == entity and now - prior[1] <= 120 and re.search(r"\b(?:sorry|instead|actually|i meant|correction)\b", text, re.I):
        db.execute("""UPDATE light_commands SET status='superseded',reply='Replaced by your correction before execution.'
                      WHERE id=? AND status='queued'""", (prior[2],))
    db.execute("""INSERT INTO light_commands(id,conversation,client,delegation,entity,action,percent,created,status)
                  VALUES(?,?,?,?,?,?,?,?,'queued')""", (identity,conversation,client,delegation,entity,action,percent,now))
    db.execute('INSERT OR REPLACE INTO light_focus VALUES(?,?,?,?)', (conversation, entity, now, identity))
    return True


def result(path, identity):
    """Receipt lookup is physically read-only and cannot import or call the executor."""
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT id,entity,action,percent,status,reply,evidence FROM light_commands WHERE id=?', (identity,)).fetchone()
        if row is None:
            return None
        value = dict(row)
        value['evidence'] = json.loads(value['evidence']) if value['evidence'] else None
        return value
