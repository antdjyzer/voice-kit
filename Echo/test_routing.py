"""Read-lane classification and Responses routing boundaries."""
import unittest

from voice_jobs import is_read_only_request, local_request_kind


class RoutingClassificationTests(unittest.TestCase):
    def test_non_backend_spans_do_not_use_read_workers(self):
        cases = {
            'Stop counting. Say interruption worked': 'speech',
            'Hey Jarvis Is it, is it': 'fragment',
            'Thanks Henry': 'conversation',
            'Hey Jarvis, are you still working on those requests?': 'status',
            'Any update?': 'status',
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(local_request_kind(text), expected)
                self.assertFalse(is_read_only_request(text))

    def test_explicit_lookups_remain_reads(self):
        for text in ("How much homework did Student do today?",
                     "What's Guest's first lesson tomorrow?",
                     'Calendar today', 'Weather', 'TTRS progress'):
            with self.subTest(text=text):
                self.assertIsNone(local_request_kind(text))
                self.assertTrue(is_read_only_request(text))

    def test_mixed_requests_never_use_read_workers(self):
        for text in ('Any update? Turn on the lights',
                     "What is on my list and delete the first item?",
                     'Student homework status and send it to Example Contact',
                     'Stop counting and turn off the lights'):
            with self.subTest(text=text):
                self.assertIsNone(local_request_kind(text))
                self.assertFalse(is_read_only_request(text))


if __name__ == '__main__':
    unittest.main()
