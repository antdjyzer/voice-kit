#!/usr/bin/env python3
"""Opt-in real Responses tool-choice check; never executes a selected tool."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from jarvis_voice_bridge import ALLOWED_TOOLS, OPENAI_KEY_ACCOUNT, OPENAI_KEY_SERVICE, VOICE_CONFIG
from voice import HANDLERS

CASES_PATH = Path(__file__).with_name("delegation_test_cases.json")


def load_cases(path: Path = CASES_PATH) -> list[dict[str, object]]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list) or not cases or not all(isinstance(case, dict) for case in cases):
        raise ValueError("Delegation test cases must be a non-empty list of objects")
    for case in cases:
        if (not all(isinstance(case.get(key), str) and case[key]
                    for key in ("name", "utterance", "expected_tool", "expected_route"))
                or not isinstance(case.get("voice_smoke"), bool)
                or case["expected_tool"] not in HANDLERS):
            raise ValueError("Delegation test case has an unknown tool or missing text")
    if len({case["name"] for case in cases}) != len(cases):
        raise ValueError("Delegation test cases must have unique names")
    return cases


def choose_tool(utterance: str, key: str) -> tuple[str | None, str | None, str | None, float, dict]:
    started = time.monotonic()
    payload = {**VOICE_CONFIG["responses"], "input": utterance, "store": False}
    request = Request(
        "https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
        method="POST", headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json",
            "OpenAI-Safety-Identifier": "jarvis-voice-model-choice-test",
        },
    )
    with urlopen(request, timeout=90) as response:
        result = json.load(response)
    calls = [item for item in result.get("output", []) if item.get("type") == "function_call"]
    if len(calls) != 1:
        return None, result.get("id"), None, time.monotonic() - started, {}
    call = calls[0]
    return call.get("name"), result.get("id"), call.get("call_id"), time.monotonic() - started, json.loads(call['arguments'])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=1, help="Run each fixed case this many times")
    parser.add_argument("--case", action="append", help="Run only this named case; may be repeated")
    args = parser.parse_args()
    if not 1 <= args.repeat <= 10:
        parser.error("--repeat must be between 1 and 10")
    cases = [case for case in load_cases() if case["expected_tool"] in ALLOWED_TOOLS]
    if args.case:
        unknown = set(args.case) - {case["name"] for case in cases}
        if unknown:
            parser.error("Unknown case: " + ", ".join(sorted(unknown)))
        cases = [case for case in cases if case["name"] in args.case]
    key = subprocess.check_output(
        ["/usr/bin/security", "find-generic-password", "-w", "-s", OPENAI_KEY_SERVICE,
         "-a", OPENAI_KEY_ACCOUNT], text=True, stderr=subprocess.DEVNULL, timeout=10,
    ).strip()
    failures = 0
    for _ in range(args.repeat):
        for case in cases:
            label, utterance, expected = (case[key] for key in
                                          ("name", "utterance", "expected_tool"))
            try:
                selected, response_id, call_id, seconds, arguments = choose_tool(utterance, key)
            except HTTPError as error:
                print(json.dumps({"case": label, "ok": False, "http_status": error.code}))
                failures += 1
                continue
            except (OSError, ValueError) as error:
                print(json.dumps({"case": label, "ok": False, "error_type": type(error).__name__}))
                failures += 1
                continue
            ok = selected == expected
            if 'expected_arguments' in case:
                ok = ok and {k: v for k, v in arguments.items() if v} == case['expected_arguments']
            failures += not ok
            print(json.dumps({"case": label, "expected": expected, "selected": selected,
                              "ok": ok, "response_id": response_id, "call_id": call_id,
                              "elapsed_ms": round(seconds * 1000)}))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
