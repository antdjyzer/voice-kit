"""Student-only homework exporter for a refresh worker, never the query path.

Run from Shared: python3 -m fast_tools.student_source [--workspace PATH]
There is no dated school timetable feed. Do not substitute the homework notes
or the previous year's curriculum for a verified school day.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

WORKSPACE = Path.home() / ".openclaw" / "workspace-example"
LONDON = ZoneInfo("Europe/London")
TTRS_SCRIPT = "skills/ttrs-stats/scripts/ttrs_stats.py"
SPELLING_SCRIPT = "skills/spelling-progress/scripts/today-summary.py"
# Both collectors run concurrently within CommandSource's 20-second budget.
COLLECTOR_TIMEOUT = 15


def _spelling_summary(script, day):
    """Reuse the existing read and summary functions, not its token-writing CLI."""
    spec = importlib.util.spec_from_file_location("student_spelling_collector", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    credentials = module.load_creds(module.DEFAULT_CREDS)
    if not credentials.get("access_token") or module.token_expired(credentials):
        # Refresh might rotate the owner's token. Leave that to its owner.
        raise ValueError("No usable cached access token")
    progress = module.fetch_progress(credentials["access_token"])
    if not isinstance(progress, list):
        raise ValueError("Unexpected spelling progress format")
    return module.summarise(progress, day)


def _run_json(argv):
    result = subprocess.run(
        argv, capture_output=True, check=True, timeout=COLLECTOR_TIMEOUT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    if len(result.stdout) > 2_100_000:
        raise ValueError("Source response too large")
    return json.loads(result.stdout)


def _count(obj, key):
    value = obj[key]
    if type(value) is not int or value < 0:
        raise ValueError("Invalid activity count")
    return value


def _ttrs_metrics(payload, day):
    if payload.get("status") == "expected_unavailable" and payload.get("verified") is False:
        return None, "expected_unavailable"
    row, = payload["days"]
    if row["date"] != day or row["raw"]["source"] not in ("gameLog", "classStats"):
        raise ValueError("TTRS day or source not verified")
    summary = row["summary"]
    return {
        "method": row["raw"]["source"],
        "seconds_played": _count(summary, "secondsPlayed"),
        "correct_answers": _count(summary, "correctAnswers"),
        "wrong_answers": _count(summary, "wrongAnswers"),
    }, "verified"


def _spelling_metrics(payload, day):
    if payload["date"] != day or not isinstance(payload["greenWordsToday"], list):
        raise ValueError("Spelling day or summary not verified")
    attempts = _count(payload, "attemptsToday")
    correct = _count(payload, "correctToday")
    wrong = _count(payload, "wrongToday")
    if correct + wrong != attempts:
        raise ValueError("Inconsistent spelling summary")
    green_count = len(payload["greenWordsToday"])
    return {
        "attempts": attempts, "correct": correct, "wrong": wrong,
        "new_green_words": green_count, "met_three_green_target": green_count >= 3,
    }, "verified"


def _observe(argv, parse, source, day, date_basis, run, clock):
    # Use the start of collection as a conservative lower bound for observation.
    observed_at = clock()
    try:
        metrics, status = parse(run(argv), day)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        # Never surface raw output, credentials, or process error strings.
        metrics, status = None, "unavailable"
    return {
        "source": source, "status": status, "verified": status == "verified",
        "observed_at": observed_at if status == "verified" else None,
        "date_basis": date_basis, "activity": metrics, "completion": "unknown",
    }


def export_homework(workspace=WORKSPACE, *, run=_run_json, clock=time.time):
    """Collect a fresh, dated practice record with independent verification."""
    observed_at = clock()
    day = datetime.fromtimestamp(observed_at, LONDON).date().isoformat()
    workspace = Path(workspace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        ttrs = pool.submit(
            _observe,
            [sys.executable, str(workspace / TTRS_SCRIPT), "--date", day, "--json"],
            _ttrs_metrics, "Times Tables Rock Stars", day, "Europe/London", run, clock,
        )
        spelling = pool.submit(
            _observe,
            [sys.executable, str(Path(__file__).resolve()), "--spelling-day", day,
             "--workspace", str(workspace)],
            _spelling_metrics, "SpellingNinjas", day, "UTC", run, clock,
        )
        record = {
            "ttrs": ttrs.result(),
            "spelling": spelling.result(),
            "reading": {"status": "unverified", "completion": "unknown"},
            "handwriting": {"status": "unverified", "completion": "unknown"},
            "assignments": {"source": "Google Classroom", "status": "unavailable"},
        }
    return {
        "observed_at": observed_at, "source": "Student homework live practice collectors",
        "data": {"children": {"student": {day: record}}},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=WORKSPACE)
    parser.add_argument("--spelling-day", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.spelling_day:
        try:
            payload = _spelling_summary(args.workspace / SPELLING_SCRIPT, args.spelling_day)
        except (Exception, SystemExit):
            return 1
    else:
        payload = export_homework(args.workspace)
    print(json.dumps(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
