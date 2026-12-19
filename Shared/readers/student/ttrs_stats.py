#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests

APP_VERSION = "4.26.0402.1517"
PLAY_ORIGIN = "https://play.ttrockstars.com"
API_BASE = "https://ttrockstars.com"
NEST_BASE = "https://nest.ttrockstars.com"
API_PREFIX = "/apiV3/a/e/"
DEFAULT_TIMEZONE = "Europe/London"
DEFAULT_CREDS_PATH = Path.home() / "Library/Application Support/Jarvis/Readers/credentials/ttrs-student.json"


class TTRSError(RuntimeError):
    pass


@dataclass
class LoginResult:
    token: str
    user_id: str
    org_id: str
    band_id: str | None
    user: dict[str, Any]
    organisation: dict[str, Any]


class TTRSClient:
    def __init__(self, session: requests.Session | None = None) -> None:
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Content-Type": "application/json",
                "Origin": PLAY_ORIGIN,
                "Referer": f"{PLAY_ORIGIN}/",
                "User-Agent": "Mozilla/5.0",
            }
        )

    def _post(self, namespace: str, endpoint: str, body: dict[str, Any], *, auth_token: str | None = None) -> dict[str, Any]:
        url = urljoin(API_BASE, f"{API_PREFIX}{namespace}/f/{endpoint}")
        headers = {}
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"
        response = self.session.post(
            url,
            data=json.dumps({"v": APP_VERSION, "d": "web", "b": body}),
            headers=headers,
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise TTRSError(str(payload["error"]))
        return payload

    def find_school(self, school_name: str) -> dict[str, Any]:
        queries = school_search_queries(school_name)
        seen_ids: set[str] = set()
        schools: list[dict[str, Any]] = []
        for query in queries:
            payload = self._post(
                "Org",
                "search3",
                {
                    "search": query,
                    "orgtype": "school",
                    "activeonly": True,
                    "limit": 10,
                    "schooltype": None,
                },
            )
            for school in payload.get("data") or []:
                school_id = str(school.get("id"))
                if school_id not in seen_ids:
                    seen_ids.add(school_id)
                    schools.append(school)
        if not schools:
            raise TTRSError(f"No school matched: {school_name}")

        normalized_target = normalize_school_name(school_name)
        exact_match = next((s for s in schools if normalize_school_name(s.get("name", "")) == normalized_target), None)
        if exact_match:
            return exact_match

        target_tokens = set(word_tokens(normalized_target))
        return max(
            schools,
            key=lambda s: len(target_tokens.intersection(word_tokens(normalize_school_name(s.get("name", ""))))),
        )

    def login(self, username: str, password: str, org_id: str) -> LoginResult:
        # The play app now authenticates through Nest auth3, not Auth/login.
        # Obtain a fresh JWT per run; never persist or print it.
        response = self.session.post(
            f"{NEST_BASE}/auth3/un/pw/school/{org_id}",
            params={"includeSummary": "true"},
            json={"username": username, "password": password},
            headers={
                "mc_app_service": "ttrs",
                "mc_app_version": APP_VERSION,
                "mc_client_type": "web",
                "mc_client_id": "openclaw",
            },
            timeout=30,
        )
        if not response.ok:
            raise TTRSError(f"TTRS authentication failed (HTTP {response.status_code})")
        payload = response.json()
        token = payload.get("jwt")
        user = payload.get("user") or {}
        org = payload.get("org") or {}
        if not token or not user.get("id") or str(org.get("id")) != str(org_id):
            raise TTRSError("Login response missing expected pupil or organisation fields")
        user = dict(user, first_name=user.get("firstName"), last_name=user.get("lastName"))
        bands = user.get("bands") or []
        return LoginResult(
            token=token,
            user_id=str(user["id"]),
            org_id=str(org["id"]),
            band_id=str(bands[0]["id"]) if bands else None,
            user=user,
            organisation=org,
        )

    def daily_effort(self, *, token: str, user_id: str, org_id: str, band_id: str | None, day: str) -> dict[str, Any]:
        """Fetch single-day effort for a student.

        Prefer the live Nest game log because the ClassStats effort endpoint can
        lag or miss same-day Jamming plays. Fall back to ClassStats only when the
        game log has no activity for the requested local day.
        """
        game_log_effort = self.daily_game_log_effort(token=token, user_id=user_id, day=day)
        if int(game_log_effort.get("secondsPlayed") or 0) > 0 or not band_id:
            return game_log_effort
        return self.daily_class_stats_effort(token=token, user_id=user_id, band_id=band_id, day=day)

    def daily_class_stats_effort(self, *, token: str, user_id: str, band_id: str, day: str) -> dict[str, Any]:
        """Fetch single-day effort from the ClassStats endpoint.

        Uses the effortStudents (plural) endpoint with bandId and timePeriod=1.
        In practice the API treats fromDate as the *exclusive upper bound* of the
        1-day window, so to fetch stats for a displayed day D we must query with
        fromDate=D+1. Without that shift, every result is shown one day late.

        The old effortStudent (singular) endpoint now returns a static 7-day
        rollup regardless of fromDate.
        """
        api_day = (parse_iso_date(day) + timedelta(days=1)).isoformat()
        payload = self._post(
            "ClassStats",
            "effortStudents",
            {
                "bandId": str(band_id),
                "fromDate": api_day,
                "timePeriod": 1,
            },
            auth_token=token,
        )
        data = payload.get("data") or {}
        users = data.get("users") or []
        student = next((u for u in users if str(u.get("id")) == str(user_id)), None)
        if not student:
            return {}
        # Normalize field names to match the old effortStudent response shape
        def _safe_int(val: Any) -> int:
            if val is None or val == "-":
                return 0
            return int(val)
        return {
            "correctAnswers": _safe_int(student.get("correct_answers")),
            "wrongAnswers": _safe_int(student.get("wrong_answers")),
            "secondsPlayed": _safe_int(student.get("seconds_played")),
            "coinsEarned": _safe_int(student.get("coins_earned")),
            "gameLength": _safe_int(student.get("days")),  # games count
            "source": "classStats",
        }

    def _nest_post(self, path: str, body: dict[str, Any], *, auth_token: str) -> dict[str, Any]:
        response = self.session.post(
            f"{NEST_BASE}/{path.lstrip('/')}",
            json=body,
            headers={
                "Authorization": f"Bearer {auth_token}",
                "mc_app_service": "ttrs",
                "mc_app_version": APP_VERSION,
                "mc_client_type": "web",
                "mc_client_id": "openclaw",
            },
            timeout=30,
        )
        response.raise_for_status()
        return response.json()

    def daily_game_log_effort(self, *, token: str, user_id: str, day: str, timezone: str = DEFAULT_TIMEZONE) -> dict[str, Any]:
        day_date = parse_iso_date(day)
        tz = ZoneInfo(timezone)
        start_ts = int(datetime.combine(day_date, time.min, tzinfo=tz).timestamp())
        end_ts = int(datetime.combine(day_date + timedelta(days=1), time.min, tzinfo=tz).timestamp())
        page = 0
        page_size = 50
        games: list[dict[str, Any]] = []
        while True:
            payload = self._nest_post(
                "user/gameLog",
                {"userId": int(user_id), "page": page, "pageSize": page_size},
                auth_token=token,
            )
            rows = payload.get("data") or []
            if not rows:
                break
            for row in rows:
                created_at = int(row.get("createdAt") or 0)
                if start_ts <= created_at < end_ts:
                    games.append(row)
            oldest = min(int(row.get("createdAt") or 0) for row in rows)
            if oldest < start_ts or (page + 1) * page_size >= int(payload.get("total") or 0):
                break
            page += 1
        correct = sum(int(game.get("correct") or 0) for game in games)
        wrong = sum(int(game.get("incorrect") or 0) for game in games)
        seconds = sum(int(game.get("length") or 0) * 60 + int(game.get("time") or 0) for game in games)
        return {
            "correctAnswers": correct,
            "wrongAnswers": wrong,
            "secondsPlayed": seconds,
            "coinsEarned": correct * 4,
            "gameLength": len(games),
            "source": "gameLog",
            "games": games,
        }


def normalize_school_name(name: str) -> str:
    return " ".join(name.lower().replace("’", "'").split())


def word_tokens(name: str) -> list[str]:
    cleaned = name
    for char in [",", ".", "(", ")"]:
        cleaned = cleaned.replace(char, " ")
    return [token.strip("'") for token in cleaned.split() if token.strip("'")]


def school_search_queries(name: str) -> list[str]:
    queries = [name]
    prefix_before_in = name.split(" in ")[0].split(" In ")[0].strip()
    replacements = [
        name.replace(" in ", " ").replace(" In ", " "),
        name.replace(" CE ", " "),
        name.replace(" Primary School", ""),
        name.replace(" primary school", ""),
        prefix_before_in,
        prefix_before_in.replace(" Primary School", ""),
    ]
    for candidate in replacements:
        candidate = " ".join(candidate.split())
        if candidate and candidate not in queries:
            queries.append(candidate)
    return queries


def parse_iso_date(day: str) -> date:
    return datetime.strptime(day, "%Y-%m-%d").date()


def resolve_date(day: str | None, timezone: str = DEFAULT_TIMEZONE) -> str:
    if day:
        parse_iso_date(day)
        return day
    return datetime.now(ZoneInfo(timezone)).strftime("%Y-%m-%d")


def date_strings_for_period(*, preset: str | None, day: str | None, timezone: str = DEFAULT_TIMEZONE) -> list[str]:
    if day:
        return [resolve_date(day, timezone)]

    today = datetime.now(ZoneInfo(timezone)).date()
    if preset in (None, "today"):
        return [today.isoformat()]
    if preset == "yesterday":
        return [(today - timedelta(days=1)).isoformat()]
    if preset == "this-week":
        start = today - timedelta(days=today.weekday())
        return [(start + timedelta(days=offset)).isoformat() for offset in range((today - start).days + 1)]
    raise ValueError(f"Unsupported preset: {preset}")


def load_creds(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def summarize_effort(effort: dict[str, Any]) -> dict[str, Any]:
    correct = int(effort.get("correctAnswers") or 0)
    wrong = int(effort.get("wrongAnswers") or 0)
    total = correct + wrong
    seconds = int(effort.get("secondsPlayed") or 0)
    return {
        "secondsPlayed": seconds,
        "minutesPlayed": seconds // 60,
        "remainingSeconds": seconds % 60,
        "correctAnswers": correct,
        "wrongAnswers": wrong,
        "questionsAnswered": total,
        "accuracy": round((correct / total) * 100, 1) if total else 0.0,
        "games": int(effort.get("gameLength") or 0),
        "coinsEarned": int(effort.get("coinsEarned") or 0),
    }


def aggregate_days(days: list[dict[str, Any]]) -> dict[str, Any]:
    total_seconds = sum(day["summary"]["secondsPlayed"] for day in days)
    total_correct = sum(day["summary"]["correctAnswers"] for day in days)
    total_wrong = sum(day["summary"]["wrongAnswers"] for day in days)
    total_questions = total_correct + total_wrong
    return {
        "days": len(days),
        "activeDays": sum(1 for day in days if day["summary"]["secondsPlayed"] > 0),
        "secondsPlayed": total_seconds,
        "minutesPlayed": total_seconds // 60,
        "remainingSeconds": total_seconds % 60,
        "correctAnswers": total_correct,
        "wrongAnswers": total_wrong,
        "questionsAnswered": total_questions,
        "accuracy": round((total_correct / total_questions) * 100, 1) if total_questions else 0.0,
        "games": sum(day["summary"]["games"] for day in days),
        "coinsEarned": sum(day["summary"]["coinsEarned"] for day in days),
    }


def format_duration(seconds: int) -> str:
    return f"{seconds // 60}m {seconds % 60}s"


def format_single_day_summary(*, label: str, stats_day: str, login: LoginResult, summary: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"TTRS for {login.user.get('first_name', 'Student')} — {label} ({stats_day})",
            f"School: {login.organisation.get('name', '')}",
            f"Time played: {format_duration(summary['secondsPlayed'])}",
            f"Questions answered: {summary['questionsAnswered']}",
            f"Correct: {summary['correctAnswers']}",
            f"Wrong: {summary['wrongAnswers']}",
            f"Accuracy: {summary['accuracy']}%",
            f"Games: {summary['games']}",
            f"Coins earned: {summary['coinsEarned']}",
        ]
    )


def format_period_summary(*, label: str, login: LoginResult, days: list[dict[str, Any]], totals: dict[str, Any]) -> str:
    lines = [
        f"TTRS for {login.user.get('first_name', 'Student')} — {label}",
        f"School: {login.organisation.get('name', '')}",
        f"Total time: {format_duration(totals['secondsPlayed'])}",
        f"Questions answered: {totals['questionsAnswered']}",
        f"Correct: {totals['correctAnswers']}",
        f"Wrong: {totals['wrongAnswers']}",
        f"Accuracy: {totals['accuracy']}%",
        f"Games: {totals['games']}",
        f"Coins earned: {totals['coinsEarned']}",
        f"Active days: {totals['activeDays']}/{totals['days']}",
        "Daily breakdown:",
    ]
    for day in days:
        summary = day["summary"]
        lines.append(
            f"- {day['date']}: {format_duration(summary['secondsPlayed'])}, {summary['questionsAnswered']} questions, {summary['coinsEarned']} coins"
        )
    return "\n".join(lines)


def preset_label(preset: str | None, dates: list[str]) -> str:
    if len(dates) == 1:
        return preset or dates[0]
    if preset == "this-week":
        return f"this week ({dates[0]} to {dates[-1]})"
    return f"{dates[0]} to {dates[-1]}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fetch Times Tables Rock Stars stats for a pupil")
    parser.add_argument("--username", default=None, help="TTRS username")
    parser.add_argument("--password", default=None, help="TTRS password")
    parser.add_argument("--school", default=None, help="School name as shown in TTRS")
    parser.add_argument("--date", default=None, help="Single date in YYYY-MM-DD")
    parser.add_argument("--preset", choices=["today", "yesterday", "this-week"], default="today", help="Convenience period selector")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of plain text")
    parser.add_argument("--timezone", default=DEFAULT_TIMEZONE, help="Timezone for date resolution")
    parser.add_argument("--creds", default=str(DEFAULT_CREDS_PATH), help="Path to JSON credentials file")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    creds = load_creds(Path(args.creds).expanduser())
    username = args.username or creds.get("username")
    password = args.password or creds.get("password")
    school_name = args.school or creds.get("school")
    if not username or not password or not school_name:
        raise SystemExit("Missing required args: username, password, school")

    dates = date_strings_for_period(preset=args.preset, day=args.date, timezone=args.timezone)
    client = TTRSClient()
    school = client.find_school(school_name)
    login = client.login(username, password, str(school["id"]))

    login.organisation.setdefault("name", school.get("name", school_name))

    days = []
    for stats_day in dates:
        raw = client.daily_effort(token=login.token, user_id=login.user_id, org_id=login.org_id, band_id=login.band_id, day=stats_day)
        days.append({"date": stats_day, "raw": raw, "summary": summarize_effort(raw)})

    label = preset_label(args.preset if not args.date else None, dates)
    totals = aggregate_days(days)

    if args.json:
        print(
            json.dumps(
                {
                    "period": {"preset": None if args.date else args.preset, "dates": dates, "label": label},
                    "school": login.organisation.get("name"),
                    "student": {
                        "id": login.user_id,
                        "firstName": login.user.get("first_name"),
                        "lastName": login.user.get("last_name"),
                        "rockname": login.user.get("rockname"),
                    },
                    "days": days,
                    "totals": totals,
                },
                indent=2,
            )
        )
    elif len(days) == 1:
        print(format_single_day_summary(label=label, stats_day=days[0]["date"], login=login, summary=days[0]["summary"]))
    else:
        print(format_period_summary(label=label, login=login, days=days, totals=totals))
    return 0


