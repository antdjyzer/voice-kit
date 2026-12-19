#!/usr/bin/env python3
"""Verify one Echo Responses read across selection, execution and continuation."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_AUDIT = Path.home() / 'Library/Application Support/Jarvis/Echo/events.jsonl'


def read_audit(path: Path) -> list[dict]:
    records = []
    for line in path.read_text(encoding='utf-8').splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def verify(records: list[dict], session_id: str, expected_tool: str = 'family_calendar') -> dict:
    session = [row for row in records if row.get('session') == session_id]
    selected = [row for row in session if row.get('event') == 'live_event'
                and row.get('kind') == 'response.event'
                and row.get('nested_kind') == 'response.output_item.done'
                and row.get('tool')]
    if len(selected) != 1 or selected[0].get('tool') != expected_tool:
        raise ValueError('Expected one selected ' + expected_tool + ' call')
    choice = selected[0]
    call_id = choice.get('call_id')
    delegation_id = choice.get('delegation_id')
    if not call_id or not delegation_id:
        raise ValueError('Selected call is missing correlation IDs')

    def one(label, predicate):
        matches = [row for row in session if predicate(row)]
        if len(matches) != 1:
            raise ValueError(f'Expected one {label}; found {len(matches)}')
        return matches[0]

    result = one('tool result', lambda row:
        row.get('event') == 'responses_tool_result'
        and row.get('tool') == expected_tool
        and row.get('call_id') == call_id
        and row.get('delegation_id') == delegation_id)
    if result.get('status') != 'completed' or result.get('source') != 'family':
        raise ValueError('Family calendar read did not complete')
    output = one('function output', lambda row:
        row.get('event') == 'live_control_out'
        and row.get('kind') == 'response.item.create'
        and row.get('call_id') == call_id and row.get('outcome') == 'sent')
    continued = one('Responses continuation', lambda row:
        row.get('event') == 'live_control_out'
        and row.get('kind') == 'response.create'
        and row.get('outcome') == 'sent')
    if not (choice.get('at', 0) <= result.get('at', 0)
            <= output.get('at', 0) <= continued.get('at', 0)):
        raise ValueError('Tool events are out of order')
    return {'session_id': session_id, 'tool': expected_tool, 'call_id': call_id,
            'delegation_id': delegation_id, 'source': result['source'],
            'cache_hit': result.get('cache_hit')}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--session-id', required=True)
    parser.add_argument('--expected-tool', default='family_calendar')
    parser.add_argument('--audit', type=Path, default=DEFAULT_AUDIT)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(read_audit(args.audit), args.session_id,
                                args.expected_tool)))
        return 0
    except (OSError, ValueError) as error:
        print(json.dumps({'ok': False, 'error': str(error)}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
