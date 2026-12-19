"""The authenticated bridge-to-cache seam with a synthetic Family source."""

import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import jarvis_voice_bridge as bridge
from test_family_queries import CalendarSession, NOW, TOOLS, args, fixture


class CalendarHttpTests(unittest.TestCase):
    def test_family_query_permission_session_and_audit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
            server.state = bridge.BridgeState("test-token", root / "audit.jsonl")
            server.ca_path = None
            policy = server.state.access.policy["profiles"]
            policy["household"] = list(TOOLS)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def query(data, sid="test-session", token="test-token"):
                request = Request(f"http://127.0.0.1:{server.server_port}/api/calendar/query",
                                  data=json.dumps(data).encode(), headers={
                                      "Content-Type": "application/json",
                                      "X-Voice-Session-Id": sid, "X-Voice-Call-Id": "call-query",
                                      "Authorization": "Bearer " + token})
                return json.load(urlopen(request, timeout=5))["result"]

            def create():
                return CalendarSession(cache_dir=root / "calendar", clock=NOW.timestamp,
                                       fetch=lambda *_: fixture())
            try:
                with patch.object(bridge, "CalendarSession", side_effect=create):
                    data = args("next", title="dentist")
                    r = query(data)
                    self.assertEqual(r["total"], 1)
                    follow = args("detail", ref=r["events"][0]["ref"])
                    self.assertEqual(query(follow)["events"][0]["location"], "High Street Clinic")
                    self.assertEqual(query(follow, "other")["status"], "needs_clarification")
                    self.assertEqual(query({**data, "source": "invalid"})["status"], "needs_clarification")
                    with self.assertRaises(HTTPError) as missing:
                        query(data, "")
                    self.assertEqual(missing.exception.code, 400)
                    missing.exception.close()
                    with self.assertRaises(HTTPError) as invalid:
                        query(data, token="invalid")
                    self.assertEqual(invalid.exception.code, 401)
                    invalid.exception.close()
                    policy["household"] = []
                    with self.assertRaises(HTTPError) as disabled:
                        query(follow)
                    self.assertEqual(disabled.exception.code, 403)
                    disabled.exception.close()
                audit = server.state.audit.path.read_text()
                self.assertIn("family_calendar", audit)
                self.assertIn("call-query", audit)
                for text in ("dentist", "High Street", follow["ref"]):
                    self.assertNotIn(text, audit)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_daily_agendas_share_one_authenticated_route(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
            server.state = bridge.BridgeState("test-token", root / "audit.jsonl")
            server.ca_path = None
            profiles = server.state.access.policy["profiles"]
            profiles["household"] = list(TOOLS)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            clock = [NOW.timestamp()]
            fetches = []
            session = CalendarSession(cache_dir=root / "calendar", clock=lambda: clock[0],
                                      fetch=lambda d, n: fetches.append((str(d), n)) or [])

            def read(day, route="query"):
                request = Request(f"http://127.0.0.1:{server.server_port}/api/calendar/{route}",
                                  data=json.dumps(args(start=day)).encode(), headers={
                                      "Content-Type": "application/json", "Authorization": "Bearer test-token",
                                      "X-Voice-Session-Id": "session-1", "X-Voice-Call-Id": "call-1"})
                with urlopen(request, timeout=5) as response:
                    return json.load(response)["result"]

            try:
                with patch.object(bridge, "CalendarSession", return_value=session):
                    for day, date in [("today", "2027-03-10"), ("tomorrow", "2027-03-11")]:
                        with self.assertRaises(HTTPError) as removed:
                            read(day, day)
                        self.assertEqual(removed.exception.code, 404)
                        removed.exception.close()
                        first, second = read(day), read(day)
                        clock[0] += 301
                        expired = read(day)
                        self.assertEqual([r["cache_hit"] for r in (first, second, expired)], [False, True, False])
                        self.assertEqual(first["from"], date)
                        self.assertEqual(fetches[-2:], [(date, 1)] * 2)
                    self.assertEqual(len(fetches), 4)
                    profiles["household"] = []
                    with self.assertRaises(HTTPError) as denied:
                        read("tomorrow")
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                rows = [json.loads(line) for line in server.state.audit.path.read_text().splitlines()]
                self.assertEqual(sum(r.get("tool") == "family_calendar" and
                                     r.get("call_id") == "call-1" for r in rows), 6)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
