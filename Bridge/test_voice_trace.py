import unittest

from verify_voice_trace import verify


IDS = {"voice_session_id": "session-1", "delegation_id": "delegation-1",
       "response_id": "response-1", "call_id": "call-1"}


def trace(event, **extra):
    return {"route": "voice_trace", "event": event, **IDS, **extra}


class VoiceTraceTests(unittest.TestCase):
    def test_calendar_choice_reaches_one_matching_endpoint_and_continuation(self):
        rows = [trace("session_started"), trace("tool_selected", tool="family_calendar"),
                trace("tool_request", tool="family_calendar"),
                {"route": "family_calendar", "tool": "family_calendar", **IDS, "ok": True},
                trace("tool_result", tool="family_calendar", status="completed"),
                trace("tool_output_sent", tool="family_calendar"),
                trace("response_continued")]
        with self.assertRaisesRegex(ValueError, "matching bridge endpoint"):
            verify(rows + [rows[3]], "family_calendar")
        for index, fields in ((3, {"ok": False}), (4, {"status": "unavailable"}),
                              (4, {"status": "needs_clarification"})):
            failed = rows.copy()
            failed[index] = {**failed[index], **fields}
            with self.assertRaisesRegex(ValueError, "read did not complete"):
                verify(failed, "family_calendar")
        result = verify(rows, "family_calendar")
        self.assertEqual(result["call_id"], "call-1")
        self.assertEqual(result["route"], "family_calendar")
        with self.assertRaisesRegex(ValueError, "matching bridge endpoint"):
            verify([{**row, "call_id": "other-call"} if row.get("route") == "family_calendar"
                    else row for row in rows], "family_calendar")
        with self.assertRaisesRegex(ValueError, "Selected family_calendar"):
            verify(rows, "ask_henry")

    def test_henry_delivery_requires_saved_result_and_ack(self):
        rows = [trace("session_started"), trace("tool_selected", tool="ask_henry"),
                trace("tool_request", tool="ask_henry"),
                {"route": "voice_worker", "tool": "ask_henry", **IDS, "request_id": "job-1"},
                trace("tool_result", tool="ask_henry", status="pending", request_id="job-1"),
                trace("tool_output_sent", tool="ask_henry"), trace("response_continued"),
                trace("result_ready", request_id="job-1", status="completed"),
                trace("result_queued", request_id="job-1"),
                trace("narration_ack", request_id="job-1")]
        self.assertTrue(verify(rows, "ask_henry", require_delivery=True)["delivery_checked"])
        with self.assertRaisesRegex(ValueError, "Missing matching narration_ack"):
            verify(rows[:-1], "ask_henry", require_delivery=True)

    def test_recovered_result_links_back_to_original_call(self):
        rows = [trace("session_started"), trace("tool_selected", tool="ask_henry"),
                trace("tool_request", tool="ask_henry"),
                {"route": "voice_worker", **IDS, "request_id": "job-1"},
                trace("tool_result", status="pending", request_id="job-1"),
                trace("tool_output_sent"), trace("response_continued"),
                trace("result_recovered", voice_session_id="session-2", request_id="job-1"),
                trace("narration_ack", voice_session_id="session-2", request_id="job-1")]
        result = verify(rows, "ask_henry", "session-1", require_delivery=True)
        self.assertEqual(result["request_id"], "job-1")


if __name__ == "__main__":
    unittest.main()
