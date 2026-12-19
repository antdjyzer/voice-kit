#!/usr/bin/env python3
"""Read iCloud Family events for today or tomorrow with a private five-minute cache.

The repo-owned CalDAV reader needs the iCloud application password. A caller
may provide it in the environment. For the standalone voice services,
the same password may be stored in the login Keychain under the dedicated
service below; it is read only on a cache miss and never written to the cache.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, time as day_time, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import threading
from zoneinfo import ZoneInfo


LONDON = ZoneInfo("Europe/London")
TTL_SECONDS = 300
READER = Path(__file__).resolve().parent / "readers/calendar/icloud-caldav.py"
READER_PYTHON = Path(__file__).resolve().parent / ".venv/bin/python"
DEFAULT_CACHE = Path.home() / "Library/Application Support/Jarvis/CalendarTool"
USERNAME_FILE = DEFAULT_CACHE / "icloud-username"
KEYCHAIN_SERVICE = "ai.openclaw.jarvis-family-calendar"
KEYCHAIN_ACCOUNT = "owner"


def calendar_environment() -> dict[str, str]:
    env = os.environ.copy()
    if not env.get("JARVIS_CALDAV_USERNAME"):
        username = USERNAME_FILE.read_text().strip()
        if not username:
            raise RuntimeError("Family calendar username is unavailable")
        env["JARVIS_CALDAV_USERNAME"] = username
    if env.get("APPLE_APPLICATION_PASSWORD_OWNER"):
        return env
    password = subprocess.check_output(
        ["/usr/bin/security", "find-generic-password", "-w", "-s", KEYCHAIN_SERVICE,
         "-a", KEYCHAIN_ACCOUNT], text=True, stderr=subprocess.DEVNULL, timeout=10,
    ).strip()
    if not password:
        raise RuntimeError("Family calendar credential is unavailable")
    env["APPLE_APPLICATION_PASSWORD_OWNER"] = password
    return env


def read_family(day: date, days: int = 1) -> list[dict]:
    if not READER.is_file():
        raise RuntimeError("Jarvis Family calendar reader is not installed")
    completed = subprocess.run(
        [str(READER_PYTHON if READER_PYTHON.is_file() else sys.executable),
         str(READER), "json", "Family", str(days), day.isoformat()],
        capture_output=True, text=True, timeout=35, check=True, env=calendar_environment(),
    )
    events = json.loads(completed.stdout)
    if not isinstance(events, list):
        raise ValueError("Family reader did not return an event list")
    return events


def bound(value: object) -> tuple[datetime, bool]:
    if not isinstance(value, dict):
        raise ValueError("Invalid event bound")
    if isinstance(value.get("date"), str):
        return datetime.combine(date.fromisoformat(value["date"]), day_time.min, LONDON), True
    if isinstance(value.get("dateTime"), str):
        parsed = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Timed event lacks a timezone")
        return parsed.astimezone(LONDON), False
    raise ValueError("Invalid event bound")


class DateChanged(RuntimeError):
    pass


def occurrence(raw, item):
    """Use the original occurrence for identity, even after a recurring event moves."""
    uid, rid = raw.get('uid'), raw.get('recurrence_id')
    original = None
    if rid:
        original, all_day = bound({'date' if len(rid) == 10 else 'dateTime': rid})
        if all_day != item['all_day']:
            original = None
    key = [uid, original.isoformat() if original else rid] if uid else [item]
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return digest, original


def project(events: list[dict], day: date, *, keyed=False) -> list[dict]:
    start_of_day = datetime.combine(day, day_time.min, LONDON)
    end_of_day = datetime.combine(day + timedelta(days=1), day_time.min, LONDON)
    output = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("Invalid event")
        if str(event.get("status", "CONFIRMED")).upper() == "CANCELLED":
            continue
        start, start_all_day = bound(event.get("start"))
        end, end_all_day = bound(event.get("end"))
        if start_all_day != end_all_day or end <= start:
            raise ValueError("Invalid event interval")
        if end <= start_of_day or start >= end_of_day:
            continue
        title = event.get("summary")
        if not isinstance(title, str):
            raise ValueError("Event title is missing")
        item = {
            "title": title,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "all_day": start_all_day,
            "location": event.get("location", "") if isinstance(event.get("location", ""), str) else "",
        }
        if keyed:
            key, original = occurrence(event, item)
            item['_key'] = key
            if original and original.timestamp() != start.timestamp():
                item['original_start'] = original.isoformat()
        output.append(item)
    output.sort(key=lambda item: (
        datetime.fromisoformat(item["start"]).timestamp(),
        datetime.fromisoformat(item["end"]).timestamp(), item["title"],
    ))
    return output


def private_cache_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise PermissionError("Calendar cache directory must be private")


def cached(path: Path, day: date, now: float) -> dict | None:
    try:
        if path.is_symlink() or path.stat().st_mode & 0o077:
            return None
        record = json.loads(path.read_text())
        age = now - record["fetched_at"]
        if (record.get("schema") == 1 and record.get("source") == "family"
                and record.get("date") == day.isoformat() and 0 <= age < TTL_SECONDS
                and isinstance(record.get("events"), list)):
            return record
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _write_cache(path: Path, record: dict) -> None:
    cache_dir = path.parent
    temporary = cache_dir / f".family-{os.getpid()}-{time.monotonic_ns()}.tmp"
    temporary_fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(temporary_fd, "w") as stream:
            json.dump(record, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def prune_expired(folder, pattern, now, keep):
    """Remove stale cache files on refresh without using them as history."""
    for candidate in folder.glob(pattern):
        try:
            if candidate not in keep and now - candidate.stat().st_mtime >= TTL_SECONDS:
                candidate.unlink()
        except OSError:
            pass


def _refresh(cache_dir, reference_day, days, clock, fetch, *, background=False):
    """Share one in-flight fetch across Echo, the website and foreground reads."""
    lock_path = cache_dir / "family.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if background else 0))
        except BlockingIOError:
            if background:
                return {}
            raise
        missing = {day: path for day, path in days.items() if cached(path, day, clock()) is None}
        if not missing:
            return {}
        events = fetch(min(missing), len(missing))
        records = {}
        for day in missing:
            items = project(events, day, keyed=True)
            keys = [item.pop('_key') for item in items]
            records[day] = {"schema": 1, "source": "family", "date": day.isoformat(),
                            "fetched_at": clock(), "events": items, "keys": keys}
        if datetime.fromtimestamp(clock(), LONDON).date() != reference_day:
            raise DateChanged("London date changed during refresh; retry")
        for day, record in records.items():
            _write_cache(missing[day], record)
        prune_expired(cache_dir, "family-????-??-??.json", clock(), missing.values())
        return records


def prefetch(tools, cache_dir=DEFAULT_CACHE, *, clock=time.time, fetch=read_family):
    """Warm both days with one read when Family access is enabled."""
    if "family_calendar" not in tools:
        return None

    def warm():
        try:
            reference_day = datetime.fromtimestamp(clock(), LONDON).date()
            days = [reference_day + timedelta(days=i) for i in (0, 1)]
            private_cache_dir(cache_dir)
            paths = {day: cache_dir / f"family-{day.isoformat()}.json" for day in days}
            _refresh(cache_dir, reference_day, paths, clock, fetch, background=True)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            # Never fail session startup or log event data. A foreground read can retry.
            print(f"Family prefetch unavailable ({type(error).__name__})", file=sys.stderr)

    worker = threading.Thread(target=warm, name="family-prefetch", daemon=True)
    worker.start()
    return worker


def day_snapshot(reference_day, day, cache_dir, clock, fetch):
    """Share the startup cache and lock with all single-day reads."""
    private_cache_dir(cache_dir)
    path = cache_dir / f"family-{day.isoformat()}.json"
    record = cached(path, day, clock())
    if record is not None:
        return record, True
    refreshed = _refresh(cache_dir, reference_day, {day: path}, clock, fetch)
    record = refreshed.get(day) or cached(path, day, clock())
    if datetime.fromtimestamp(clock(), LONDON).date() != reference_day:
        raise DateChanged("London date changed during refresh; retry")
    if record is None:
        raise RuntimeError("Calendar cache changed during refresh; retry")
    return record, day not in refreshed


def _read_day(offset: int, cache_dir: Path, *, clock, fetch) -> dict:
    started = time.monotonic()
    reference_day = datetime.fromtimestamp(clock(), LONDON).date()
    day = reference_day + timedelta(days=offset)
    record, hit = day_snapshot(reference_day, day, cache_dir, clock, lambda d, count: fetch(d))
    return {
        "source": "family", "date": record["date"],
        "fetched_at": datetime.fromtimestamp(record["fetched_at"], LONDON).isoformat(),
        "cache_hit": hit, "events": record["events"],
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }


def today(cache_dir: Path = DEFAULT_CACHE, *, clock=time.time, fetch=read_family) -> dict:
    return _read_day(0, cache_dir, clock=clock, fetch=fetch)


def tomorrow(cache_dir: Path = DEFAULT_CACHE, *, clock=time.time, fetch=read_family) -> dict:
    return _read_day(1, cache_dir, clock=clock, fetch=fetch)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    args = parser.parse_args()
    try:
        print(json.dumps(today(args.cache_dir), separators=(",", ":")))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # Never print CalDAV stderr or potentially private event data on failure.
        print(f"Calendar read unavailable ({type(error).__name__})", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
