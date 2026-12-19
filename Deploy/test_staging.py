"""Staging installs tested snapshots without changing production files."""
import json
from io import StringIO
from contextlib import closing
from pathlib import Path
import plistlib
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from Deploy import staging


class StagingTests(unittest.TestCase):
    def test_pairing_link_uses_staging_hostname(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(staging, 'STAGING', Path(directory)):
            current = Path(directory) / 'current.json'
            current.write_text(json.dumps({'commit': 'a' * 40}))
            link = staging.pair()
            self.assertTrue(link.startswith('https://staging.jarvisvoice.example.invalid/#pair='))
            pairing = json.loads((Path(directory) / 'releases' / ('a' * 40) /
                                  'source/Bridge/web-pairing.json').read_text())
            self.assertTrue(link.endswith(pairing['code']))

    def test_echo_health_rejects_other_service_on_staging_port(self):
        for service, expected in [('Unrelated Live Adapter', False),
                                  ('Jarvis Echo Adapter', True)]:
            response = StringIO(json.dumps({'service': service, 'ok': True}))
            response.status = 200
            with self.subTest(service=service), patch.object(staging, 'urlopen', return_value=response):
                self.assertEqual(expected, staging.healthy('http://localhost/health'))

    def test_idle_check_includes_jobs_and_relay_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / 'delegations.sqlite3'
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute('CREATE TABLE jobs(status TEXT)')
                db.execute('CREATE TABLE light_commands(status TEXT)')
                db.execute("INSERT INTO jobs VALUES ('waiting')")
            self.assertGreater(staging.voice.pending_jobs(ledger), 0)
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute("UPDATE jobs SET status='completed'")
            spool = ledger.parent / 'relay-spool'
            spool.mkdir()
            (spool / 'test.claimed.json').touch()
            self.assertGreater(staging.voice.pending_jobs(ledger), 0)
            (spool / 'test.result.json').touch()
            self.assertEqual(staging.voice.pending_jobs(ledger), 0)

    def test_unhealthy_relay_fails_the_release(self):
        with patch.object(staging, 'healthy', return_value=True), \
             patch.object(staging, 'relay_ready', return_value=False), \
             patch.object(staging.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'relay'):
                staging.check_services('localhost', 'release')

    def test_deploy_uses_immutable_artifacts_and_separate_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            production = root / 'production'
            (production / 'EchoRuntime/.venv/bin').mkdir(parents=True)
            (production / 'EchoRuntime/.venv/bin/python').write_text('python')
            (production / 'Echo').mkdir()
            (production / 'Echo/adapter.token').write_text('controller-token')
            tls = production / 'Bridge/tls'
            tls.mkdir(parents=True)
            for name in ('server.crt', 'server.key', 'ca.crt'):
                (tls / name).write_text(name)
            artifacts = {}
            orphan = root / 'staging/releases' / ('a' * 40)
            orphan.mkdir(parents=True)
            (orphan / 'failed-install').write_text('partial')
            for component in ('website', 'bridge', 'echo-adapter', 'owner-relay'):
                artifact = root / component
                (artifact / 'source').mkdir(parents=True)
                (artifact / 'manifest.json').write_text(json.dumps({
                    'source_commit': 'a' * 40, 'source_dirty': False,
                    'build_id': component + '-build'}))
                if component == 'website':
                    web = artifact / 'source/Website/public'
                    web.mkdir(parents=True)
                    (web / 'index.html').write_text('staging website')
                    (web / 'app.js').write_text('staging script')
                    (web / 'manifest.webmanifest').write_text('{}')
                    (web.parent / 'test_web_responses.js').write_text('never serve')
                    (artifact / 'output').mkdir()
                    (artifact / 'output/build.json').write_text(json.dumps({
                        'build_id': 'website-build'}))
                elif component == 'bridge':
                    bridge = artifact / 'source/Bridge'
                    bridge.mkdir()
                    (bridge / 'jarvis_voice_bridge.py').write_text('staging bridge')
                else:
                    echo = artifact / 'source/Echo'
                    echo.mkdir()
                    if component == 'owner-relay':
                        (echo / 'owner_relay.py').write_text('staging owner')
                    else:
                        (echo / 'adapter.py').write_text('staging Echo')
                artifacts[component] = artifact

            with patch.object(staging.sys, 'platform', 'darwin'), \
                 patch.object(staging, 'STAGING', root / 'staging'), \
                 patch.object(staging, 'LAUNCH', root / 'launch'), \
                 patch.object(staging, 'PRODUCTION', production), \
                 patch.object(staging.manager, 'REPO', root), \
                 patch.object(staging.manager, 'run', side_effect=['a' * 40, '']), \
                 patch.object(staging.manager, 'build', side_effect=lambda c: artifacts[c]), \
                 patch.object(staging.manager, 'test_build') as test_build, \
                 patch.object(staging, 'stop'), patch.object(staging, 'start'), \
                 patch.object(staging.voice, 'wait_for_relay') as wait_relay, \
                 patch.object(staging, 'check_services'), \
                 patch.object(staging, 'wait_for_echo_idle'):
                receipt = staging.deploy('feature/calendar', 'a' * 40, '192.0.2.80')
                self.assertEqual('feature/calendar', receipt['branch'])
                self.assertEqual('https://staging.jarvisvoice.example.invalid/', receipt['website'])
                self.assertEqual(4, test_build.call_count)
                wait_relay.assert_called_once_with(root / 'staging/Echo')
                self.assertEqual(receipt['builds']['owner-relay'], 'owner-relay-build')
                release = root / 'staging/releases' / ('a' * 40) / 'source'
                self.assertEqual('staging website', (release / 'Bridge/web/index.html').read_text())
                self.assertEqual('staging script', (release / 'Bridge/web/app.js').read_text())
                self.assertEqual({'index.html', 'app.js', 'manifest.webmanifest', 'build.json'},
                                 {p.name for p in (release / 'Bridge/web').iterdir()})
                self.assertEqual(receipt['builds']['website'],
                                 json.loads((release / 'Bridge/web/build.json').read_text())['build_id'])
                self.assertFalse((production / 'Bridge/web').exists())
                self.assertEqual('staging Echo', (release / 'Echo/adapter.py').read_text())
                self.assertFalse((orphan / 'failed-install').exists())
                self.assertEqual('controller-token', (root / 'staging/Echo/adapter.token').read_text())
                self.assertEqual('controller-token', (production / 'Echo/adapter.token').read_text())
                echo_plist = plistlib.loads((root / 'launch' / (staging.ECHO_LABEL + '.plist')).read_bytes())
                self.assertIn(str(root / 'staging/Echo'), echo_plist['ProgramArguments'])
                self.assertNotIn(str(production / 'Echo'), echo_plist['ProgramArguments'])
                args = echo_plist['ProgramArguments']
                self.assertEqual(args[args.index('--relay-state') + 1], str(root / 'staging/Echo'))
                owner = plistlib.loads((root / 'launch' / (staging.RELAY_LABEL + '.plist')).read_bytes())
                self.assertEqual(owner['ProgramArguments'][-2:], ['--environment', 'staging'])
                self.assertEqual(Path(owner['ProgramArguments'][2]), orphan / 'owner-relay/Echo/owner_relay.py')
                self.assertEqual(Path(owner['ProgramArguments'][2]).read_text(), 'staging owner')
                self.assertNotIn(str(production), str(owner))
                self.assertIn('18870', echo_plist['ProgramArguments'])


if __name__ == '__main__':
    unittest.main()
