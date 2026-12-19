"""Local deployment checks for either voice environment. No backend calls."""
import fcntl
from pathlib import Path
import socket
import sqlite3
import time
from contextlib import closing


def relay_ready(state: Path) -> bool:
    """Both the owner and its IPC child must hold their locks and accept connections."""
    try:
        for name in ('owner-relay.lock', 'relay.lock'):
            with (state / name).open('rb') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                return False
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(1)
            client.connect(str(state / 'relay.sock'))
        return True
    except OSError:
        return False


def wait_for_relay(state: Path) -> None:
    for _ in range(20):
        if relay_ready(state):
            return
        time.sleep(1)
    raise RuntimeError('Owner relay did not become ready')


def pending_jobs(ledger: Path, *, first_install=False) -> int:
    """Check the selected ledger and unsealed relay claims, including after a restart."""
    spool = ledger.parent / 'relay-spool'
    claims = sum(not path.with_name(path.name.replace('.claimed.json', '.result.json')).exists()
                 for path in spool.glob('*.claimed.json'))
    if not ledger.is_file():
        if first_install:
            return claims
        raise RuntimeError('Voice job ledger is unavailable')
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True, timeout=3)) as db:
        jobs = db.execute("""SELECT count(*) FROM jobs WHERE status NOT IN
            ('completed','failed','needs_clarification','superseded','expired','unverified')""").fetchone()[0]
        lights = db.execute("""SELECT count(*) FROM light_commands
            WHERE status IN ('queued','executing')""").fetchone()[0]
    return jobs + lights + claims
