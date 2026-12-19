"""Production automation gates and recovery without touching household services."""
import json
from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from Deploy import production


SHA = 'a' * 40


class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.artifacts = {}
        for component in production.COMPONENTS:
            artifact = self.root / component
            artifact.mkdir()
            (artifact / 'manifest.json').write_text(json.dumps({
                'source_commit': SHA, 'source_dirty': False,
                'source_sha256': component + '-source', 'build_id': component + '-build'}))
            self.artifacts[component] = artifact

    def live(self, changed=(), drift=()):
        return [{'component': component, 'live': {
            'source_sha256': ('old-' if component in changed else '') + component + '-source',
            'build_id': component + '-old-build', 'drifted_files':
                ['edited.py'] if component in drift else [], 'marker_matches': True}}
            for component in production.COMPONENTS]

    def mocks(self, live):
        patches = [
            patch.object(production.sys, 'platform', 'darwin'),
            patch.object(production, 'CURRENT', self.root / 'production/current.json'),
            patch.object(production.manager, 'STORE', self.root),
            patch.object(production.manager, 'run', side_effect=[SHA, '']),
            patch.object(production, 'main_head', return_value=SHA),
            patch.object(production.manager, 'status', return_value=live),
            patch.object(production.manager, 'build', side_effect=lambda c: self.artifacts[c]),
            patch.object(production.manager, 'test_build'),
            patch.object(production, 'wait_for_idle'),
            patch.object(production, 'check_services'),
            patch.object(production, 'check_keychain'),
            patch.object(production.manager, 'launch_loaded', return_value=True),
            patch.object(production, 'pending_jobs', return_value=0),
            patch.object(production.voice, 'relay_ready', return_value=True),
        ]
        entered = [item.start() for item in patches]
        for item in reversed(patches):
            self.addCleanup(item.stop)
        return entered

    def test_installs_only_changed_tested_components_and_writes_receipt(self):
        self.mocks(self.live(changed=('bridge',)))
        with patch.object(production.manager, 'deploy_live') as deploy_live:
            receipt = production.deploy(SHA)
        deploy_live.assert_called_once_with('bridge', 'bridge-build')
        self.assertEqual(receipt['changed'], ['bridge'])
        self.assertEqual(receipt['builds']['website'], 'website-old-build')
        self.assertEqual(json.loads((self.root / 'production/current.json').read_text())['commit'], SHA)

    def test_stale_main_is_rejected_before_build(self):
        mocks = self.mocks(self.live())
        mocks[4].return_value = 'b' * 40
        with self.assertRaisesRegex(ValueError, 'tip of main'):
            production.deploy(SHA)
        mocks[6].assert_not_called()

    def test_website_only_release_checks_new_label_without_restarting_services(self):
        self.mocks(self.live(changed=('website',)))
        with patch.object(production, 'stop') as stop, patch.object(production, 'start') as start, \
             patch.object(production.manager, 'deploy_live') as deploy_live:
            receipt = production.deploy(SHA)
        deploy_live.assert_called_once_with('website', 'website-build')
        production.check_services.assert_called_once_with(production.HOST, 'website-build')
        self.assertEqual(receipt['builds']['bridge'], 'bridge-old-build')
        stop.assert_not_called()
        start.assert_not_called()

    def test_missing_keychain_access_stops_before_build(self):
        mocks = self.mocks(self.live(changed=('bridge',)))
        mocks[10].side_effect = RuntimeError('keychain unavailable')
        with self.assertRaisesRegex(RuntimeError, 'keychain unavailable'):
            production.deploy(SHA)
        mocks[6].assert_not_called()

    def test_drifted_runtime_is_not_overwritten(self):
        mocks = self.mocks(self.live(drift=('website',)))
        with self.assertRaisesRegex(RuntimeError, 'drifted'):
            production.deploy(SHA)
        mocks[6].assert_not_called()

    def test_main_advance_during_tests_prevents_install(self):
        mocks = self.mocks(self.live(changed=('bridge',)))
        mocks[4].side_effect = [SHA, 'b' * 40]
        with patch.object(production.manager, 'deploy_live') as deploy_live:
            with self.assertRaisesRegex(ValueError, 'advanced'):
                production.deploy(SHA)
        deploy_live.assert_not_called()

    def test_relay_only_install_pauses_echo_and_restarts_it(self):
        self.mocks(self.live(changed=('owner-relay',)))
        with patch.object(production, 'stop') as stop, patch.object(production, 'start') as start, \
             patch.object(production.manager, 'deploy_live') as deploy:
            receipt = production.deploy(SHA)
        self.assertEqual([c.args[0] for c in stop.call_args_list], [production.ECHO_LABEL, production.RELAY_LABEL])
        deploy.assert_called_once_with('owner-relay', 'owner-relay-build')
        start.assert_called_once_with(production.ECHO_LABEL)
        self.assertEqual(receipt['builds']['owner-relay'], 'owner-relay-build')

    def test_relay_health_failure_rolls_back_before_echo_restart(self):
        self.mocks(self.live(changed=('owner-relay', 'echo-adapter')))
        with patch.object(production, 'stop'), patch.object(production, 'start') as start, \
             patch.object(production.manager, 'deploy_live') as install, \
             patch.object(production.manager, 'rollback') as rollback, \
             patch.object(production.voice, 'relay_ready', return_value=False), \
             patch.object(production.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'relay did not become ready'):
                production.deploy(SHA)
        install.assert_called_once_with('owner-relay', 'owner-relay-build')
        rollback.assert_called_once_with('owner-relay')
        start.assert_called_once_with(production.ECHO_LABEL)

    def test_work_arriving_during_shutdown_stops_relay_update(self):
        self.mocks(self.live(changed=('owner-relay',)))
        with patch.object(production, 'stop') as stop, patch.object(production, 'start') as start, \
             patch.object(production.manager, 'deploy_live') as install, \
             patch.object(production, 'pending_jobs', return_value=1):
            with self.assertRaisesRegex(RuntimeError, 'work arrived'):
                production.deploy(SHA)
        install.assert_not_called()
        stop.assert_called_once_with(production.ECHO_LABEL)
        start.assert_called_once_with(production.ECHO_LABEL)

    def test_failed_echo_attempt_restores_previous_components(self):
        self.mocks(self.live(changed=production.COMPONENTS))
        with patch.object(production.manager, 'deploy_live', side_effect=[None, None, None, RuntimeError('install failed')]), \
             patch.object(production, 'stop'), \
             patch.object(production, 'restore_failed') as restore_failed, \
             patch.object(production.manager, 'rollback') as rollback:
            with self.assertRaisesRegex(RuntimeError, 'install failed'):
                production.deploy(SHA)
        restore_failed.assert_called_once()
        self.assertEqual(restore_failed.call_args.args[0], 'echo-adapter')
        self.assertEqual([call.args[0] for call in rollback.call_args_list],
                         ['owner-relay', 'website', 'bridge'])
        self.assertFalse((self.root / 'production/current.json').exists())

    def test_failed_bridge_preflight_restarts_original_service(self):
        self.mocks(self.live(changed=('bridge',)))
        with patch.object(production.manager, 'deploy_live', side_effect=RuntimeError('token unavailable')), \
             patch.object(production, 'restore_failed') as restore_failed:
            with self.assertRaisesRegex(RuntimeError, 'token unavailable'):
                production.deploy(SHA)
        self.assertEqual(restore_failed.call_args.args[0], 'bridge')
        self.assertTrue(restore_failed.call_args.args[2])

    def test_failed_health_rolls_back_all_installed_components(self):
        mocks = self.mocks(self.live(changed=production.COMPONENTS))
        mocks[9].side_effect = [RuntimeError('health failed'), None]
        with patch.object(production.manager, 'deploy_live'), \
             patch.object(production, 'stop'), \
             patch.object(production.manager, 'rollback') as rollback:
            with self.assertRaisesRegex(RuntimeError, 'health failed'):
                production.deploy(SHA)
        self.assertEqual([call.args[0] for call in rollback.call_args_list],
                         ['echo-adapter', 'owner-relay', 'website', 'bridge'])

    def test_wait_for_idle_requires_no_session_or_admitted_work(self):
        with patch.object(production, 'read_json', side_effect=[
                {'service': 'Jarvis Echo Adapter', 'ok': True, 'active': True},
                {'service': 'Jarvis Echo Adapter', 'ok': True, 'active': False},
                {'service': 'Jarvis Echo Adapter', 'ok': True, 'active': False}]), \
             patch.object(production, 'pending_jobs', side_effect=[1, 0]), \
             patch.object(production.time, 'sleep') as sleep:
            production.wait_for_idle('localhost', seconds=3)
        self.assertEqual(sleep.call_count, 2)

    def test_partial_website_install_restores_backup_and_receipt(self):
        runtime = self.root / 'runtime/web'
        runtime.mkdir(parents=True)
        (runtime / 'app.js').write_text('partial update')
        backup = self.root / 'backups/website/attempt-1'
        saved = backup / Path(*runtime.parts[1:])
        saved.mkdir(parents=True)
        (saved / 'app.js').write_text('previous version')
        (backup / 'previous.json').write_text(json.dumps({
            'component': 'website', 'build_id': 'previous-build'}))
        with patch.object(production.manager, 'STORE', self.root), \
             patch.dict(production.PATHS, {'website': [runtime]}), \
             patch.object(production.manager, 'write_marker'):
            production.restore_failed('website', set(), False)
        self.assertEqual((runtime / 'app.js').read_text(), 'previous version')
        restored = json.loads((self.root / 'live/website/current.json').read_text())
        self.assertEqual(restored['build_id'], 'previous-build')

    def test_failed_preflight_without_backup_still_restarts_prior_bridge(self):
        with patch.object(production.manager, 'STORE', self.root), \
             patch.object(production, 'stop') as stop, \
             patch.object(production, 'start') as start:
            production.restore_failed('bridge', set(), True)
        stop.assert_called_once_with(production.BRIDGE_LABEL)
        start.assert_called_once_with(production.BRIDGE_LABEL)

    def test_pending_jobs_include_undelivered_work_and_light_actions(self):
        database = self.root / 'jobs.sqlite3'
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE jobs(status TEXT)')
            db.execute('CREATE TABLE light_commands(status TEXT)')
            db.executemany('INSERT INTO jobs VALUES (?)', [('completed',), ('waiting',)])
            db.executemany('INSERT INTO light_commands VALUES (?)', [('completed',), ('queued',)])
        with patch.object(production, 'LEDGER', database):
            self.assertEqual(production.pending_jobs(), 2)


if __name__ == '__main__':
    unittest.main()
