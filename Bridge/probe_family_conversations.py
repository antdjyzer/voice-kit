#!/usr/bin/env python3
"""Opt-in written Luna conversations. Only the frozen, fictional Family source may run."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import tempfile
from urllib.request import Request, urlopen

from test_family_queries import NOW, CalendarSession, args, bridge, entry, fixture


CASES = {
    'A1': ['What have I got on tomorrow?'],
    'A2': ["What’s next on the Family calendar?"],
    'A3': ["What’s left on our calendar this week?"],
    'A4': ["What’s on this weekend?"],
    'A5': ['What have we got on Friday through Sunday?'],
    'A6': ['What have we got on next weekend?', 'The second one.'],
    'A7': ['Anything on the calendar after school on Friday?', 'Four.'],
    'A8': ["What’s on this week?", 'Go on.'],
    'A9': ['How busy is Saturday on our calendar?'],
    'B1': ["When’s the next dentist appointment?", 'Where?'],
    'B2': ["When’s the dentist appointment?", "Jo’s."],
    'B3': ["What’s on Saturday?", 'Where is it?', 'The party.'],
    'B4': ["Where’s dinner on Friday?"],
    'B5': ["Who’s going to the dentist next?"],
    'B6': ["When’s the next optician visit?"],
    'B7': ['Where is it?'],
    'C1': ['Has anything changed this weekend?'],
    'C2': ['Has anything changed this weekend?'],
    'C3': ['Has anything changed this weekend?'],
}


def respond(config, history, key):
    payload = {**config, 'input': history, 'store': False}
    req = Request('https://api.openai.com/v1/responses', data=json.dumps(payload).encode(),
                  headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json',
                           'OpenAI-Safety-Identifier': 'jarvis-family-written-tests'})
    with urlopen(req, timeout=45) as response:
        return json.load(response)['output']


def conversation(case, profile, key, directory):
    config = bridge.load_voice('website', profile=profile)['responses']
    config['instructions'] += NOW.strftime('\nLondon session start: %A %Y-%m-%d %H:%M %Z')
    tools = {t['name'] for t in config['tools']}
    if 'family_calendar' not in tools:
        raise ValueError('Queries disabled for profile')
    events = fixture()
    now = [NOW.timestamp()]
    session = CalendarSession(clock=lambda: now[0], cache_dir=directory, fetch=lambda *_: events)
    if case == 'A5':
        events += [entry('late', 'Late', '2027-03-14T23:30', '2027-03-15T00:30'),
                   entry('mon', 'Monday', '2027-03-15T00:00', '2027-03-15T00:30')]
    if case == 'A9':
        events[5]['start']['dateTime'] = '2027-03-13T10:30+00:00'
    if case == 'C1':
        events[5]['recurrence_id'] = '2027-03-13T09:00:00Z'
    if case == 'C2':
        events[5]['location'] = 'East Pool'
        session.query(args(start='this_weekend'), tools)
        now[0] += 301
        events[5]['location'] = 'West Pool'
    history = []
    calls, replies = [], []
    for user in CASES[case]:
        history.append({'role': 'user', 'content': user})
        output = respond(config, history, key)
        functions = [o for o in output if o['type'] == 'function_call']
        if functions:
            if len(functions) != 1:
                raise ValueError('Multiple tool calls')
            call = functions[0]
            name = call['name']
            arguments = json.loads(call['arguments'])
            calls.append([name, {k: v for k, v in arguments.items() if v and k != 'ref'}])
            if name == 'family_calendar':
                result = session.query(arguments, tools)
            else:
                raise ValueError('Unexpected tool ' + name)
            history.append({k: call[k] for k in ('type', 'call_id', 'name', 'arguments')})
            history.append({'type': 'function_call_output', 'call_id': call['call_id'],
                            'output': json.dumps(result)})
            output = respond(config, history, key)
            if any(o['type'] == 'function_call' for o in output):
                raise ValueError('Unexpected second call for one turn')
        text = ' '.join(c['text'] for o in output if o['type'] == 'message'
                        for c in o['content'] if c['type'] == 'output_text')
        if not text:
            raise ValueError('No written answer')
        history.append({'role': 'assistant', 'content': text})
        replies.append(text)
    if case != 'B7' and not calls:
        raise ValueError('No calendar check')
    return {'calls': calls, 'answers': replies}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=['owner', 'household', 'guest'], default='household')
    parser.add_argument('--case', choices=CASES, action='append')
    parser.add_argument('--repeat', type=int, choices=range(1, 4), default=1)
    opts = parser.parse_args()
    key = subprocess.check_output(['/usr/bin/security', 'find-generic-password', '-w', '-s',
                                   bridge.OPENAI_KEY_SERVICE, '-a', bridge.OPENAI_KEY_ACCOUNT],
                                  text=True, stderr=subprocess.DEVNULL, timeout=10).strip()

    def run(case):
        try:
            with tempfile.TemporaryDirectory() as folder:
                result = conversation(case, opts.profile, key, Path(folder))
        except (OSError, ValueError) as e:
            result = {'error': str(e)}
        print(json.dumps({'case': case, 'profile': opts.profile, **result}, ensure_ascii=False), flush=True)
        return 'error' not in result

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, (opts.case or list(CASES)) * opts.repeat))
    return 0 if all(results) else 1


if __name__ == '__main__':
    raise SystemExit(main())
