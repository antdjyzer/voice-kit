"""Local browser voice without tools, persistent service state or Keychain."""
import getpass
import os
from pathlib import Path
import secrets
import tempfile
import webbrowser
import jarvis_voice_bridge as bridge


class Demo(bridge.Handler):
    def do_GET(self):
        if self.path.startswith('/api/results?'):
            return self._json(200, {'results': []})
        if self.path not in ('/', '/index.html', '/app.js', '/manifest.webmanifest', '/build.json'):
            return self.send_error(404)
        super().do_GET()

    def do_POST(self):
        if self.path not in ('/api/session', '/api/trace'):
            return self.send_error(403)
        super().do_POST()


def create(folder, key):
    state = bridge.BridgeState(secrets.token_urlsafe(32), Path(folder) / 'demo.log')
    state.access.policy['profiles']['household'] = []
    server = bridge.ThreadingHTTPServer(('127.0.0.1', 0), Demo)
    server.state = state
    server.demo_key = key
    return server


if __name__ == '__main__':
    key = os.getenv('OPENAI_API_KEY') or getpass.getpass('OpenAI API key (hidden): ')
    if not key.strip():
        raise SystemExit('A provider key is required.')
    with tempfile.TemporaryDirectory() as folder, create(folder, key) as server:
        url = f'http://127.0.0.1:{server.server_port}/'
        print(url, '— paste this temporary pairing token in Settings:', server.state.token)
        webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
