import unittest

from speech_gate import SpeechGate


class SpeechGateTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.gate = SpeechGate(clock=lambda: self.now)

    def audio(self, start, end, voiced=True, data=b'pcm'):
        self.gate.add_audio(data, start, end, voiced)

    def pop(self, approve=lambda text: True, quiet=True):
        return self.gate.pop_ready(self.now, quiet, approve)

    def test_primary_audio_without_timestamps_fails_closed(self):
        self.audio(None, None)
        self.assertEqual(self.pop(), (b'', '', 'missing_audio_timestamps'))
        self.assertEqual(self.gate.buffered_bytes, 0)

    def test_short_clause_waits_for_silence_and_complete_transcript(self):
        self.audio(0, 1000)
        self.gate.add_text('The result is ready.', 0, 1000)
        self.assertIsNone(self.pop())
        self.now = .61
        self.assertEqual(self.pop(), (b'pcm', 'The result is ready.', 'approved'))

    def test_partial_ill_cannot_validate_longer_audio(self):
        self.audio(0, 2000)
        self.gate.add_text("I'll", 0, 300)
        self.assertIsNone(self.pop())
        self.now = 2
        self.assertIsNone(self.pop())
        self.gate.add_text(' check that too.', 300, 2000)
        result = self.pop(approve=lambda text: 'check' not in text)
        self.assertEqual(result[0], b'')
        self.assertEqual(result[1], "I'll check that too.")
        self.assertEqual(result[2], 'unverified_backend_claim')

    def test_missing_transcript_tail_times_out_without_audio(self):
        self.audio(0, 2000)
        self.gate.add_text('Hello', 0, 500)
        self.assertIsNone(self.pop())
        self.now = 3.01
        self.assertEqual(self.pop()[2], 'missing_output_transcript')
        self.assertEqual(self.gate.buffered_bytes, 0)

    def test_unrelated_future_transcript_cannot_certify_audio(self):
        self.audio(0, 2000)
        self.gate.add_text('Verified result.', 5000, 7000)
        self.assertIsNone(self.pop())
        self.now = 3.01
        self.assertEqual(self.pop()[2], 'missing_output_transcript')

    def test_hole_inside_voiced_audio_is_not_covered_by_endpoints(self):
        self.audio(0, 2000)
        self.gate.add_text('I', 0, 400)
        self.gate.add_text('both.', 1600, 2000)
        self.assertIsNone(self.pop())
        self.now = 3.01
        self.assertEqual(self.pop()[2], 'missing_output_transcript')

    def test_cumulative_phrase_claim_spans_chunks(self):
        self.audio(0, 2000)
        self.gate.add_text('I am still ', 0, 2000)
        self.assertEqual(self.pop()[2], 'approved')
        self.audio(2000, 4000)
        self.gate.add_text('waiting on both.', 2000, 4000)
        seen = []
        def approve(text):
            seen.append(text)
            return 'waiting on both' not in text
        self.assertEqual(self.pop(approve)[2], 'unverified_backend_claim')
        self.assertEqual(seen, ['I am still waiting on both.'])

    def test_continuous_long_answer_streams_without_twenty_second_truncation(self):
        released = []
        for n in range(30):
            self.audio(n*2000, (n+1)*2000, data=bytes([n]))
            self.gate.add_text(f'word{n} ', n*2000, (n+1)*2000)
            result = self.pop()
            self.assertEqual(result[2], 'approved')
            released.append(result[0])
            self.now += .1
        self.assertEqual(b''.join(released), bytes(range(30)))
        self.assertEqual(self.gate.buffered_bytes, 0)

    def test_continuous_silent_pcm_neither_accumulates_nor_blocks_release(self):
        self.audio(0, 1000)
        self.gate.add_text('Hello.', 0, 1000)
        for start in range(1000, 100000, 200):
            self.audio(start, start+200, voiced=False)
        result = self.pop()
        self.assertEqual(result[2], 'approved')
        self.assertLessEqual(len(result[0]), 4*len(b'pcm'))
        self.assertFalse(self.gate.pending)
        self.assertEqual(self.gate.buffered_bytes, 0)

    def test_interruption_preserves_watermark_and_rejects_late_approval(self):
        self.audio(0, 2000)
        self.gate.clear(drop_before_ms=2500)
        self.gate.add_text('Old stale answer.', 0, 2000)
        self.audio(0, 2000)
        self.assertFalse(self.gate.pending)
        self.audio(3000, 5000)
        self.assertIsNone(self.pop())
        self.gate.add_text('New answer.', 3000, 5000)
        self.assertEqual(self.pop()[1], 'New answer.')

    def test_same_audio_and_transcript_replay_is_not_released_twice(self):
        self.audio(0, 2000)
        self.audio(0, 2000)
        self.gate.add_text('Hello.', 0, 2000)
        self.gate.add_text('Hello.', 0, 2000)
        self.assertEqual(self.pop(), (b'pcm', 'Hello.', 'approved'))
        self.audio(0, 2000)
        self.assertIsNone(self.pop())

    def test_user_speech_blocks_release_until_clear(self):
        self.audio(0, 2000)
        self.gate.add_text('Hello.', 0, 2000)
        self.assertIsNone(self.pop(quiet=False))
        self.gate.clear()
        self.assertIsNone(self.pop())

    def test_failed_checker_fails_closed(self):
        self.audio(0, 2000)
        self.gate.add_text('Checking.', 0, 2000)
        def fail(text):
            raise RuntimeError('ledger unavailable')
        self.assertEqual(self.pop(fail)[2], 'unverified_backend_claim')

    def test_memory_cap_discards_and_does_not_restart_midphrase(self):
        self.gate = SpeechGate(max_buffer_seconds=.001, clock=lambda: self.now)
        self.audio(0, 2000, data=b'a'*100)
        self.assertEqual(self.pop()[2], 'speech_buffer_limit')
        self.audio(2000, 4000)
        self.gate.add_text('Dangerous partial suffix.', 2000, 4000)
        self.assertIsNone(self.pop())
        self.assertEqual(self.gate.buffered_bytes, 0)

    def test_new_phrase_has_independent_claim_context(self):
        self.audio(0, 2000)
        self.gate.add_text('First answer.', 0, 2000)
        self.pop()
        self.audio(2000, 2600, voiced=False)
        self.audio(3000, 5000)
        self.gate.add_text('Second answer.', 3000, 5000)
        # The old phrase may have a silent tail, which is not new speech.
        result = self.pop()
        if result[1] == 'First answer.':
            result = self.pop()
        self.assertEqual(result[1], 'Second answer.')


if __name__ == '__main__':
    unittest.main()
