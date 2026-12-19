#!/usr/bin/env python3
"""Check one website tool call across provider, browser, and bridge metadata."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from jarvis_voice_bridge import DEFAULT_LOG


ROUTES = {"family_calendar": {"family_calendar"}, "ask_henry": {"voice_worker", "light", "fast_home"}}


def read_audit(path: Path) -> list[dict]:
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def verify(records: list[dict], expected_tool: str, session_id: str | None = None,
           require_delivery: bool = False) -> dict:
    if expected_tool not in ROUTES:
        raise ValueError("Unknown expected tool")
    if session_id is None:
        starts = [row["voice_session_id"] for row in records
                  if row.get("route") == "voice_trace" and row.get("event") == "session_started"
                  and row.get("voice_session_id")]
        if not starts:
            raise ValueError("No traced website session started")
        session_id = starts[-1]
    traces = [row for row in records if row.get("route") == "voice_trace"
              and row.get("voice_session_id") == session_id]
    selected = [row for row in traces if row.get("event") == "tool_selected"]
    if len(selected) != 1:
        raise ValueError(f"Expected one selected tool; found {len(selected)}")
    choice = selected[0]
    if choice.get("tool") != expected_tool:
        raise ValueError(f"Selected {choice.get('tool')}, expected {expected_tool}")
    ids = {key: choice.get(key) for key in ("delegation_id", "response_id", "call_id")}
    if not all(ids.values()):
        raise ValueError("Selected tool is missing correlation IDs")

    def matching(row: dict) -> bool:
        return all(row.get(key) == value for key, value in ids.items())

    for event in ("tool_request", "tool_result", "tool_output_sent"):
        count = sum(row.get("event") == event and matching(row) for row in traces)
        if count != 1:
            raise ValueError(f"Expected one matching {event}; found {count}")
    continued = [row for row in traces if row.get("event") == "response_continued"
                 and row.get("delegation_id") == ids["delegation_id"]
                 and row.get("response_id") == ids["response_id"]]
    if len(continued) != 1:
        raise ValueError("Responses continuation is missing or duplicated")
    endpoints = [row for row in records if row.get("route") in ROUTES[expected_tool]
                 and row.get("voice_session_id") == session_id and matching(row)]
    if len(endpoints) != 1:
        raise ValueError(f"Expected one matching bridge endpoint; found {len(endpoints)}")
    endpoint = endpoints[0]
    result = next(row for row in traces if row.get("event") == "tool_result" and matching(row))
    if expected_tool == "family_calendar" and (
            endpoint.get("ok") is not True or result.get("status") != "completed"):
        raise ValueError("Family calendar read did not complete")
    request_id = result.get("request_id") or endpoint.get("request_id")
    if require_delivery:
        if expected_tool != "ask_henry":
            raise ValueError("Separate delivery applies only to ask_henry")
        delivery = [row for row in records if row.get("route") == "voice_trace"
                    and matching(row) and row.get("request_id") == request_id]
        if not any(row.get("event") in ("result_ready", "result_recovered") for row in delivery):
            raise ValueError("Missing matching result_ready or result_recovered")
        if not any(row.get("event") in ("result_queued", "result_recovered") for row in delivery):
            raise ValueError("Missing matching result_queued or result_recovered")
        if not any(row.get("event") == "narration_ack" for row in delivery):
            raise ValueError("Missing matching narration_ack")
    return {"session_id": session_id, "tool": expected_tool, **ids,
            "route": endpoint["route"], "request_id": request_id,
            "tool_status": result.get("status"), "delivery_checked": require_delivery}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-tool", choices=sorted(ROUTES), required=True)
    parser.add_argument("--session-id", help="Defaults to the latest traced website session")
    parser.add_argument("--require-delivery", action="store_true")
    parser.add_argument("--audit", type=Path, default=DEFAULT_LOG)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(read_audit(args.audit), args.expected_tool,
                                args.session_id, args.require_delivery)))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
