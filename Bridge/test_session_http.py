"""Authenticated website-to-GPT Live session creation without an external call."""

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


class SessionHttpTests(unittest.TestCase):
    def test_auth_origin_and_responses_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
            server.state = bridge.BridgeState("test-token", Path(directory) / "audit.jsonl")
            server.state.access.policy["profiles"]["household"] = ["family_calendar"]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            captured = []

            class ProviderResponse:
                def __enter__(self):
                    return self

                def __exit__(self, *_args):
                    return False

                def read(self):
                    return b'{"transport":{"sdp":"answer"}}'

            def fake_provider(request, timeout):
                captured.append((request.full_url, json.loads(request.data), timeout))
                return ProviderResponse()

            def request(token=None, origin=None):
                headers = {"Content-Type": "application/json"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                if origin:
                    headers["Origin"] = origin
                return Request(f"http://127.0.0.1:{server.server_port}/api/session",
                               data=json.dumps({"sdp": "v=0\r\na=group:BUNDLE 0\r\n"}).encode(),
                               headers=headers)

            try:
                with patch.object(bridge, "keychain_password", return_value="test-key"), \
                     patch.object(bridge, "urlopen", side_effect=fake_provider):
                    with self.assertRaises(HTTPError) as unauthenticated:
                        urlopen(request(), timeout=5)
                    self.assertEqual(unauthenticated.exception.code, 401)
                    with self.assertRaises(HTTPError) as wrong_origin:
                        urlopen(request("test-token", "https://wrong.example"), timeout=5)
                    self.assertEqual(wrong_origin.exception.code, 403)
                    result = urlopen(request("test-token"), timeout=5)
                    self.assertEqual(result.status, 201)
                    self.assertEqual(json.load(result)["transport"]["sdp"], "answer")
                self.assertEqual(len(captured), 1)
                self.assertEqual(captured[0][0], "https://api.openai.com/v1/live/sessions")
                session = captured[0][1]["session"]
                self.assertEqual(session["delegation"]["type"], "responses")
                self.assertEqual([t["name"] for t in session["delegation"]["responses"]["tools"]],
                                 ["family_calendar"])
                self.assertEqual(captured[0][1]["transport"]["sdp"],
                                 "v=0\r\na=group:BUNDLE 0\r\n")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
