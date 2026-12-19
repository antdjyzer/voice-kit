#!/usr/bin/env python3
"""
Deterministic "how is Student doing today on spelling?" report.

Reusable end-to-end:
  1. Loads cached tokens from Jarvis's private Readers credentials directory
  2. Refreshes the Cognito access_token if it has expired
  3. Persists the refreshed tokens back to the credentials file
  4. Fetches https://api.spellingninjas.com/api/progress
  5. Replays the app's deterministic mastery logic
     (mirrors src/pages/profileProgressSummary.ts + masteryThresholds.ts)
  6. Prints a human summary or JSON for today (or --date YYYY-MM-DD)

Credentials file format (JSON):
{
  "access_token": "...",      # optional, will be refreshed
  "refresh_token": "...",     # required
  "expires_at": 1234567890,   # optional, unix seconds
  "client_id": "REPLACE_WITH_CLIENT_ID",
  "token_url": "https://auth.example.invalid/oauth2/token",
  "username": "student"
}

Usage:
  python3 today-summary.py
  python3 today-summary.py --json
  python3 today-summary.py --date 2026-04-06
  python3 today-summary.py --creds /path/to/creds.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

DEFAULT_CREDS = Path.home() / "Library/Application Support/Jarvis/Readers/credentials/spellingninjas-student.json"
WORDS_TS = Path(__file__).resolve().with_name("words.ts")
PROGRESS_URL = "https://api.spellingninjas.com/api/progress"
DEFAULT_TOKEN_URL = "https://auth.example.invalid/oauth2/token"
DEFAULT_CLIENT_ID = "REPLACE_WITH_CLIENT_ID"
MASTERY_THRESHOLD = 10  # mirrors src/config/masteryThresholds.ts


def load_creds(path: Path) -> dict:
    if not path.exists():
        sys.exit(f"ERROR: credentials file not found: {path}")
    return json.loads(path.read_text())


def save_creds(path: Path, creds: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(creds, indent=2))


def token_expired(creds: dict, skew: int = 60) -> bool:
    exp = creds.get("expires_at")
    if not exp:
        return True
    return time.time() + skew >= float(exp)


def refresh_access_token(creds: dict) -> dict:
    token_url = creds.get("token_url", DEFAULT_TOKEN_URL)
    client_id = creds.get("client_id", DEFAULT_CLIENT_ID)
    refresh_token = creds.get("refresh_token")
    if not refresh_token:
        sys.exit("ERROR: credentials file is missing refresh_token")

    resp = requests.post(
        token_url,
        data={
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
        timeout=20,
    )
    if not resp.ok:
        sys.exit(f"ERROR: token refresh failed ({resp.status_code}): {resp.text[:500]}")
    payload = resp.json()
    creds["access_token"] = payload["access_token"]
    if payload.get("id_token"):
        creds["id_token"] = payload["id_token"]
    if payload.get("refresh_token"):
        creds["refresh_token"] = payload["refresh_token"]
    creds["expires_at"] = int(time.time()) + int(payload.get("expires_in", 3600))
    return creds


def fetch_progress(access_token: str) -> list[dict]:
    resp = requests.get(
        PROGRESS_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()


def parse_words_by_category(words_ts: Path) -> dict[str, list[str]]:
    if not words_ts.exists():
        return {}
    text = words_ts.read_text()
    pairs = re.findall(
        r"\{\s*text:\s*'([^']+)'\s*,\s*year:\s*[12]\s*,\s*category:\s*'([^']+)'\s*\}",
        text,
    )
    out: dict[str, list[str]] = {}
    for word, category in pairs:
        bucket = out.setdefault(category, [])
        if word not in bucket:
            bucket.append(word)
    return out


def build_daily_mastered(progress_map: dict[str, list[dict]]) -> dict[str, dict]:
    """Mirror buildDailyMasteredWords from profileProgressSummary.ts."""
    daily: dict[str, dict] = {}

    for word_id, attempts in progress_map.items():
        if not attempts:
            continue
        consecutive = 0
        was_mastered = False
        for a in attempts:
            day = a["date"].split("T")[0]
            if a.get("correct"):
                consecutive += 1
                if consecutive == MASTERY_THRESHOLD and not was_mastered:
                    bucket = daily.setdefault(
                        day, {"mastered": [], "unmastered": [], "remastered": []}
                    )
                    bucket["mastered"].append(word_id)
                    was_mastered = True
            else:
                if was_mastered and consecutive >= MASTERY_THRESHOLD:
                    bucket = daily.setdefault(
                        day, {"mastered": [], "unmastered": [], "remastered": []}
                    )
                    if word_id not in bucket["unmastered"]:
                        bucket["unmastered"].append(word_id)
                    was_mastered = False
                consecutive = 0

    for day_data in daily.values():
        remastered = [w for w in day_data["mastered"] if w in day_data["unmastered"]]
        if remastered:
            day_data["remastered"] = remastered
            day_data["mastered"] = [
                w for w in day_data["mastered"] if w not in remastered
            ]
            day_data["unmastered"] = [
                w for w in day_data["unmastered"] if w not in remastered
            ]
    return daily


def summarise(progress_data: list[dict], date_key: str) -> dict:
    progress_map = {item["wordId"]: item.get("progress", []) for item in progress_data}
    daily = build_daily_mastered(progress_map)
    words_by_category = parse_words_by_category(WORDS_TS)

    attempts_today = 0
    correct_today = 0
    wrong_today = 0
    attempted_word_ids: set[str] = set()
    per_word: dict[str, dict] = {}

    for word_id, attempts in progress_map.items():
        today_attempts = [a for a in attempts if a["date"].split("T")[0] == date_key]
        if not today_attempts:
            continue
        attempted_word_ids.add(word_id)
        c = sum(1 for a in today_attempts if a.get("correct"))
        w = sum(1 for a in today_attempts if not a.get("correct"))
        attempts_today += len(today_attempts)
        correct_today += c
        wrong_today += w
        per_word[word_id] = {
            "attempts": len(today_attempts),
            "correct": c,
            "wrong": w,
            "values": [a.get("attempt") for a in today_attempts],
        }

    green = daily.get(date_key, {}).get("mastered", [])
    remastered = daily.get(date_key, {}).get("remastered", [])

    mini_tests = sorted(
        category
        for category, category_words in words_by_category.items()
        if category_words and all(w in attempted_word_ids for w in category_words)
    )

    return {
        "date": date_key,
        "attemptsToday": attempts_today,
        "correctToday": correct_today,
        "wrongToday": wrong_today,
        "greenWordsToday": green,
        "metThreeGreenTarget": len(green) >= 3,
        "bonusGreenWords": max(0, len(green) - 3),
        "remasteredToday": remastered,
        "miniTestsToday": mini_tests,
        "attemptedWordsToday": sorted(attempted_word_ids),
        "attemptsByWordToday": per_word,
    }


def render_human(summary: dict) -> str:
    green = summary["greenWordsToday"]
    remastered = summary["remasteredToday"]
    mini = summary["miniTestsToday"]
    lines = [
        f"Spelling — {summary['date']}",
        f"- 3 words green today: {'✅' if summary['metThreeGreenTarget'] else '❌'}",
        f"- Words green today: {len(green)}"
        + (f" ({', '.join(green)})" if green else ""),
        f"- Bonus extra greens: {summary['bonusGreenWords']}",
        f"- Attempts today: {summary['attemptsToday']} "
        f"({summary['correctToday']} right / {summary['wrongToday']} wrong)",
        f"- Remastered today: {', '.join(remastered) if remastered else 'none'}",
        f"- Mini tests completed: {', '.join(mini) if mini else 'none'}",
    ]
    if summary["attemptsByWordToday"]:
        lines.append("- Words touched today:")
        for word, data in sorted(summary["attemptsByWordToday"].items()):
            lines.append(
                f"    • {word}: {data['correct']}/{data['attempts']} correct"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--creds", type=Path, default=DEFAULT_CREDS)
    parser.add_argument(
        "--date",
        default=datetime.now(timezone.utc).date().isoformat(),
        help="YYYY-MM-DD (UTC). Default: today (UTC).",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    creds = load_creds(args.creds)
    if token_expired(creds) or not creds.get("access_token"):
        creds = refresh_access_token(creds)
        save_creds(args.creds, creds)

    try:
        progress_data = fetch_progress(creds["access_token"])
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 401:
            creds = refresh_access_token(creds)
            save_creds(args.creds, creds)
            progress_data = fetch_progress(creds["access_token"])
        else:
            raise

    summary = summarise(progress_data, args.date)
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(render_human(summary))


if __name__ == "__main__":
    main()
