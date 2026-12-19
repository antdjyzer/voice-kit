"""Install a tested branch snapshot beside the live voice services.

The single staging slot serves the browser on 18775/18776 and the desk Echo on
18870. Its own owner relay uses isolated jobs, IPC state and worker sessions.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import secrets
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen

from . import manager, voice

STAGING = Path.home() / 'Library/Application Support/Jarvis/Staging'
LAUNCH = Path.home() / 'Library/LaunchAgents'
PRODUCTION = Path.home() / 'Library/Application Support/Jarvis'
BRIDGE_LABEL = 'com.ai.openclaw.jarvis-voice-bridge-staging'
ECHO_LABEL = 'com.ai.openclaw.jarvis-echo-adapter-staging'
RELAY_LABEL = 'com.ai.openclaw.jarvis-echo-owner-relay-staging'
COMPONENTS = ('website', 'bridge', 'echo-adapter', 'owner-relay')
PORTS = {'bridge': 18775, 'https': 18776, 'echo': 18870}
WEBSITE_URL = 'https://staging.jarvisvoice.example.invalid/'


def command(*args: str | Path) -> None:
    subprocess.run([str(arg) for arg in args], check=True)


def launch_path(label: str) -> Path:
    return LAUNCH / (label + '.plist')


def loaded(label: str) -> bool:
    return subprocess.run(['/bin/launchctl', 'print', f'gui/{os.getuid()}/{label}'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def stop(label: str) -> None:
    if loaded(label):
        command('/bin/launchctl', 'bootout', f'gui/{os.getuid()}/{label}')
        for _ in range(10):
            if not loaded(label):
                return
            time.sleep(1)
        raise RuntimeError(f'Staging service did not unload: {label}')


def start(label: str) -> None:
    for attempt in range(5):
        result = subprocess.run(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}',
                                 str(launch_path(label))], capture_output=True, text=True)
        if result.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f'Staging service failed to load: {label}: {result.stderr.strip()}')


def service(label: str, arguments: list[str], cwd: Path, stdout: Path,
            environment: dict[str, str] | None = None) -> dict:
    value = {'Label': label, 'ProgramArguments': arguments, 'WorkingDirectory': str(cwd),
             'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 10,
             'Umask': 0o077, 'StandardOutPath': str(stdout),
             'StandardErrorPath': str(stdout)}
    if environment:
        value['EnvironmentVariables'] = environment
    return value


def healthy(url: str, expected: str | None = None) -> bool:
    try:
        with urlopen(url, timeout=2) as response:
            if response.status != 200:
                return False
            value = json.load(response)
            if expected is None:
                return value.get('service') == 'Jarvis Echo Adapter' and value.get('ok') is True
            return value.get('build_id') == expected
    except (OSError, ValueError):
        return False


def relay_ready() -> bool:
    return loaded(RELAY_LABEL) and voice.relay_ready(STAGING / 'Echo')


def check_services(host: str, website_id: str) -> None:
    for _ in range(20):
        if (healthy(f'http://{host}:{PORTS["bridge"]}/build.json', website_id)
                and healthy(f'http://{host}:{PORTS["echo"]}/health') and relay_ready()):
            return
        time.sleep(1)
    raise RuntimeError('Staging Bridge, Echo or owner relay failed its health check')


def wait_for_echo_idle(host: str) -> None:
    for _ in range(120):
        try:
            with urlopen(f'http://{host}:{PORTS["echo"]}/health', timeout=2) as response:
                value = json.load(response)
                if value.get('service') != 'Jarvis Echo Adapter':
                    raise RuntimeError('Staging Echo port is occupied by another service')
                idle = not value.get('active')
        except OSError:
            idle = not loaded(ECHO_LABEL)
        if idle and not voice.pending_jobs(STAGING / 'Echo/delegations.sqlite3', first_install=True):
            return
        time.sleep(1)
    raise RuntimeError('Staging voice session or admitted work is still active')


def deploy(branch: str, sha: str, host: str) -> dict:
    if sys.platform != 'darwin':
        raise RuntimeError('Staging deployment requires the Mac that hosts Jarvis')
    if not branch or branch == 'main' or '/' in sha or len(sha) != 40:
        raise ValueError('Pass a feature branch and its full commit SHA')
    if manager.run(['git', 'rev-parse', 'HEAD'], cwd=manager.REPO) != sha:
        raise ValueError('Checkout does not match requested commit')
    if manager.run(['git', 'status', '--porcelain'], cwd=manager.REPO):
        raise ValueError('Staging requires a clean checkout')
    if not (PRODUCTION / 'EchoRuntime/.venv/bin/python').is_file():
        raise RuntimeError('Production Echo Python environment is unavailable')
    token = (PRODUCTION / 'Echo/adapter.token').read_text().strip()
    if not token:
        raise RuntimeError('Production Echo adapter token is empty')
    tls = PRODUCTION / 'Bridge/tls'
    for name in ('server.crt', 'server.key', 'ca.crt'):
        if not (tls / name).is_file():
            raise RuntimeError(f'Bridge TLS file is unavailable: {name}')

    current_file = STAGING / 'current.json'
    if current_file.exists():
        current = json.loads(current_file.read_text())
        if current.get('commit') == sha:
            website_id = current.get('builds', {}).get('website')
            if (healthy(f'http://{host}:{PORTS["bridge"]}/build.json', website_id)
                    and healthy(f'http://{host}:{PORTS["echo"]}/health') and relay_ready()):
                return current
            raise RuntimeError('Existing staging release is unhealthy; inspect it before retrying')

    artifacts = {}
    for component in COMPONENTS:
        artifact = manager.build(component)
        manifest = json.loads((artifact / 'manifest.json').read_text())
        if manifest['source_commit'] != sha or manifest['source_dirty']:
            raise ValueError(f'{component} artifact is not from the clean requested commit')
        manager.test_build(component, manifest['build_id'])
        artifacts[component] = (artifact, manifest['build_id'])

    STAGING.mkdir(parents=True, exist_ok=True, mode=0o700)
    release = STAGING / 'releases' / sha
    if release.exists():
        # A failed install may leave a prepared release behind. Rebuild it only
        # when neither service definition points at it.
        if any(launch_path(label).exists() and str(release).encode() in launch_path(label).read_bytes()
               for label in (BRIDGE_LABEL, ECHO_LABEL, RELAY_LABEL)):
            raise ValueError(f'Staging release is still referenced by a service: {sha}')
        shutil.rmtree(release)
    source = release / 'source'
    source.mkdir(parents=True)
    relay_source = release / 'owner-relay'
    shutil.copytree(artifacts['owner-relay'][0] / 'source', relay_source)
    for component in ('echo-adapter', 'bridge'):
        shutil.copytree(artifacts[component][0] / 'source', source, dirs_exist_ok=True)
    shutil.copytree(artifacts['website'][0] / 'source/Bridge/web',
                    source / 'Bridge/web', dirs_exist_ok=True)
    shutil.copy2(artifacts['website'][0] / 'output/build.json', source / 'Bridge/web/build.json')
    state = STAGING / 'Echo'
    state.mkdir(mode=0o700, exist_ok=True)
    token_file = state / 'adapter.token'
    if token_file.exists() and token_file.read_text().strip() != token:
        raise RuntimeError('Staging Echo token differs from the controller token')
    if not token_file.exists():
        fd = os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(token)
    logs = STAGING / 'logs'
    logs.mkdir(mode=0o700, exist_ok=True)
    python = str(PRODUCTION / 'EchoRuntime/.venv/bin/python')
    bridge = service(BRIDGE_LABEL, [python, '-u', str(source / 'Bridge/jarvis_voice_bridge.py'),
               '--environment', 'staging', '--host', host, '--port', str(PORTS['bridge']), '--https-port', str(PORTS['https']),
               '--cert', str(tls / 'server.crt'), '--key', str(tls / 'server.key'),
               '--ca', str(tls / 'ca.crt'), '--log', str(logs / 'bridge.jsonl')],
               source, logs / 'bridge-service.log',
               {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'})
    echo = service(ECHO_LABEL, [python, '-u', str(source / 'Echo/adapter.py'),
            '--environment', 'staging', '--host', host, '--port', str(PORTS['echo']), '--state', str(state),
            '--relay-state', str(state), '--delegation-mode', 'responses'],
            source, logs / 'echo-service.log',
            {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'})
    relay = service(RELAY_LABEL, ['/opt/homebrew/bin/python3', '-u', str(relay_source / 'Echo/owner_relay.py'),
                    '--environment', 'staging'], relay_source, logs / 'owner-relay.log',
                    {'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'})
    relay.update(ExitTimeOut=35, ProcessType='Background')
    # Start the consumer before admission. Stop in the opposite order.
    definitions = {RELAY_LABEL: relay, ECHO_LABEL: echo, BRIDGE_LABEL: bridge}
    old = {label: launch_path(label).read_bytes() if launch_path(label).exists() else None
           for label in definitions}
    LAUNCH.mkdir(parents=True, exist_ok=True)
    wait_for_echo_idle(host)
    try:
        for label in reversed(definitions):
            stop(label)
        if voice.pending_jobs(state / 'delegations.sqlite3', first_install=True):
            raise RuntimeError('Staging work arrived during the update')
        for label, definition in definitions.items():
            path = launch_path(label)
            with path.open('wb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                plistlib.dump(definition, stream)
            start(label)
            if label == RELAY_LABEL:
                voice.wait_for_relay(state)
        check_services(host, artifacts['website'][1])
    except Exception:
        for label in reversed(definitions):
            stop(label)
        for label, contents in old.items():
            path = launch_path(label)
            if contents is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(contents)
                path.chmod(0o600)
                start(label)
        raise
    receipt = {'branch': branch, 'commit': sha,
               'installed_at': datetime.now(timezone.utc).isoformat(),
               'builds': {name: build_id for name, (_, build_id) in artifacts.items()},
               'website': WEBSITE_URL,
               'echo': f'ws://{host}:{PORTS["echo"]}/echo'}
    manager.write_json(STAGING / 'current.json', receipt)
    return receipt


def pair() -> str:
    current = json.loads((STAGING / 'current.json').read_text())
    code = secrets.token_hex(12)
    source = STAGING / 'releases' / current['commit'] / 'source/Bridge/web-pairing.json'
    manager.write_json(source, {'code': code, 'expires': time.time() + 900})
    return WEBSITE_URL + f'#pair={code}'


def route_echo(action: str, ha_host: str, host: str) -> dict:
    device_id = os.environ['ECHO_DEVICE_ID'].strip()
    if not device_id: raise ValueError('Set ECHO_DEVICE_ID')
    if action == 'activate' and not healthy(f'http://{host}:{PORTS["echo"]}/health'):
        raise RuntimeError('Start and health-check the staging Echo adapter first')
    target = f'ws://{host}:{PORTS["echo"] if action == "activate" else 18867}/echo'
    script = f'''import json, os, pathlib, time
root = pathlib.Path('/share/echomuse-example')
route = root / 'route.json'
status = root / 'status.json'
cfg = json.loads(route.read_text())
if cfg.get('device_id') != {device_id!r} or cfg.get('enabled') is not True:
    raise SystemExit('Office Echo route has unexpected settings')
current = cfg.get('url')
if current not in ('ws://{host}:18867/echo', 'ws://{host}:{PORTS["echo"]}/echo'):
    raise SystemExit('Office Echo route points to an unknown adapter')
if status.exists():
    state = json.loads(status.read_text())
    if time.time() - state.get('at', 0) < 60 and state.get('state') not in ('idle', 'fallback'):
        raise SystemExit('Office Echo is active; retry after the conversation ends')
cfg['url'] = {target!r}
temporary = route.with_suffix('.json.staging-next')
with temporary.open('w') as stream:
    json.dump(cfg, stream, indent=2)
    stream.write('\\n')
    stream.flush()
    os.fsync(stream.fileno())
os.chmod(temporary, 0o600)
os.replace(temporary, route)
print(json.dumps({{'device_id': cfg['device_id'], 'url': cfg['url']}}))
'''
    result = subprocess.run(['ssh', ha_host, 'python3', '-'], input=script,
                            text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('deploy', 'status', 'pair', 'activate-echo', 'production-echo'))
    parser.add_argument('--branch')
    parser.add_argument('--sha')
    parser.add_argument('--host', default='192.0.2.80')
    parser.add_argument('--ha-host', default='ha')
    args = parser.parse_args()
    if args.action == 'deploy':
        if not args.branch or not args.sha:
            parser.error('deploy requires --branch and --sha')
        print(json.dumps(deploy(args.branch, args.sha, args.host), indent=2))
    elif args.action == 'status':
        print(json.dumps(json.loads((STAGING / 'current.json').read_text()), indent=2))
    elif args.action == 'pair':
        print(pair())
    else:
        print(json.dumps(route_echo('activate' if args.action == 'activate-echo' else 'production',
                                   args.ha_host, args.host), indent=2))


if __name__ == '__main__':
    main()
