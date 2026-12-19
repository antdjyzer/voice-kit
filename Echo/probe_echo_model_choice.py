#!/usr/bin/env python3
"""Opt-in Echo Responses tool-choice probe; no selected tool is executed."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from adapter import ALLOWED_TOOLS, VOICE, RESPONSES_PROMPT, RESPONSES_TOOLS, read_api_key
from voice import HANDLERS

CASES_PATH = Path(__file__).resolve().parents[1] / 'Bridge/delegation_test_cases.json'


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    cases = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(cases, list) or not cases:
        raise ValueError('Missing tool-choice cases')
    for case in cases:
        if (not isinstance(case, dict)
                or not all(isinstance(case.get(key), str) and case[key]
                           for key in ('name', 'utterance', 'expected_tool'))
                or case['expected_tool'] not in HANDLERS):
            raise ValueError('Unsupported tool-choice case')
    if len({case['name'] for case in cases}) != len(cases):
        raise ValueError('Duplicate tool-choice case')
    return cases


def choose_tool(utterance: str, key: str, model: str = VOICE['responses']['model']) -> tuple[str | None, str | None, str | None, float, dict]:
    started = time.monotonic()
    payload = {'model': model, 'instructions': RESPONSES_PROMPT,
               'tools': RESPONSES_TOOLS, 'tool_choice': 'auto',
               'parallel_tool_calls': False, 'input': utterance, 'store': False}
    request = Request('https://api.openai.com/v1/responses',
        data=json.dumps(payload).encode(), method='POST',
        headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json',
                 'OpenAI-Safety-Identifier': 'jarvis-echo-model-choice-test'})
    with urlopen(request, timeout=90) as response:
        result = json.load(response)
    calls = [item for item in result.get('output', []) if item.get('type') == 'function_call']
    if len(calls) != 1:
        return None, result.get('id'), None, time.monotonic() - started, {}
    call = calls[0]
    return call.get('name'), result.get('id'), call.get('call_id'), time.monotonic() - started, json.loads(call['arguments'])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', help='Named case; default is all shared cases')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--model', default=VOICE['responses']['model'])
    args = parser.parse_args()
    if not 1 <= args.repeat <= 10:
        parser.error('--repeat must be between 1 and 10')
    cases = [case for case in load_cases() if case["expected_tool"] in ALLOWED_TOOLS]
    if args.case:
        unknown = set(args.case) - {case['name'] for case in cases}
        if unknown:
            parser.error('Unknown case: ' + ', '.join(sorted(unknown)))
        cases = [case for case in cases if case['name'] in args.case]
    key = read_api_key()
    failures = 0
    for _ in range(args.repeat):
        for case in cases:
            try:
                selected, response_id, call_id, elapsed, arguments = choose_tool(
                    case['utterance'], key, args.model)
            except HTTPError as error:
                print(json.dumps({'case': case['name'], 'ok': False, 'http_status': error.code}))
                failures += 1
                continue
            except (OSError, ValueError) as error:
                print(json.dumps({'case': case['name'], 'ok': False,
                                  'error_type': type(error).__name__}))
                failures += 1
                continue
            ok = selected == case['expected_tool']
            if 'expected_arguments' in case:
                ok = ok and {k: v for k, v in arguments.items() if v} == case['expected_arguments']
            failures += not ok
            print(json.dumps({'case': case['name'], 'expected': case['expected_tool'],
                              'selected': selected, 'ok': ok, 'response_id': response_id,
                              'call_id': call_id, 'elapsed_ms': round(elapsed * 1000)}))
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
