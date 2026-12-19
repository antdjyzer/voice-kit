"""Echo tool-choice probe uses the shared Luna prompt and routing cases."""
import json
import unittest
from unittest.mock import patch

import probe_echo_model_choice as probe
from adapter import RESPONSES_PROMPT, RESPONSES_TOOLS


class ModelChoiceTests(unittest.TestCase):
    def test_shared_cases_include_family_today_and_near_misses(self):
        cases = {case['name']: case for case in probe.load_cases()}
        self.assertEqual(cases['family_today']['expected_tool'], 'family_calendar')
        self.assertEqual(cases['calendar_tomorrow']['expected_tool'], 'family_calendar')
        self.assertEqual(cases['weather_tomorrow']['expected_tool'], 'ask_henry')
        self.assertEqual(cases['weather_today']['expected_tool'], 'ask_henry')

    def test_probe_sends_echo_prompt_and_only_reads_selected_function(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                return False
            def read(self):
                return json.dumps({'id': 'response-1', 'output': [{
                    'type': 'function_call', 'name': 'family_calendar',
                    'call_id': 'call-1', 'arguments': '{"view":"agenda","start":"today"}'}]}).encode()

        def fake_urlopen(request, timeout):
            captured['payload'] = json.loads(request.data)
            captured['url'] = request.full_url
            return Response()

        with patch.object(probe, 'urlopen', side_effect=fake_urlopen):
            selected, response_id, call_id, _, arguments = probe.choose_tool(
                "What's on my Family calendar today?", 'test-key')
        self.assertEqual(arguments["start"], "today")
        self.assertEqual((selected, response_id, call_id),
                         ('family_calendar', 'response-1', 'call-1'))
        self.assertEqual(captured['url'], 'https://api.openai.com/v1/responses')
        self.assertEqual(captured['payload']['instructions'], RESPONSES_PROMPT)
        self.assertEqual(captured['payload']['tools'], RESPONSES_TOOLS)
        self.assertFalse(captured['payload']['store'])


if __name__ == '__main__':
    unittest.main()
