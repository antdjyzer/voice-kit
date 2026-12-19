"""Echo Family read needs one matching result, output and continuation."""
import unittest

from verify_echo_voice_trace import verify

SESSION = 'session-1'
CALL = 'call-1'
DELEGATION = 'delegation-1'


def row(event, at, **extra):
    return {'event': event, 'at': at, 'session': SESSION, **extra}


class VoiceTraceTests(unittest.TestCase):
    def test_family_read_is_correlated_and_completed_once(self):
        rows = [
            row('live_event', 1, kind='response.event', nested_kind='response.output_item.done',
                tool='family_calendar', delegation_id=DELEGATION, call_id=CALL),
            row('responses_tool_result', 2, tool='family_calendar', delegation_id=DELEGATION,
                call_id=CALL, status='completed', source='family', cache_hit=True),
            row('live_control_out', 3, kind='response.item.create', call_id=CALL,
                outcome='sent'),
            row('live_control_out', 4, kind='response.create', outcome='sent'),
        ]
        self.assertEqual(verify(rows, SESSION)['call_id'], CALL)
        with self.assertRaisesRegex(ValueError, 'function output'):
            verify([{**item, 'call_id': 'other'} if item.get('kind') == 'response.item.create'
                    else item for item in rows], SESSION)
        with self.assertRaisesRegex(ValueError, 'Responses continuation'):
            verify(rows + [rows[-1]], SESSION)
        with self.assertRaisesRegex(ValueError, 'out of order'):
            verify([{**item, 'at': 0} if item.get('kind') == 'response.create'
                    else item for item in rows], SESSION)
        with self.assertRaisesRegex(ValueError, 'did not complete'):
            verify([{**item, 'status': 'unavailable'} if item['event'] == 'responses_tool_result'
                    else item for item in rows], SESSION)


if __name__ == '__main__':
    unittest.main()
