#!/usr/bin/env python3
"""Supervised launchd entrypoint; rotate private startup diagnostics then exec.

launchd retries when the private LAN address is not yet available. Missing or
locked Keychain at wake fails only that session; the next wake retries normally.
No stale microphone stream or backend job is resumed automatically.
"""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
STATE = Path.home() / 'Library/Application Support/Jarvis/Echo'
STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
os.umask(0o077)
log = STATE / 'service.log'
# Keep two <=1MiB historic startup logs. Normal operation writes sparse startup
# messages here; private event/transcript retention remains separately managed.
if log.exists() and log.stat().st_size >= 1024 * 1024:
    old = log.with_suffix('.log.1')
    if old.exists():
        os.replace(old, log.with_suffix('.log.2'))
    os.replace(log, old)
fd = os.open(log, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
os.fchmod(fd, 0o600)
os.dup2(fd, 1)
os.dup2(fd, 2)
os.close(fd)
os.execv(sys.executable, [sys.executable, '-u', str(ROOT / 'adapter.py'), *sys.argv[1:]])
