"""Refresh-only projections of Guest's EduLink timetable and Sparx Maths evidence."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .core import LONDON


MAX_BYTES = 2_000_000
MATHS_URL = "https://maths.sparx-learning.com/student"
TIMETABLE_HOST = "www12.edulinkone.com"


class SourceError(ValueError):
    """A safe diagnostic that contains no original source data."""


def bounded_text(stream, limit=MAX_BYTES):
    content = stream.read(limit + 1)
    if len(content) > limit:
        raise SourceError("source_too_large")
    return content.decode("utf-8-sig")


def read_input(path):
    if path == "-":
        return bounded_text(sys.stdin.buffer)
    with Path(path).open("rb") as stream:
        return bounded_text(stream)


def observation(value):
    if not isinstance(value, str):
        raise SourceError("source_observation_missing")
    observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise SourceError("source_observation_requires_timezone")
    return observed


def envelope(source, observed, days):
    return {
        "observed_at": observed.timestamp(),
        "source": source,
        "data": {"children": {"guest": days}},
    }


def calendar_events(content):
    """Read single, explicitly dated VEVENTs; never extrapolate a week cycle."""
    lines = re.sub(r"\r?\n[ \t]", "", content).strip().splitlines()
    if not lines or lines[0] != "BEGIN:VCALENDAR" or lines[-1] != "END:VCALENDAR":
        raise SourceError("edulink_invalid_calendar")
    stack = []
    fields = {}
    for line in lines[1:-1]:
        name, _, value = line.partition(":")
        if name == "BEGIN":
            stack.append(value)
        elif name == "END":
            if not stack or stack.pop() != value:
                raise SourceError("edulink_invalid_component")
            if not stack and value == "VEVENT":
                yield fields
                fields = {}
        elif stack == ["VEVENT"]:
            key, _, params = name.partition(";")
            if key in {"RRULE", "RDATE", "EXDATE", "RECURRENCE-ID", "EXRULE"}:
                raise SourceError("edulink_recurrence_not_supported")
            if key in {"DTSTART", "DTEND", "SUMMARY", "LOCATION", "STATUS"}:
                if key in fields:
                    raise SourceError("edulink_duplicate_property")
                fields[key] = (params, value)
    if stack:
        raise SourceError("edulink_invalid_component")


def lesson_time(field):
    params, value = field
    if value.endswith("Z") and not params:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    if params == "TZID=Europe/London" and not value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%S").replace(tzinfo=LONDON)
    raise SourceError("edulink_unsupported_lesson_time")


def calendar_text(field):
    return re.sub(r"\\([nN;,\\])", lambda match: " " if match[1].lower() == "n" else match[1], field[1]).strip()


def school_projection(content, observed):
    days = defaultdict(list)
    for fields in calendar_events(content):
        if fields.get("STATUS", ("", ""))[1] == "CANCELLED":
            continue
        if fields.get("DTSTART", ("", ""))[1].isdigit():
            continue  # All-day notices aren't lessons.
        start = lesson_time(fields["DTSTART"]).astimezone(LONDON)
        end = lesson_time(fields["DTEND"]).astimezone(LONDON)
        title = calendar_text(fields["SUMMARY"])
        if not title or end.timestamp() <= start.timestamp():
            raise SourceError("edulink_invalid_lesson")
        lesson = {"title": title, "start": start.isoformat(), "end": end.isoformat()}
        if "LOCATION" in fields:
            lesson["room"] = calendar_text(fields["LOCATION"])
        days[start.date().isoformat()].append(lesson)
    if not days:
        raise SourceError("edulink_no_dated_lessons")
    records = {}
    for day, lessons in sorted(days.items()):
        ordered = sorted(lessons, key=lambda lesson: observation(lesson["start"]).timestamp())
        first = ordered[0]
        records[day] = {"lessons": ordered, "first_lesson": first["title"],
                        "first_lesson_start": first["start"]}
        if first.get("room"):
            records[day]["first_lesson_room"] = first["room"]
    return envelope("EduLink timetable", observed, records)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_calendar(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != TIMETABLE_HOST or parts.fragment:
        raise SourceError("edulink_invalid_private_feed_url")
    request = Request(url, headers={"Accept": "text/calendar", "Cache-Control": "no-cache"})
    started = datetime.now(timezone.utc).timestamp()
    with build_opener(NoRedirects()).open(request, timeout=8) as response:
        if response.headers.get_content_type() != "text/calendar":
            raise SourceError("edulink_invalid_content_type")
        age = int(response.headers.get("Age", "0"))
        if age < 0:
            raise SourceError("edulink_invalid_age")
        content = bounded_text(response)
    return content, datetime.fromtimestamp(started - age, timezone.utc)


def maths_projection(raw, expected_student):
    if raw.get("source") != "sparx_maths":
        raise SourceError("sparx_wrong_source")
    if raw.get("verified") is not True:
        raise SourceError("sparx_collection_failed")
    if type(raw.get("schema_version")) is not int or raw["schema_version"] != 1:
        raise SourceError("sparx_unsupported_schema")
    if (" ".join(raw["student"].split()).casefold() != " ".join(expected_student.split()).casefold()
            or " ".join(raw["school"].split()).casefold() != "example school"):
        raise SourceError("sparx_wrong_identity_or_school")
    observed = observation(raw.get("checked_at"))
    rows = raw["homework"]
    if not isinstance(rows, list):
        raise SourceError("sparx_invalid_homework")

    assignments = []
    for row in rows:
        title, due_label = row["title"], row.get("due_label")
        if not isinstance(title, str) or not title.strip():
            raise SourceError("sparx_invalid_title")
        if due_label is not None and not isinstance(due_label, str):
            raise SourceError("sparx_invalid_due_label")
        status = row.get("status")
        explicit = row.get("completed")
        completion = "unknown"
        if status == "completed" and explicit is True:
            completion = "completed"
        elif status in ("not_started", "in_progress") and explicit is False:
            completion = "incomplete"
        assignments.append({
            "title": title, "subject": "Maths", "completion": completion,
            "status": status if completion != "unknown" else "unknown",
            "due_label": due_label, "url": MATHS_URL,
        })

    # Sparx's visible labels don't necessarily include a year. This is
    # homework status as observed on a day, not a claim about due dates.
    day = observed.astimezone(LONDON).date().isoformat()
    return envelope("Sparx Maths", observed, {
        day: {"assignments": assignments, "coverage": "Sparx Maths only",
              "basis": "visible homework list on observation day; due labels unmodified"},
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="domain", required=True)
    school = commands.add_parser("school")
    inputs = school.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--ics", help="Private EduLink capture path or - for stdin")
    inputs.add_argument("--feed-url-file", type=Path, help="Private file containing only the EduLink URL")
    school.add_argument("--observed-at", help="Original timezone-aware ISO capture time for --ics")
    homework = commands.add_parser("homework")
    homework.add_argument("--sparx", default="-", help="Private Sparx checker JSON path or - for stdin")
    homework.add_argument("--expected-student-file", required=True, type=Path,
                          help="Private JSON with expected_name, such as the existing Sparx config")
    args = parser.parse_args(argv)
    if args.domain == "school" and (args.ics is not None) != (args.observed_at is not None):
        parser.error("--observed-at is required for --ics and not allowed with --feed-url-file")
    try:
        if args.domain == "school":
            if args.ics is not None:
                content, observed = read_input(args.ics), observation(args.observed_at)
            else:
                with args.feed_url_file.open("rb") as stream:
                    url = bounded_text(stream, 4096).strip()
                content, observed = fetch_calendar(url)
            result = school_projection(content, observed)
        else:
            config = json.loads(read_input(args.expected_student_file))
            student = config["expected_name"]
            if not isinstance(student, str) or not student.strip():
                raise SourceError("sparx_expected_student_required")
            result = maths_projection(json.loads(read_input(args.sparx)), student)
        print(json.dumps(result, allow_nan=False))
        return 0
    except SourceError as error:
        print(str(error), file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        # Raw parse/HTTP errors can contain the private feed URL or source rows.
        print(f"guest_{args.domain}_source_unavailable", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
