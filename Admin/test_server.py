import json
from pathlib import Path
import shutil
import tempfile
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from Admin.server import ROOT, create, snapshot, save
from Shared.voice import load_voice


class WorkspaceTestCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'voice'
        shutil.copytree(ROOT, self.root)


class EditorTests(WorkspaceTestCase):
    def test_owner_boundary_and_revision(self):
        data = snapshot(self.root)
        for profile in ('household', 'guest'):
            invalid = snapshot(self.root)
            invalid['policy']['profiles'][profile].append('ask_henry')
            with self.assertRaisesRegex(ValueError, 'Only Owner'):
                save(self.root, invalid)
            self.assertEqual(snapshot(self.root), data)
        data['prompts']['profiles/guest'] = 'Local test'
        data['policy']['profiles']['guest'] = []
        self.assertEqual(save(self.root, data)['prompts']['profiles/guest'], 'Local test\n')
        with self.assertRaisesRegex(ValueError, 'changed on disk'):
            save(self.root, data)

    def test_edit_existing_tools(self):
        data = snapshot(self.root)
        data['tools']['ask_henry'] = 'Use for private requests.'
        data['prompts']['tools/henry'] = 'Be concise.'
        saved = save(self.root, data)
        self.assertEqual(saved['tools'], data['tools'])
        self.assertEqual(saved['prompts']['tools/henry'], 'Be concise.\n')
        for key, value in [('ask_henry', ' '), ('new_tool', 'extra')]:
            data = snapshot(self.root)
            data['tools'][key] = value
            with self.assertRaises(ValueError):
                save(self.root, data)
            self.assertEqual(snapshot(self.root), saved)

    def test_local_credential_and_origin(self):
        with create(self.root) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            url = f'http://127.0.0.1:{server.server_port}/api/config'
            auth = {'Authorization': 'Bearer ' + server.key}
            try:
                for headers, code in [({},401), ({**auth, 'Origin':'https://example.org'},403),
                                      ({**auth, 'Host':'other.invalid'},403)]:
                    with self.assertRaises(HTTPError) as error:
                        urlopen(Request(url, headers=headers), timeout=3)
                    self.assertEqual(error.exception.code, code)
                with urlopen(Request(url, headers=auth), timeout=3) as response:
                    self.assertEqual(json.load(response), snapshot(self.root))
                draft = snapshot(self.root)
                draft['policy']['devices']['test'] = dict(name='Test', environment='live', room='Hall',
                                                            interface='echo', profile='household')
                draft['prompts']['jarvis'] = 'Draft instructions'
                payload = json.dumps({'config': draft, 'device': 'test'}).encode()
                endpoint = url.replace('config', 'preview')
                with self.assertRaises(HTTPError) as error:
                    urlopen(Request(endpoint, payload), timeout=3)
                self.assertEqual(error.exception.code, 401)
                with urlopen(Request(endpoint, payload, headers=auth), timeout=3) as response:
                    compiled = json.load(response)
                self.assertTrue(compiled['live']['instructions'].startswith('Draft instructions'))
                self.assertNotIn('ask_henry', json.dumps(compiled))
                self.assertNotIn('test', snapshot(self.root)['policy']['devices'])
                save(self.root, draft)
                self.assertEqual(compiled, load_voice('echo', self.root, profile='household', room='Hall'))
            finally:
                server.shutdown()


class NetworkTests(WorkspaceTestCase):
    def test_editor_isolation(self):
        from Admin.network import workspace
        original = snapshot(self.root)
        live = workspace(self.root, 'live', 'a')
        stage = workspace(self.root, 'staging', 'b')
        self.assertTrue(live['policy']['devices'] and stage['policy']['devices'])
        self.assertFalse(live['policy']['devices'].keys() & stage['policy']['devices'].keys())
        with self.assertRaisesRegex(ValueError, 'Wrong workspace'):
            workspace(self.root, 'live', 'a', stage)
        for key in ('new', next(iter(stage['policy']['devices']))):
            draft = workspace(self.root, 'live', 'a')
            draft['policy']['devices'][key] = dict(next(iter(stage['policy']['devices'].values())))
            with self.assertRaisesRegex(ValueError, 'another environment'):
                workspace(self.root, 'live', 'a', draft)
        self.assertEqual(original, snapshot(self.root))
        live['prompts']['jarvis'] = 'Test edit'
        saved = workspace(self.root, 'live', 'a', live)
        self.assertEqual(saved['prompts']['jarvis'], 'Test edit\n')
        self.assertEqual(original['policy'], snapshot(self.root)['policy'])
        with self.assertRaisesRegex(ValueError, 'changed on disk'):
            workspace(self.root, 'staging', 'b', stage)

    def test_proxy_and_browser_origin(self):
        from Admin.network import ProxyServer, SITES, NetworkHandler
        from http.server import ThreadingHTTPServer
        self.assertFalse(ProxyServer.verify_request(None, None, ('192.0.2.44', 1000)))
        self.assertTrue(ProxyServer.verify_request(None, None, ('192.0.2.254', 1000)))
        with ThreadingHTTPServer(('127.0.0.1', 0), NetworkHandler) as server:
            server.root, server.environment, server.commit = self.root, 'live', 'a'
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                url = f'http://127.0.0.1:{server.server_port}/api/config'
                headers = {'Host': SITES['live'][0], 'X-Jarvis-Admin': '1', 'Content-Type': 'application/json'}
                with urlopen(Request(url, headers=headers), timeout=3) as r:
                    data = json.load(r)
                data['prompts']['jarvis'] = 'Draft'
                payload = json.dumps(data).encode()
                for override in [{}, {'Origin': 'null'}, {'Origin': 'https://' + SITES['staging'][0]},
                                 {'Origin': 'https://' + headers['Host'], 'Content-Type': 'text/plain'},
                                 {'Origin': 'https://' + headers['Host'], 'Host': 'example.org'}]:
                    with self.assertRaises(HTTPError) as caught:
                        urlopen(Request(url, payload, headers={**headers, **override}), timeout=3)
                    self.assertEqual(caught.exception.code, 403)
                    caught.exception.close()
                headers['Origin'] = 'https://' + headers['Host']
                with urlopen(Request(url, payload, headers=headers), timeout=3) as r:
                    self.assertEqual(json.load(r)['prompts']['jarvis'], 'Draft\n')
            finally:
                server.shutdown()
