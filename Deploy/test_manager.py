"""Checks for dirty-source capture, immutable staging and live gates."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from Deploy import manager


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        (self.repo / 'web').mkdir()
        (self.repo / 'web/index.html').write_text('first')
        (self.repo / 'web/secret.txt').write_text('never package')
        for args in (('init', '-q'), ('config', 'user.name', 'Test'),
                     ('config', 'user.email', 'test@example.invalid'),
                     ('add', 'web/index.html'), ('commit', '-qm', 'initial')):
            subprocess.run(['git', *args], cwd=self.repo, check=True)
        self.store = self.root / 'deployments'
        self.spec = {'sample': {'repo': self.repo, 'inputs': [('web', {'.html', '.js'})]}}
        self.store_patch = patch.object(manager, 'STORE', self.store)
        self.components_patch = patch.object(manager, 'COMPONENTS', self.spec)
        self.store_patch.start()
        self.components_patch.start()
        self.addCleanup(self.store_patch.stop)
        self.addCleanup(self.components_patch.stop)

    def test_dirty_and_untracked_files_are_in_exact_build(self):
        (self.repo / 'web/index.html').write_text('edited locally')
        (self.repo / 'web/new.js').write_text('console.log(1)')
        artifact = manager.build('sample')
        manifest = json.loads((artifact / 'manifest.json').read_text())
        self.assertTrue(manifest['source_dirty'])
        self.assertEqual({'web/index.html', 'web/new.js'}, set(manifest['source_files']))
        self.assertNotIn('never package', (artifact / 'source/web/index.html').read_text())
        self.assertEqual('edited locally', (artifact / 'source/web/index.html').read_text())
        staged = manager.stage('sample', manifest['build_id'])
        self.assertEqual('edited locally', (staged / 'source/web/index.html').read_text())
        (self.repo / 'web/index.html').write_text('changed after build')
        self.assertEqual('edited locally', (staged / 'source/web/index.html').read_text())

    def test_tampered_build_and_stage_are_rejected(self):
        artifact = manager.build('sample')
        build_id = json.loads((artifact / 'manifest.json').read_text())['build_id']
        staged = manager.stage('sample', build_id)
        (staged / 'source/web/index.html').write_text('tampered stage')
        with self.assertRaisesRegex(ValueError, 'Staged files differ'):
            manager.stage('sample', build_id)
        (artifact / 'source/web/index.html').write_text('tampered build')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            manager.load_build('sample', build_id)

    def test_live_requires_exact_test_result(self):
        artifact = manager.build('sample')
        build_id = json.loads((artifact / 'manifest.json').read_text())['build_id']
        with self.assertRaisesRegex(ValueError, 'Run `test`'):
            manager.deploy_live('sample', build_id)

    def test_website_installs_captured_files_and_reports_drift(self):
        web = self.repo / 'Website/public'
        web.mkdir(parents=True)
        (web / 'index.html').write_text('new page')
        for name in ('public/app.js', 'public/manifest.webmanifest', 'test_web_responses.js'):
            shutil.copyfile(manager.REPO / 'Website' / name, self.repo / 'Website' / name)
        (web / 'unrelated.js').write_text('never package')
        (self.repo / 'Website/live_voice_smoke.js').write_text('never package')
        self.spec['website'] = manager.component_specs(self.repo, None)['website']
        runtime = self.root / 'runtime'
        installed = runtime / 'Bridge/web'
        installed.mkdir(parents=True)
        (installed / 'index.html').write_text('old page')
        (installed / 'obsolete.js').write_text('old script')
        pairing = runtime / 'Bridge/web-pairing.json'
        pairing.write_text('private pairing stays here')
        with patch.object(manager, 'RUNTIME', runtime):
            artifact = manager.build('website')
            manifest = json.loads((artifact / 'manifest.json').read_text())
            self.assertEqual({'Website/public/index.html', 'Website/public/app.js',
                              'Website/public/manifest.webmanifest', 'Website/test_web_responses.js'},
                             set(manifest['source_files']))
            build_id = manifest['build_id']
            build_info = json.loads((artifact / 'output/build.json').read_text())
            self.assertEqual(build_id, build_info['build_id'])
            (web / 'app.js').write_text('edited after capture')
            manager.test_build('website', build_id)
            receipt = manager.deploy_live('website', build_id)
            self.assertEqual({'index.html', 'app.js', 'manifest.webmanifest', 'build.json'},
                             {p.name for p in installed.iterdir()})
            self.assertEqual((artifact / 'source/Website/public/app.js').read_bytes(),
                             (installed / 'app.js').read_bytes())
            self.assertEqual('new page', (installed / 'index.html').read_text())
            self.assertEqual(build_id, json.loads((installed / 'build.json').read_text())['build_id'])
            self.assertEqual('private pairing stays here', pairing.read_text())
            self.assertTrue(Path(receipt['backup']).exists())
            self.assertEqual([], manager.status()[-1]['live']['drifted_files'])
            self.assertTrue(manager.status()[-1]['live']['marker_matches'])
            (installed / 'index.html').write_text('manual change')
            self.assertEqual([str(installed / 'index.html')],
                             manager.status()[-1]['live']['drifted_files'])
            rolled_back = manager.rollback('website')
            self.assertEqual('old page', (installed / 'index.html').read_text())
            self.assertEqual('old script', (installed / 'obsolete.js').read_text())
            self.assertEqual('rolled-back-untracked', rolled_back['state'])
            manager.deploy_live('website', build_id)
            self.assertEqual('new page', (installed / 'index.html').read_text())
            self.assertEqual('private pairing stays here', pairing.read_text())

    def test_older_website_builds_can_still_be_tested_and_installed(self):
        web = self.repo / 'Bridge/web'
        web.mkdir(parents=True)
        for name in ('index.html', 'app.js', 'manifest.webmanifest'):
            (web / name).write_text('// previous website')
        (self.repo / 'Bridge/test_web_responses.js').write_text('require("./web/app.js")')
        self.spec['website'] = {'repo': self.repo, 'inputs': [('Bridge', {'.js', '.html', '.webmanifest'})]}
        artifact = manager.build('website')
        manager.test_build('website', artifact.name)
        destination = self.root / 'preview/Bridge/web'
        manager.install_website(artifact, destination)
        self.assertEqual('// previous website', (destination / 'app.js').read_text())
        self.assertEqual(artifact.name, json.loads((destination / 'build.json').read_text())['build_id'])

    def test_website_inputs_are_separate_from_server_builds(self):
        specs = manager.component_specs(manager.REPO, None)
        with patch.object(manager, 'COMPONENTS', specs):
            for component in ('bridge', 'echo-adapter'):
                self.assertFalse(any(manager.REPO / 'Website' in path.parents
                                     for path in manager.source_files(component)))

    def test_incomplete_website_cannot_be_built(self):
        web = self.repo / 'Website/public'
        web.mkdir(parents=True)
        (web / 'index.html').touch()
        (web / 'app.js').touch()
        (web.parent / 'test_web_responses.js').touch()
        self.spec['website'] = manager.component_specs(self.repo, None)['website']
        with self.assertRaisesRegex(ValueError, 'manifest.webmanifest'):
            manager.build('website')
        (web / 'manifest.webmanifest').symlink_to(self.repo / 'web/secret.txt')
        with self.assertRaisesRegex(ValueError, 'regular source file'):
            manager.build('website')
        (web / 'manifest.webmanifest').unlink()
        (web / 'manifest.webmanifest').touch()
        web.rename(self.root / 'external')
        web.symlink_to(self.root / 'external', target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'regular source file'):
            manager.build('website')

    def test_bridge_and_echo_exclude_local_pairing_and_build_metadata(self):
        bridge = self.repo / 'Bridge'
        (bridge / 'web').mkdir(parents=True)
        for name in ('web-pairing.json', 'web/build.json', 'delegation_test_cases.json'):
            (bridge / name).write_text('{}')
        specs = manager.component_specs(self.repo, None)
        for component in ('bridge', 'echo-adapter'):
            inputs = [entry for entry in specs[component]['inputs'] if entry[0].startswith('Bridge')]
            self.spec[component] = {'repo': self.repo, 'inputs': inputs}
            self.assertEqual([bridge / 'delegation_test_cases.json'], manager.source_files(component))

    def test_family_publisher_first_install_can_be_rolled_back(self):
        shared = self.repo / 'Shared'
        readers = shared / 'readers/calendar'
        readers.mkdir(parents=True)
        for name in ('publish_tablets_calendar.py', 'calendar_today.py',
                     'com.jarvis.family-calendar-publisher.plist'):
            (shared / name).write_text(name)
        (readers / 'icloud-caldav.py').write_text('reader')
        self.spec['family-publisher'] = {'repo': self.repo,
                                         'inputs': [('Shared', {'.py', '.plist'})]}
        artifact = manager.build('family-publisher')
        build_id = json.loads((artifact / 'manifest.json').read_text())['build_id']
        manager.write_json(self.store / 'test-results/family-publisher' / f'{build_id}.json',
                           {'build_id': build_id})
        with patch('pathlib.Path.home', return_value=self.root), \
             patch.object(manager, 'launch_loaded', side_effect=[False, True]), \
             patch.object(manager.subprocess, 'run'):
            receipt = manager.deploy_live('family-publisher', build_id)
        runtime = self.root / 'Library/Application Support/Jarvis/Publishers'
        self.assertTrue((runtime / 'publish_tablets_calendar.py').is_file())
        self.assertTrue((Path(receipt['backup']) / 'first-install').is_file())
        with patch('pathlib.Path.home', return_value=self.root), \
             patch.object(manager, 'launch_loaded', return_value=False):
            rolled_back = manager.rollback('family-publisher')
        self.assertEqual('rolled-back-untracked', rolled_back['state'])
        self.assertFalse(runtime.exists())


if __name__ == '__main__':
    unittest.main()
