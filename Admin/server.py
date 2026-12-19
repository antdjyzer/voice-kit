"""Local configuration editor. No deployment, shell or runtime credential endpoints."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import hmac
import json
import os
import secrets
import shutil
import tempfile
import threading
import webbrowser

from Shared.voice import ROOT, PROFILES, load_voice, read_prompts, compile_voice

STATIC = Path(__file__).parent
LOCK = threading.Lock()


CONFIG = {'policy': 'profiles.json', 'models': 'models.json', 'tools': 'tools.json'}


def snapshot(root):
    prompts = read_prompts(root)
    texts = {path: (root / path).read_text() for path in CONFIG.values()}
    texts.update({f'prompts/{name}.md': text for name, text in prompts.items()})
    revision = hashlib.sha256(json.dumps(texts, sort_keys=True).encode()).hexdigest()
    return {'revision': revision, 'prompts': prompts,
            **{key: json.loads(texts[path]) for key, path in CONFIG.items()}}


def preview(config, device):
    target = config['policy']['devices'][device]
    return compile_voice(config['models'], config['policy'], config['tools'], config['prompts'],
                         target['profile'], target['room'])


def save(root, new):
    old = snapshot(root)
    if old['revision'] != new['revision']:
        raise ValueError('Files changed on disk. Reload before saving.')
    if set(new['prompts']) != set(old['prompts']) or set(new['models']) != set(old['models']):
        raise ValueError('Unknown config keys')
    if set(new['policy']) != {'profiles','devices'}:
        raise ValueError('Invalid configuration')
    updates = {}
    for field, path in CONFIG.items():
        if new[field] != old[field]:
            updates[path] = json.dumps(new[field], indent=2, ensure_ascii=False) + '\n'
    for key, text in new['prompts'].items():
        if text != old['prompts'][key]:
            updates[f'prompts/{key}.md'] = text.rstrip() + '\n'
    with tempfile.TemporaryDirectory(dir=root.parent, prefix='.jarvis-review-') as folder:
        tmp = Path(folder)
        for path in [*CONFIG.values(), *(f'prompts/{k}.md' for k in old['prompts'])]:
            (tmp/path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root/path, tmp/path)
        for path,text in updates.items():
            (tmp/path).write_text(text)
        for surface in ('echo', 'website'):
            for profile in PROFILES:
                load_voice(surface, tmp, profile=profile)
        originals = {}
        try:
            for path in updates:
                originals[path] = (root/path).read_bytes()
                os.replace(tmp/path, root/path)
        except OSError:
            for path, data in originals.items():
                (root/path).write_bytes(data)
            raise
    return snapshot(root)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body, kind='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def valid_origin(self):
        host = f'127.0.0.1:{self.server.server_port}'
        return self.headers.get('Host') == host and self.headers.get('Origin', 'http://'+host) == 'http://'+host

    def authorized(self):
        return hmac.compare_digest(self.headers.get('Authorization','').encode(),
                                   ('Bearer '+self.server.key).encode())

    def config(self, changes=None):
        return snapshot(self.server.root) if changes is None else save(self.server.root, changes)

    def serve(self):
        if not self.valid_origin():
            return self.reply(403, {'error':'Invalid request origin'})
        if self.command == 'GET' and self.path in ('/','/app.js','/style.css'):
            path = STATIC / (self.path[1:] or 'index.html')
            return self.reply(200, path.read_bytes(), {'.js':'text/javascript','.html':'text/html','.css':'text/css'}[path.suffix])
        if self.path != '/api/config' and not (self.command == 'POST' and self.path == '/api/preview'):
            return self.reply(404,{})
        if not self.authorized():
            return self.reply(401, {'error':'Open the local Jarvis Admin launcher to sign in.'})
        with LOCK:
            try:
                if self.command == 'GET':
                    return self.reply(200, self.config())
                size = int(self.headers.get('Content-Length',0))
                if not 0 < size <= 256000:
                    raise ValueError('Invalid request size')
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError('Expected a JSON object')
                if self.path == '/api/preview':
                    return self.reply(200, preview(body['config'], body['device']))
                return self.reply(200, self.config(body))
            except (TypeError,KeyError,AttributeError,ValueError,RecursionError) as exc:
                return self.reply(400, {'error':str(exc)})
            except OSError:
                return self.reply(500, {'error':'Could not read or write the workspace.'})
    do_GET = do_POST = serve


def create(root=ROOT):
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.key = secrets.token_urlsafe(36)
    server.root = root
    return server


if __name__ == '__main__':
    with create() as server:
        webbrowser.open(f'http://127.0.0.1:{server.server_port}/#{server.key}')
        print('Jarvis Admin is open locally. Press Ctrl-C to stop.')
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