def expected_overnight_403(exc, now=None):
    """Observed policy, not a claim about the provider's exact access boundaries."""
    now = (now or datetime.now(ZoneInfo(DEFAULT_TIMEZONE))).astimezone(ZoneInfo(DEFAULT_TIMEZONE))
    response = getattr(exc, "response", None)
    is_403 = (response is not None and response.status_code == 403) or (
        isinstance(exc, TTRSError) and "(HTTP 403)" in str(exc))
    return bool(is_403 and (now.hour < 7 or (now.hour, now.minute) >= (20, 30)))


def cli():
    try:
        return main()
    except (requests.HTTPError, TTRSError) as exc:
        if not expected_overnight_403(exc):
            raise
        now = datetime.now(ZoneInfo(DEFAULT_TIMEZONE))
        payload = {
            "status": "expected_unavailable", "verified": False,
            "reason": "overnight_http_403", "httpStatus": 403,
            "checkedAt": now.isoformat(), "retryAfter": (
                now.replace(hour=7, minute=0, second=0, microsecond=0)
                + (timedelta(days=1) if (now.hour, now.minute) >= (20, 30) else timedelta())
            ).isoformat(),
            "message": "TTRS API unavailable overnight (expected HTTP 403); activity unverified. Retry after 07:00 Europe/London; do not repair credentials or infer zero activity."
        }
        import sys
        print(json.dumps(payload) if "--json" in sys.argv else payload["message"])
        return 0


if __name__ == "__main__":
    raise SystemExit(cli())
