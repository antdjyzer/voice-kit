import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch
import demo


class LocalDemo(unittest.TestCase):
    def test_local_session_only(self):
        with tempfile.TemporaryDirectory() as folder, demo.create(folder, 'fixture') as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = HTTPConnection(*server.server_address, timeout=3)
                public = Path(__file__).resolve().parents[1] / 'Website/public'
                if public.is_dir():  # Standalone Bridge builds ship without the browser client.
                    for route in ('/', '/index.html', '/app.js', '/manifest.webmanifest'):
                        client.request('GET', route)
                        response = client.getresponse()
                        self.assertEqual(response.status, 200, route)
                        self.assertEqual(response.read(), (public / (route[1:] or 'index.html')).read_bytes())
                for route in ('/live_voice_smoke.js', '/test_web_responses.js', '/web-pairing.json'):
                    client.request('GET', route)
                    response = client.getresponse()
                    response.read()
                    self.assertEqual(response.status, 404, route)

                def call(path, token=''):
                    client.request('POST', path, '{"sdp":"offer"}',
                                   {'Authorization': 'Bearer ' + token})
                    response = client.getresponse()
                    response.read()
                    return response.status
                with patch.object(demo.bridge, 'urlopen') as provider:
                    provider.return_value.__enter__.return_value.read.return_value = b'{}'
                    self.assertEqual(call('/api/session'), 401)
                    for path in ('/delegate', '/api/calendar/query', '/api/pair'):
                        self.assertEqual(call(path, server.state.token), 403)
                    provider.assert_not_called()
                    self.assertEqual(call('/api/session', server.state.token), 201)
                    request = provider.call_args.args[0]
                    self.assertNotIn('delegation', json.loads(request.data)['session'])
                    self.assertEqual(request.get_header('Authorization'), 'Bearer fixture')
            finally:
                server.shutdown()
                thread.join()
