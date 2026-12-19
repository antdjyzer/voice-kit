"""The local browser preview must not admit OpenClaw actions or live results."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import jarvis_voice_bridge as bridge


class PreviewModeTests(unittest.TestCase):
    def test_action_and_result_routes_are_isolated(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'JARVIS_TEST_MODE': '1'}):
            server = bridge.ThreadingHTTPServer(('127.0.0.1', 0), bridge.Handler)
            server.state = bridge.BridgeState('test-token', Path(directory) / 'audit.jsonl')
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            base = f'http://127.0.0.1:{server.server_port}'
            request = Request(base + '/delegate', data=b'{}',
                              headers={'Content-Type': 'application/json'}, method='POST')
            with self.assertRaises(HTTPError) as failed:
                urlopen(request)
            self.assertEqual(503, failed.exception.code)
            with urlopen(base + '/api/results?client_id=test') as response:
                self.assertEqual({'results': []}, json.load(response))


if __name__ == '__main__':
    unittest.main()
