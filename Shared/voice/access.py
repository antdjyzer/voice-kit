"""Device credentials, outside source snapshots."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
import hmac
import secrets
import sqlite3

from . import ENVIRONMENTS, INTERFACES, read_policy, load_voice, validate

DATA = Path.home() / 'Library/Application Support/Jarvis/VoiceAccess'


@dataclass(frozen=True)
class Identity:
    device: str
    profile: str
    room: str
    tools: frozenset

    @property
    def owner(self):
        return self.profile == 'owner' and 'ask_henry' in self.tools


class Access:
    def __init__(self, base, environment, policy=None):
        if environment not in ENVIRONMENTS:
            raise ValueError('Unknown environment')
        self.environment = environment
        self.policy = validate(policy) if policy is not None else read_policy()
        folder = Path(base) / environment
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)
        self.path = folder / 'access.sqlite3'
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS bindings (
                    device TEXT PRIMARY KEY, profile TEXT, interface TEXT, digest TEXT UNIQUE);
            """)
        self.path.chmod(0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            with db:
                yield db
        finally:
            db.close()

    def issue(self, key):
        d = self.policy['devices'][key]
        if d['environment'] != self.environment:
            raise ValueError('Wrong environment')
        token = secrets.token_urlsafe(36)
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO bindings VALUES(?,?,?,?)',
                       (key, d['profile'], d['interface'], hashlib.sha256(token.encode()).hexdigest()))
        return token

    def revoke(self, key):
        with self.db() as db:
            db.execute('DELETE FROM bindings WHERE device=?', (key,))

    def identify(self, token, surface, legacy=''):
        if not token or not token.isascii():
            return None
        if legacy and hmac.compare_digest(token, legacy):
            # Shared pre-registry credentials can never prove an owner's identity.
            return Identity('legacy-' + surface, 'household', '',
                            frozenset(self.policy['profiles']['household']))
        with self.db() as db:
            row = db.execute('SELECT device,profile,interface FROM bindings WHERE digest=?',
                             (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not row:
            return None
        key, profile, interface = row
        d = self.policy['devices'].get(key)
        if (not d or d['environment'] != self.environment or d['interface'] != interface
                or d['profile'] != profile or INTERFACES[interface] != surface):
            return None
        return Identity(key, profile, d['room'], frozenset(self.policy['profiles'][profile]))

    def session(self, who, surface):
        policy = {**self.policy, 'profiles': dict(self.policy['profiles'])}
        policy['profiles'][who.profile] = [n for n in policy['profiles'][who.profile] if n in who.tools]
        config = load_voice(surface, profile=who.profile, room=who.room, policy=policy)
        if 'family_calendar' in who.tools:
            stamp = datetime.now(ZoneInfo('Europe/London')).strftime('London session start: %A %Y-%m-%d %H:%M %Z')
            for role in ('live', 'responses'):
                config[role]['instructions'] += '\n' + stamp
        return config
