import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import probe_model_choice


class ModelChoiceProbeTests(unittest.TestCase):
    def test_shared_cases_are_valid_and_cover_all_tools(self):
        cases = probe_model_choice.load_cases()
        self.assertEqual(len({item["name"] for item in cases}), len(cases))
        self.assertEqual({item["expected_tool"] for item in cases},
                         {"family_calendar", "ask_henry"})
        exact = next(case for case in cases if case["utterance"] == "What have I got on tomorrow?")
        self.assertEqual(exact["expected_tool"], "family_calendar")
        self.assertTrue(all(item["expected_route"] and
                            isinstance(item["voice_smoke"], bool) for item in cases))

    def test_shared_cases_reject_unknown_tools_and_duplicate_names(self):
        cases = probe_model_choice.load_cases()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps([{**cases[0], "expected_tool": "unknown"}]))
            with self.assertRaises(ValueError):
                probe_model_choice.load_cases(path)
            path.write_text(json.dumps([cases[0], cases[0]]))
            with self.assertRaises(ValueError):
                probe_model_choice.load_cases(path)

    def test_probe_uses_live_backend_config_and_only_reads_function_call(self):
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                return json.dumps({"id": "response-1", "output": [{
                    "type": "function_call", "name": "family_calendar", "call_id": "call-1",
                    "arguments": '{"view":"agenda","start":"today"}',
                }]}).encode()

        def fake_urlopen(request, timeout):
            captured["url"] = request.full_url
            captured["payload"] = json.loads(request.data)
            return Response()

        with patch.object(probe_model_choice, "urlopen", side_effect=fake_urlopen):
            selected, response_id, call_id, _duration, arguments = probe_model_choice.choose_tool(
                "What's on my Family calendar today?", "test-key")
        self.assertEqual(arguments["start"], "today")
        self.assertEqual((selected, response_id, call_id),
                         ("family_calendar", "response-1", "call-1"))
        self.assertEqual(captured["url"], "https://api.openai.com/v1/responses")
        self.assertFalse(captured["payload"]["store"])
        self.assertEqual(captured["payload"]["model"],
                         probe_model_choice.VOICE_CONFIG["responses"]["model"])
        self.assertEqual({tool["name"] for tool in captured["payload"]["tools"]},
                         probe_model_choice.ALLOWED_TOOLS)


if __name__ == "__main__":
    unittest.main()
