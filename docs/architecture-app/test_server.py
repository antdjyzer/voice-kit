import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import server


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'index.html').write_text('Henry on Echo __CSRF__')
        (self.root / 'context.md').write_text('CONTEXT_MARKER: trusted private-office Henry prototype')
        self.patches = [patch.object(server, 'ROOT', self.root),
                        patch.object(server, 'HISTORY_PATH', self.root / 'history.json'),
                        patch.object(server, 'STATUS_PATH', self.root / 'status.json'),
                        patch.object(server, 'JOBS', {}),
                        patch.object(server, 'LOCK', threading.Lock())]
        for p in self.patches:
            p.start()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def request(self, method, path, data=None, auth=True, origin=None):
        c = http.client.HTTPConnection('127.0.0.1', self.http.server_port)
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['X-Explainer-Token'] = server.TOKEN
        if origin:
            headers['Origin'] = origin
        c.request(method, path, json.dumps(data) if data is not None else None, headers)
        response = c.getresponse()
        raw = response.read().decode()
        status = response.status
        c.close()
        return status, json.loads(raw) if raw.startswith('{') else raw

    def test_security_and_input_boundary(self):
        self.assertEqual(self.request('GET', '/api/history', auth=False)[0], 403)
        self.assertEqual(self.request('POST', '/api/chat', {'question': 'Hello'}, origin='https://example.invalid')[0], 403)
        self.assertEqual(self.request('POST', '/api/chat', {'question': ''})[0], 400)
        self.assertEqual(self.request('POST', '/api/chat', {'question': 'x' * 6001})[0], 400)
        code, html = self.request('GET', '/')
        self.assertEqual(code, 200)
        self.assertIn(server.TOKEN, html)
        self.assertNotIn('__CSRF__', html)

    def test_status_is_live_file_not_hardcoded(self):
        (self.root / 'status.json').write_text(json.dumps({'summary': 'Observed echo playback', 'stages': []}))
        self.assertEqual(self.request('GET', '/api/status')[1]['summary'], 'Observed echo playback')

    def test_context_serialization_dedup_and_persistence(self):
        ready = threading.Event()
        release = threading.Event()
        captured = []

        def fake_run(message, *, session_key):
            captured.append((message, session_key))
            ready.set()
            release.wait(5)
            return 'Verified fixture reply', 42

        with patch.object(server, 'run_request', fake_run):
            code, first = self.request('POST', '/api/chat', {'question': 'Explain transport', 'selected': 'adapter', 'request_id': 'one'})
            self.assertEqual(code, 202)
            self.assertTrue(ready.wait(2))
            self.assertEqual(self.request('GET', '/api/history')[1]['pending'], first['job'])
            self.assertEqual(self.request('POST', '/api/chat', {'question': 'Explain transport', 'request_id': 'one'})[1]['job'], first['job'])
            self.assertEqual(self.request('POST', '/api/chat', {'question': 'Second turn', 'request_id': 'two'})[0], 409)
            release.set()
            for _ in range(100):
                result = self.request('GET', '/api/jobs/' + first['job'])[1]
                if result['status'] == 'done':
                    break
                time.sleep(.01)
            self.assertEqual(result['reply'], 'Verified fixture reply')
            self.assertEqual(len(captured), 1)
            message, target = captured[0]
            self.assertEqual(target, server.SESSION)
            self.assertIn('CONTEXT_MARKER', message)
            self.assertIn('Selected diagram component: adapter', message)
            saved = self.request('GET', '/api/history')[1]
            self.assertEqual([m['role'] for m in saved['messages']], ['user', 'assistant'])
            self.assertIsNone(saved['pending'])
            self.assertEqual((self.root / 'history.json').stat().st_mode & 0o777, 0o600)


    def test_uncertain_relay_keeps_history_without_leaking_or_retrying(self):
        prior = [{'role': 'assistant', 'text': 'Retained explanation'}]
        (self.root / 'history.json').write_text(json.dumps(prior))
        with patch.object(server, 'run_request', side_effect=RuntimeError('private diagnostic token')) as relay:
            code, submitted = self.request('POST', '/api/chat', {'question': 'Explain transport', 'request_id': 'failed-once'})
            self.assertEqual(code, 202)
            for _ in range(100):
                result = self.request('GET', '/api/jobs/' + submitted['job'])[1]
                if result['status'] == 'error':
                    break
                time.sleep(.01)
            self.assertNotIn('private diagnostic', result['error'])
            self.assertIn('not automatically retried', result['error'])
            self.assertEqual(self.request('GET', '/api/history')[1]['messages'], prior)
            self.assertIsNone(self.request('GET', '/api/history')[1]['pending'])
            self.assertEqual(self.request('POST', '/api/chat', {'question': 'Explain transport', 'request_id': 'failed-once'})[1]['job'], submitted['job'])
            self.assertEqual(relay.call_count, 1)


if __name__ == '__main__':
    unittest.main()
