"""Deploy the tested main commit to the household voice services."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.request import Request, urlopen

from . import manager, voice


COMPONENTS = ('bridge', 'website', 'owner-relay', 'echo-adapter')
HOST = '192.0.2.80'
RELAY_LABEL = 'com.ai.openclaw.jarvis-echo-owner-relay'
ECHO_LABEL = 'com.ai.openclaw.jarvis-echo-adapter'
BRIDGE_LABEL = 'com.ai.openclaw.jarvis-voice-bridge'
CURRENT = manager.STORE / 'production/current.json'
LEDGER = manager.RUNTIME / 'Echo/delegations.sqlite3'
BRIDGE_TOKEN_SERVICE = 'ai.openclaw.jarvis-voice-bridge'
BRIDGE_TOKEN_ACCOUNT = 'client-token'
PATHS = {
    'bridge': [manager.RUNTIME / 'Bridge', Path.home() / 'Library/LaunchAgents' / (BRIDGE_LABEL + '.plist')],
    'website': [manager.RUNTIME / manager.RUNTIME_WEB],
    'owner-relay': [manager.RUNTIME / 'OwnerRelayRuntime', Path.home() / 'Library/LaunchAgents' / (RELAY_LABEL + '.plist')],
    'echo-adapter': [manager.RUNTIME / 'EchoRuntime', Path.home() / 'Library/LaunchAgents' / (ECHO_LABEL + '.plist')],
}
LABELS = {'bridge': BRIDGE_LABEL, 'echo-adapter': ECHO_LABEL, 'owner-relay': RELAY_LABEL}


def main_head() -> str:
    repository = os.environ['GITHUB_REPOSITORY']
    token = os.environ['GITHUB_TOKEN']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', repository) or not token:
        raise ValueError('GitHub repository or token is unavailable')
    request = Request(f'https://api.github.com/repos/{repository}/git/ref/heads/main',
                      headers={'Authorization': f'Bearer {token}',
                               'Accept': 'application/vnd.github+json'})
    with urlopen(request, timeout=10) as response:
        return json.load(response)['object']['sha']


def read_json(url: str) -> dict:
    with urlopen(url, timeout=3) as response:
        if response.status != 200:
            raise RuntimeError(f'Production health check returned HTTP {response.status}')
        return json.load(response)


def check_services(host: str, website_id: str) -> None:
    for _ in range(20):
        try:
            bridge = read_json(f'http://{host}:18765/health')
            site = read_json(f'http://{host}:18765/build.json')
            echo = read_json(f'http://{host}:18867/health')
            if (bridge.get('ok') is True and bridge.get('service') == 'Jarvis Voice Bridge'
                    and site.get('build_id') == website_id
                    and echo.get('ok') is True and echo.get('service') == 'Jarvis Echo Adapter'
                    and manager.launch_loaded(RELAY_LABEL) and voice.relay_ready(LEDGER.parent)):
                return
        except (OSError, ValueError, RuntimeError):
            pass
        time.sleep(1)
    raise RuntimeError('Production website, Bridge, Echo or owner relay failed its health check')


def pending_jobs() -> int:
    return voice.pending_jobs(LEDGER)


def check_keychain() -> None:
    result = subprocess.run(['/usr/bin/security', 'find-generic-password', '-w',
                             '-s', BRIDGE_TOKEN_SERVICE, '-a', BRIDGE_TOKEN_ACCOUNT],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10, check=False)
    if result.returncode:
        raise RuntimeError('Runner cannot access the existing Bridge pairing token in Keychain')


def wait_for_idle(host: str, seconds: int = 120) -> None:
    for _ in range(seconds):
        echo = read_json(f'http://{host}:18867/health')
        if echo.get('ok') is not True or echo.get('service') != 'Jarvis Echo Adapter':
            raise RuntimeError('Production Echo health is unexpected')
        if not echo.get('active') and pending_jobs() == 0:
            return
        time.sleep(1)
    raise RuntimeError('Production voice session or admitted work is still active')


def stop(label: str) -> None:
    if manager.launch_loaded(label):
        subprocess.run(['/bin/launchctl', 'bootout', f'gui/{os.getuid()}/{label}'], check=True)
        for _ in range(10):
            if not manager.launch_loaded(label):
                return
            time.sleep(1)
        raise RuntimeError(f'Production service did not unload: {label}')


def start(label: str) -> None:
    if not manager.launch_loaded(label):
        plist = next(PATHS[name][-1] for name, service in LABELS.items() if service == label)
        subprocess.run(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)


def restore_failed(component: str, prior_backups: set[Path], was_loaded: bool) -> None:
    """Restore a component whose deploy failed before it could write its receipt."""
    label = LABELS.get(component)
    try:
        if label:
            stop(label)
        backup_dir = manager.STORE / 'backups' / component
        created = set(backup_dir.iterdir()) - prior_backups if backup_dir.exists() else set()
        if created:
            if len(created) != 1:
                raise RuntimeError(f'Cannot identify the {component} backup')
            backup = created.pop()
            manager.restore_paths(backup, PATHS[component])
            previous = backup / 'previous.json'
            if not previous.is_file():
                raise RuntimeError(f'Prior {component} receipt is missing')
            receipt = json.loads(previous.read_text())
            manager.write_marker(component, receipt)
            manager.write_json(manager.STORE / 'live' / component / 'current.json', receipt)
    finally:
        if label and was_loaded:
            start(label)


def deploy(sha: str, host: str = HOST) -> dict:
    if sys.platform != 'darwin':
        raise RuntimeError('Production deployment requires the Jarvis Mac')
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Pass a full commit SHA')
    if manager.run(['git', 'rev-parse', 'HEAD'], cwd=manager.REPO) != sha:
        raise ValueError('Checkout does not match requested commit')
    if manager.run(['git', 'status', '--porcelain'], cwd=manager.REPO):
        raise ValueError('Production requires a clean checkout')
    if main_head() != sha:
        raise ValueError('Requested commit is no longer the tip of main')
    check_keychain()

    live = {row['component']: row['live'] for row in manager.status() if row['component'] in COMPONENTS}
    for component in COMPONENTS:
        receipt = live.get(component)
        if (not receipt or receipt.get('state') == 'untracked' or receipt.get('drifted_files')
                or receipt.get('marker_matches') is not True):
            raise RuntimeError(f'Production {component} is untracked or drifted; inspect before auto-deploy')

    artifacts = {}
    changed = []
    for component in COMPONENTS:
        artifact = manager.build(component)
        manifest = json.loads((artifact / 'manifest.json').read_text())
        if manifest['source_commit'] != sha or manifest['source_dirty']:
            raise ValueError(f'{component} artifact does not match the clean commit')
        manager.test_build(component, manifest['build_id'])
        artifacts[component] = manifest
        if live[component]['source_sha256'] != manifest['source_sha256']:
            changed.append(component)

    if main_head() != sha:
        raise ValueError('Main advanced while production builds were tested')
    website_id = (artifacts['website']['build_id'] if 'website' in changed
                  else live['website']['build_id'])
    if not changed:
        check_services(host, website_id)
    else:
        wait_for_idle(host)
        installed = []
        failed_component = None
        prior_backups: set[Path] = set()
        service_was_loaded = False
        echo_paused = False
        try:
            for component in changed:
                if not echo_paused:
                    wait_for_idle(host)
                backup_dir = manager.STORE / 'backups' / component
                prior_backups = set(backup_dir.iterdir()) if backup_dir.exists() else set()
                service_was_loaded = manager.launch_loaded(LABELS[component]) if component in LABELS else False
                if component in ('owner-relay', 'echo-adapter'):
                    if component == 'owner-relay' and not service_was_loaded:
                        raise RuntimeError('Production owner relay is not loaded')
                    if not echo_paused:
                        if not manager.launch_loaded(ECHO_LABEL):
                            raise RuntimeError('Production Echo service is not loaded')
                        echo_paused = True
                        stop(ECHO_LABEL)
                        if pending_jobs():
                            raise RuntimeError('Production work arrived during the update')
                    # A paused adapter was loaded at the start of the transaction.
                    service_was_loaded = True
                failed_component = component
                if component == 'owner-relay':
                    stop(RELAY_LABEL)
                manager.deploy_live(component, artifacts[component]['build_id'])
                installed.append(component)
                failed_component = None
                if component == 'owner-relay':
                    voice.wait_for_relay(LEDGER.parent)
                if component == 'echo-adapter':
                    echo_paused = False
            if echo_paused:
                start(ECHO_LABEL)
                echo_paused = False
            check_services(host, website_id)
        except Exception as error:
            recovery_errors = []
            if failed_component:
                try:
                    restore_failed(failed_component, prior_backups, service_was_loaded)
                except Exception as restore_error:
                    recovery_errors.append(f'{failed_component}: {restore_error}')
            for component in reversed(installed):
                try:
                    if component in LABELS:
                        stop(LABELS[component])
                    manager.rollback(component)
                except Exception as restore_error:
                    recovery_errors.append(f'{component}: {restore_error}')
            if echo_paused:
                try:
                    start(ECHO_LABEL)
                except Exception as restore_error:
                    recovery_errors.append(f'echo restart: {restore_error}')
            if not recovery_errors:
                try:
                    check_services(host, live['website']['build_id'])
                except Exception as restore_error:
                    recovery_errors.append(f'health: {restore_error}')
            if recovery_errors:
                raise RuntimeError('Production deploy failed; recovery needs inspection: '
                                   + '; '.join(recovery_errors)) from error
            raise

    receipt = {'commit': sha, 'installed_at': datetime.now(timezone.utc).isoformat(),
               'builds': {component: (artifacts[component]['build_id'] if component in changed
                                      else live[component]['build_id']) for component in COMPONENTS},
               'changed': changed}
    manager.write_json(CURRENT, receipt)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('deploy', 'status'))
    parser.add_argument('--sha')
    parser.add_argument('--host', default=HOST)
    args = parser.parse_args()
    if args.action == 'status':
        print(json.dumps(json.loads(CURRENT.read_text()), indent=2))
    else:
        if not args.sha:
            parser.error('deploy requires --sha')
        print(json.dumps(deploy(args.sha, args.host), indent=2))


if __name__ == '__main__':
    main()
