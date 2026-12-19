"""Immutable local builds from the current files, including uncommitted edits.

Source selection is explicit so private runtime state and credentials cannot be
accidentally swept into a build. Test installs are isolated file snapshots; a
live install is a separate explicit command.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

from .components import WEBSITE_ASSETS, WEBSITE_PUBLIC, component_specs

REPO = Path(__file__).resolve().parent.parent
STORE = Path(os.environ.get('JARVIS_DEPLOY_HOME', Path.home() / 'Library/Application Support/Jarvis/Deployments'))
RUNTIME = Path.home() / 'Library/Application Support/Jarvis'
RUNTIME_WEB = 'Bridge/web'
EXTERNAL = Path(os.environ.get('JARVIS_ECHOMUSE_REPO', REPO.parent / 'jarvis-echomuse-controller'))
EXCLUDED = {'.git', '.venv', '__pycache__', '.build', 'build', 'logs'}

COMPONENTS = component_specs(REPO, EXTERNAL)


def run(args: list[str | Path], *, cwd: Path | None = None, env: dict | None = None) -> str:
    result = subprocess.run([str(arg) for arg in args], cwd=cwd, env=env,
                            check=True, text=True, capture_output=True)
    return result.stdout.strip()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def file_map(root: Path) -> dict[str, str]:
    return {str(path.relative_to(root)): sha256(path) for path in sorted(root.rglob('*')) if path.is_file()}


def digest_map(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def source_files(component: str) -> list[Path]:
    spec = COMPONENTS[component]
    root = spec['repo']
    if not root.is_dir():
        raise ValueError(f'Source checkout missing: {root}')
    selected = set()
    for name, suffixes in spec['inputs']:
        base = root / name
        if not base.exists():
            if name == 'Android/deps':
                continue
            raise ValueError(f'Required source missing: {base}')
        if base.is_symlink() or any((root / p).is_symlink() for p in Path(name).parents if p != Path('.')):
            raise ValueError(f'Expected a regular source file or directory: {base}')
        if suffixes is None and not base.is_file():
            raise ValueError(f'Expected a regular source file: {base}')
        paths = base.rglob('*') if base.is_dir() else [base]
        for path in paths:
            if not path.is_file() or path.is_symlink():
                continue
            relative = path.relative_to(root)
            if any(part in EXCLUDED or part.startswith('.') for part in relative.parts):
                continue
            if suffixes is None or path.suffix in suffixes:
                selected.add(path)
    if not selected:
        raise ValueError(f'No source files for {component}')
    return sorted(selected)


def git_state(root: Path, paths: list[Path]) -> tuple[str | None, list[str]]:
    try:
        commit = run(['git', 'rev-parse', 'HEAD'], cwd=root)
        rel = [str(path.relative_to(root)) for path in paths]
        dirty = run(['git', 'status', '--porcelain', '--untracked-files=all', '--', *rel], cwd=root)
        return commit, dirty.splitlines() if dirty else []
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None, []


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, name = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(handle, 'w') as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def build(component: str) -> Path:
    spec = COMPONENTS[component]
    root = spec['repo']
    files = source_files(component)
    commit, dirty = git_state(root, files)
    STORE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix=f'{component}-', dir=STORE) as temp:
        work = Path(temp)
        snapshot = work / 'source'
        for source in files:
            target = snapshot / source.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        if component in ('bridge', 'echo-adapter'):
            from Shared.voice import load_voice, PROFILES
            surface = 'website' if component == 'bridge' else 'echo'
            for profile in PROFILES:
                load_voice(surface, snapshot / 'Shared/voice', profile=profile)
        inputs = file_map(snapshot)
        source_digest = digest_map(inputs)
        build_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '-' + source_digest[:12]
        built_at = datetime.now(timezone.utc).isoformat()
        output = work / 'output'
        output.mkdir()
        if component == 'website':
            write_json(output / 'build.json',
                       {'component': component, 'build_id': build_id,
                        'built_at': built_at, 'source_commit': commit,
                        'source_dirty': bool(dirty), 'source_sha256': source_digest})
        elif component == 'android-apk':
            build_root = work / 'build-work'
            shutil.copytree(snapshot, build_root)
            build_metadata = {'component': component, 'build_id': build_id,
                              'source_commit': commit, 'source_sha256': source_digest,
                              'source_dirty': bool(dirty)}
            metadata_path = work / 'android-build-metadata.json'
            write_json(metadata_path, build_metadata)
            env = {**os.environ, 'JARVIS_BUILD_METADATA_JSON': str(metadata_path)}
            subprocess.run([sys.executable, str(build_root / 'Android/build.py')], cwd=build_root,
                           env=env, check=True)
            shutil.copy2(build_root / 'Android/build/jarvis.apk', output / 'jarvis.apk')
        elif component == 'echomuse':
            # Home Assistant compiles this source overlay on its host. Keep the
            # exact source snapshot as the artifact; never capture /data or /share.
            pass
        if (work / 'build-work').exists():
            shutil.rmtree(work / 'build-work')
        artifacts = file_map(output)
        manifest = {'schema': 1, 'component': component, 'build_id': build_id,
                    'built_at': built_at,
                    'source_repo': str(root), 'source_commit': commit,
                    'source_dirty': bool(dirty), 'dirty_paths': dirty,
                    'source_files': inputs, 'source_sha256': source_digest,
                    'output_files': artifacts, 'output_sha256': digest_map(artifacts)}
        write_json(work / 'manifest.json', manifest)
        destination = STORE / 'builds' / component / build_id
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if destination.exists():
            raise ValueError(f'Build already exists: {destination}')
        shutil.move(str(work), destination)
    return destination


def load_build(component: str, build_id: str) -> tuple[Path, dict]:
    if '/' in build_id or build_id.startswith('.'):
        raise ValueError('Invalid build ID')
    location = STORE / 'builds' / component / build_id
    manifest = json.loads((location / 'manifest.json').read_text())
    if manifest.get('component') != component or manifest.get('build_id') != build_id:
        raise ValueError('Build identity mismatch')
    if file_map(location / 'source') != manifest['source_files']:
        raise ValueError('Source artifact checksum mismatch')
    if file_map(location / 'output') != manifest['output_files']:
        raise ValueError('Build output checksum mismatch')
    return location, manifest


def stage(component: str, build_id: str) -> Path:
    location, manifest = load_build(component, build_id)
    destination = STORE / 'test' / component / build_id
    if not destination.exists():
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copytree(location, destination)
    load = json.loads((destination / 'manifest.json').read_text())
    if load != manifest or file_map(destination / 'source') != manifest['source_files'] or file_map(destination / 'output') != manifest['output_files']:
        raise ValueError('Staged files differ from build')
    write_json(STORE / 'test' / component / 'current.json',
               {'build_id': build_id, 'component': component, 'staged_at': datetime.now(timezone.utc).isoformat()})
    return destination


def website_public(source: Path) -> Path:
    """Resolve assets inside a snapshot, including immutable pre-move builds."""
    public = source / WEBSITE_PUBLIC
    if not public.is_dir() and (source / 'Bridge/test_web_responses.js').is_file():
        public = source / 'Bridge/web'
    if public.parent.is_symlink() or public.is_symlink():
        raise ValueError('Website assets must be inside the snapshot')
    for name in WEBSITE_ASSETS:
        asset = public / name
        if asset.is_symlink() or not asset.is_file():
            raise ValueError(f'Missing or invalid website asset: {asset}')
    return public


def install_website(artifact: Path, web: Path) -> list[Path]:
    """Assemble the same public files for preview, staging and live, label last."""
    public = website_public(artifact / 'source')
    files = [public / name for name in WEBSITE_ASSETS] + [artifact / 'output/build.json']
    web.mkdir(parents=True, exist_ok=True)
    installed = []
    for file in files:
        target = web / file.name
        next_file = web / ('.' + file.name + '.next')
        shutil.copy2(file, next_file)
        os.replace(next_file, target)
        installed.append(target)
    for old_file in web.iterdir():
        if old_file.is_file() and old_file not in installed:
            old_file.unlink()
    return installed


def test_build(component: str, build_id: str, *, docker_host: str | None = None) -> None:
    if component == 'echomuse' and not docker_host and not shutil.which('docker'):
        raise ValueError('Pass --docker-host with a Docker host, or install Docker locally')
    location = stage(component, build_id)
    manifest = json.loads((location / 'manifest.json').read_text())
    source = location / 'source'
    output = location / 'output'
    echo_python = RUNTIME / 'EchoRuntime/.venv/bin/python'
    python = os.environ.get('JARVIS_TEST_PYTHON') or str(
        echo_python if echo_python.exists() else Path(sys.executable))
    commands = {
        'bridge': [[python, source / 'Bridge/run_delegation_tests.py']],
        'family-publisher': [[python, '-m', 'unittest', 'discover', '-s', 'Shared',
                              '-p', 'test_publish_tablets_calendar.py', '-q']],
        'echo-adapter': [[python, source / 'Echo/run_regressions.py']],
        'owner-relay': [[python, '-m', 'py_compile', *sorted((source / 'Echo').glob('*.py'))],
                        ['node', '--check', source / 'Echo/owner_gateway.mjs'],
                        [python, '-m', 'unittest', 'discover', '-s', 'Echo', '-p', 'test_owner_relay.py', '-q'],
                        ['node', source / 'Echo/test_relay_automation.js']],
        'tablet-proxy': [[python, '-m', 'unittest', 'discover', '-s', 'Android', '-p', 'test_proxy.py', '-q']],
        'android-apk': [[Path(os.environ.get('ANDROID_HOME', Path.home() / 'Library/Android/sdk')) / 'build-tools/35.0.0/apksigner',
                         'verify', '--verbose', output / 'jarvis.apk']],
        'echomuse': [],
    }
    if component == 'website':
        public = website_public(source)
        commands['website'] = [['node', '--check', public / 'app.js'],
                               ['node', public.parent / 'test_web_responses.js']]
    # Older Bridge snapshots bundled the browser replay and predate this flag.
    if component == 'bridge' and not (source / 'Bridge/test_web_responses.js').is_file():
        commands['bridge'][0].append('--bridge-only')
    # Bridge runs under the Mac system Python in production. Staging uses
    # Echo's newer interpreter, so exercise daily reads under both.
    if component == 'bridge' and sys.platform == 'darwin' and python != '/usr/bin/python3':
        commands['bridge'].append(['/usr/bin/python3', '-m', 'unittest', 'discover',
                                   '-s', 'Bridge', '-p', 'test_family_queries.py', '-q'])
    for command in commands[component]:
        # Re-testing an immutable stage must not find generated bytecode.
        env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}
        if component == 'android-apk':
            java = Path(env.get('JAVA_HOME', '/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home'))
            env['JAVA_HOME'] = str(java)
            env['PATH'] = str(java / 'bin') + os.pathsep + env['PATH']
        subprocess.run([str(value) for value in command], cwd=source, env=env, check=True)
    if component == 'website':
        metadata = json.loads((output / 'build.json').read_text())
        if any(metadata.get(key) != manifest[key] for key in
               ('build_id', 'built_at', 'source_commit', 'source_dirty', 'source_sha256')):
            raise ValueError('Website build label differs from its manifest')
    if component == 'android-apk':
        with zipfile.ZipFile(output / 'jarvis.apk') as apk:
            embedded = json.loads(apk.read('assets/jarvis-build.json'))
        if embedded['build_id'] != build_id or embedded['source_sha256'] != manifest['source_sha256']:
            raise ValueError('APK build identity differs from its manifest')
    if component == 'echomuse':
        tag = f'jarvis-echomuse:test-{build_id}'
        if docker_host:
            if not re.fullmatch(r'[A-Za-z0-9_.-]+', docker_host):
                raise ValueError('Invalid Docker SSH host')
            remote = run(['ssh', docker_host, 'mktemp -d /tmp/jarvis-echomuse-test.XXXXXX'])
            try:
                subprocess.run(['scp', '-r', str(source) + '/.', f'{docker_host}:{remote}/'], check=True)
                verify_ha_files(docker_host, remote, manifest['source_files'])
                subprocess.run(['ssh', docker_host,
                                f'docker build --platform linux/amd64 -t {shlex.quote(tag)} {shlex.quote(remote)}'],
                               check=True)
            finally:
                subprocess.run(['ssh', docker_host, f'rm -r -- {shlex.quote(remote)}'], check=False)
        else:
            subprocess.run(['docker', 'build', '--platform', 'linux/amd64', '-t', tag, str(source)],
                           check=True)
    write_json(STORE / 'test-results' / component / f'{build_id}.json',
               {'build_id': build_id, 'passed_at': datetime.now(timezone.utc).isoformat(),
                'docker_host': docker_host if component == 'echomuse' else None})


def backup_paths(component: str, paths: list[Path]) -> Path:
    destination = STORE / 'backups' / component / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    previous = STORE / 'live' / component / 'current.json'
    if previous.exists():
        destination.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copy2(previous, destination / 'previous.json')
    for path in paths:
        if not path.exists():
            continue
        relative = Path(*path.parts[1:])
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_dir():
            shutil.copytree(path, target, symlinks=True)
        else:
            shutil.copy2(path, target)
    return destination


def launch_loaded(label: str) -> bool:
    return subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{label}'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def installed_hashes(paths: list[Path]) -> dict[str, str]:
    return {str(path): sha256(path) for path in paths if path.is_file()}


def runtime_marker(component: str) -> Path | None:
    return {
        'website': RUNTIME / 'Bridge/deployment-website.json',
        'bridge': RUNTIME / 'Bridge/deployment-bridge.json',
        'family-publisher': Path.home() / 'Library/Application Support/Jarvis/Publishers/deployment.json',
        'echo-adapter': RUNTIME / 'EchoRuntime/deployment.json',
        'owner-relay': RUNTIME / 'OwnerRelayRuntime/deployment.json',
        'tablet-proxy': RUNTIME / 'TabletRuntime/deployment.json',
    }.get(component)


def write_marker(component: str, receipt: dict) -> None:
    marker = runtime_marker(component)
    if marker:
        write_json(marker, {key: receipt.get(key) for key in
                            ('component', 'build_id', 'installed_at', 'source_commit',
                             'source_dirty', 'source_sha256', 'output_sha256')})


def restore_paths(backup: Path, paths: list[Path]) -> None:
    for target in paths:
        saved = backup / Path(*target.parts[1:])
        if not saved.exists():
            raise ValueError(f'Rollback copy missing: {saved}')
        target.parent.mkdir(parents=True, exist_ok=True)
        replacement = target.with_name(target.name + '.rollback-next')
        if replacement.exists():
            raise ValueError(f'Inspect leftover rollback path before retrying: {replacement}')
        if saved.is_dir():
            shutil.copytree(saved, replacement, symlinks=True)
            if target.exists():
                shutil.rmtree(target)
        else:
            shutil.copy2(saved, replacement)
        os.replace(replacement, target)


def verify_ha_files(host: str, directory: str, expected: dict[str, str]) -> None:
    for relative, digest in expected.items():
        remote_file = shlex.quote(directory + '/' + relative)
        observed = run(['ssh', host, f'sha256sum {remote_file}']).split()[0]
        if observed != digest:
            raise ValueError(f'Home Assistant source checksum mismatch: {relative}')


def preview(component: str, build_id: str, *, website_build: str | None, port: int) -> None:
    if component not in ('bridge', 'echo-adapter'):
        raise ValueError('Interactive preview is available for bridge and echo-adapter')
    if not 1024 <= port <= 65535:
        raise ValueError('Preview port must be between 1024 and 65535')
    location, _ = load_build(component, build_id)
    result = STORE / 'test-results' / component / f'{build_id}.json'
    if not result.exists():
        raise ValueError('Run artifact tests before starting a preview')
    with tempfile.TemporaryDirectory(prefix=f'preview-{component}-', dir=STORE) as temp:
        root = Path(temp)
        shutil.copytree(location / 'source', root / 'source')
        source = root / 'source'
        env = {**os.environ, 'JARVIS_TEST_MODE': '1'}
        if component == 'bridge':
            if not website_build:
                raise ValueError('Pass --website-build with a tested website artifact')
            website, _ = load_build('website', website_build)
            if not (STORE / 'test-results' / 'website' / f'{website_build}.json').exists():
                raise ValueError('Run website artifact tests before preview')
            install_website(website, source / RUNTIME_WEB)
            token = secrets.token_urlsafe(32)
            code = secrets.token_hex(12)
            write_json(source / 'Bridge/web-pairing.json',
                       {'code': code, 'expires': time.time() + 900})
            env['JARVIS_VOICE_BRIDGE_TOKEN'] = token
            command = [sys.executable, source / 'Bridge/jarvis_voice_bridge.py',
                       '--host', '127.0.0.1', '--port', str(port), '--log', root / 'bridge.jsonl']
            print(f'Test website: http://127.0.0.1:{port}/#pair={code}', flush=True)
            print('OpenClaw actions are disabled in this preview. Ctrl-C stops it.', flush=True)
        else:
            state = root / 'state'
            state.mkdir(mode=0o700)
            echo_python = RUNTIME / 'EchoRuntime/.venv/bin/python'
            python = echo_python if echo_python.exists() else Path(sys.executable)
            command = [python, source / 'Echo/adapter.py', '--host', '127.0.0.1',
                       '--port', str(port), '--state', state, '--delegation-mode', 'responses']
            print(f'Test Echo adapter: http://127.0.0.1:{port}/health', flush=True)
            print('No physical Echo controller is connected. Ctrl-C stops it.', flush=True)
        process = subprocess.Popen([str(item) for item in command], cwd=source, env=env,
                                   start_new_session=True)
        try:
            if process.wait():
                raise ValueError(f'Preview process exited with status {process.returncode}')
        except KeyboardInterrupt:
            process.terminate()
            process.wait(timeout=5)
            print('Test preview stopped.', flush=True)


def deploy_live(component: str, build_id: str, *, device: str | None = None,
                ha_host: str | None = None) -> dict:
    location, manifest = load_build(component, build_id)
    passed = STORE / 'test-results' / component / f'{build_id}.json'
    if not passed.exists() or json.loads(passed.read_text()).get('build_id') != build_id:
        raise ValueError('Run `test` on this exact build before a live deployment')
    source = location / 'source'
    output = location / 'output'
    installed: list[Path] = []
    backup = None
    verification = 'installed file hashes recorded locally'
    if component == 'website':
        web = RUNTIME / RUNTIME_WEB
        if not web.is_dir():
            raise ValueError('Install the website bridge first')
        backup = backup_paths(component, [web])
        installed = install_website(location, web)
    elif component == 'bridge':
        runtime = RUNTIME / 'Bridge'
        plist = Path.home() / 'Library/LaunchAgents/com.ai.openclaw.jarvis-voice-bridge.plist'
        if not runtime.is_dir() or not plist.exists():
            raise ValueError('The existing bridge and LaunchAgent are required')
        backup = backup_paths(component, [runtime, plist])
        subprocess.run(['/bin/zsh', str(source / 'Bridge/install-bridge.sh'), '--bridge-only'], check=True)
        installed = [runtime / name for name in ('jarvis_voice_bridge.py', 'light_commands.py',
                     'voice_jobs.py', 'calendar_today.py', 'fast_home.py')]
        installed += [p for p in (runtime / 'voice').rglob('*') if p.suffix in {'.py', '.md', '.json'}]
        installed += sorted((runtime / 'readers/calendar').glob('*'))
        installed.append(plist)
    elif component == 'family-publisher':
        label = 'com.jarvis.family-calendar-publisher'
        runtime = Path.home() / 'Library/Application Support/Jarvis/Publishers'
        plist = Path.home() / 'Library/LaunchAgents' / f'{label}.plist'
        if launch_loaded(label):
            raise ValueError(f'{label} is loaded. Boot it out before deployment')
        first_install = not runtime.exists() and not plist.exists()
        backup = backup_paths(component, [runtime, plist])
        if first_install:
            backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            (backup / 'first-install').touch(mode=0o600)
        runtime.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ('publish_tablets_calendar.py', 'calendar_today.py'):
            target = runtime / name
            shutil.copy2(source / 'Shared' / name, target)
            installed.append(target)
        readers = runtime / 'readers/calendar'
        readers.mkdir(parents=True, exist_ok=True, mode=0o700)
        for file in (source / 'Shared/readers/calendar').iterdir():
            if file.is_file():
                target = readers / file.name
                shutil.copy2(file, target)
                installed.append(target)
        plist.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / 'Shared/com.jarvis.family-calendar-publisher.plist', plist)
        installed.append(plist)
        (Path.home() / 'Library/Logs/Jarvis').mkdir(parents=True, exist_ok=True)
        subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)
        if not launch_loaded(label):
            raise ValueError(f'{label} did not load after deployment')
    elif component in ('echo-adapter', 'owner-relay'):
        label = ('com.ai.openclaw.jarvis-echo-adapter' if component == 'echo-adapter'
                 else 'com.ai.openclaw.jarvis-echo-owner-relay')
        runtime = RUNTIME / ('EchoRuntime' if component == 'echo-adapter' else 'OwnerRelayRuntime')
        plist = Path.home() / 'Library/LaunchAgents' / f'{label}.plist'
        if launch_loaded(label):
            raise ValueError(f'{label} is loaded. Finish active work and boot it out before deployment')
        backup = backup_paths(component, [runtime, plist])
        script = source / 'Echo' / ('service.py' if component == 'echo-adapter' else 'owner_service.py')
        subprocess.run([sys.executable, str(script), 'deploy'], check=True)
        runtime_manifest = json.loads((runtime / 'manifest.json').read_text())
        installed = [runtime / name for name in runtime_manifest]
        installed.append(runtime / 'manifest.json')
        if not plist.exists():
            raise ValueError(f'Missing retained LaunchAgent plist: {plist}')
        subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)
        if not launch_loaded(label):
            raise ValueError(f'{label} did not load after deployment')
    elif component == 'tablet-proxy':
        label = 'com.ai.openclaw.jarvis-tablet'
        runtime = RUNTIME / 'TabletRuntime'
        plist = Path.home() / 'Library/LaunchAgents' / f'{label}.plist'
        if launch_loaded(label):
            raise ValueError(f'{label} is loaded. Close tablet audio and boot it out first')
        if not plist.exists():
            raise ValueError('Provision the tablet proxy before updating it')
        backup = backup_paths(component, [runtime / 'proxy.py', plist])
        target = runtime / 'proxy.py'
        shutil.copy2(source / 'Android/proxy.py', target)
        target.chmod(0o600)
        installed = [target]
        subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)
        if not launch_loaded(label):
            raise ValueError(f'{label} did not load after deployment')
    elif component == 'android-apk':
        if not device:
            raise ValueError('Pass --device with the ADB serial for the tablet')
        previous = run(['adb', '-s', device, 'shell', 'pm', 'path', 'com.example.jarvis']).splitlines()
        previous_paths = [line.removeprefix('package:').strip() for line in previous
                          if line.startswith('package:')]
        if len(previous_paths) == 1:
            backup = STORE / 'backups/android-apk' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
            backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            subprocess.run(['adb', '-s', device, 'pull', previous_paths[0], str(backup / 'previous.apk')],
                           check=True, stdout=subprocess.DEVNULL)
            old_record = STORE / 'live/android-apk/current.json'
            if old_record.exists():
                shutil.copy2(old_record, backup / 'previous.json')
        subprocess.run(['adb', '-s', device, 'install', '-r', str(output / 'jarvis.apk')], check=True)
        packages = run(['adb', '-s', device, 'shell', 'pm', 'path', 'com.example.jarvis']).splitlines()
        paths = [line.removeprefix('package:').strip() for line in packages if line.startswith('package:')]
        if len(paths) != 1:
            raise ValueError('The installed APK is split or its package path is unavailable; inspect the tablet')
        with tempfile.TemporaryDirectory(prefix='jarvis-apk-verify-') as temp:
            pulled = Path(temp) / 'installed.apk'
            subprocess.run(['adb', '-s', device, 'pull', paths[0], str(pulled)], check=True,
                           stdout=subprocess.DEVNULL)
            if sha256(pulled) != sha256(output / 'jarvis.apk'):
                raise ValueError('Tablet APK differs from the signed build')
        installed = [output / 'jarvis.apk']
        verification = 'installed APK pulled from tablet and checksum matched'
    elif component == 'echomuse':
        if not ha_host or not re.fullmatch(r'[A-Za-z0-9_.-]+', ha_host):
            raise ValueError('Pass --ha-host with the configured SSH hostname for Home Assistant')
        remote = '/addons/echomuse_henry_live'
        staged = f'/addons/.jarvis-echomuse-{build_id}'
        remote_backup = f'{remote}.jarvis-backup-{build_id}'
        subprocess.run(['ssh', ha_host, f'test -d {remote} && '
                        f'test ! -e {shlex.quote(staged)} && '
                        f'test ! -e {shlex.quote(remote_backup)} && '
                        'ha apps info local_echomuse_henry_live'], check=True)
        subprocess.run(['ssh', ha_host, f'mkdir -m 700 {shlex.quote(staged)}'], check=True)
        subprocess.run(['scp', '-r', str(source) + '/.', f'{ha_host}:{staged}/'], check=True)
        verify_ha_files(ha_host, staged, manifest['source_files'])
        print(f'Home Assistant source backup: {ha_host}:{remote_backup}', flush=True)
        subprocess.run(['ssh', ha_host, f'cp -a {remote} {shlex.quote(remote_backup)} && '
                        f'cp -a {shlex.quote(staged)}/. {remote}/'], check=True)
        verify_ha_files(ha_host, remote, manifest['source_files'])
        subprocess.run(['ssh', ha_host,
                        'ha apps rebuild --force local_echomuse_henry_live && '
                        'ha apps info local_echomuse_henry_live'], check=True)
        backup = Path(remote_backup)
        # The controller and pairing data stay on HA. The local receipt is a
        # deployment claim; verify physical wake/audio separately.
        installed = []
        verification = 'Home Assistant source hashes matched before rebuild; physical audio not checked'
    receipt = {'component': component, 'build_id': build_id,
               'installed_at': datetime.now(timezone.utc).isoformat(),
               'source_commit': manifest['source_commit'], 'source_dirty': manifest['source_dirty'],
               'source_sha256': manifest['source_sha256'], 'output_sha256': manifest['output_sha256'],
               'backup': str(backup) if backup else None, 'device': device,
               'ha_host': ha_host,
               'verification': verification,
               'files': installed_hashes(installed)}
    write_marker(component, receipt)
    write_json(STORE / 'live' / component / 'current.json', receipt)
    return receipt


def rollback(component: str, *, device: str | None = None, ha_host: str | None = None) -> dict:
    current_path = STORE / 'live' / component / 'current.json'
    if not current_path.exists():
        raise ValueError('No managed deployment receipt to roll back')
    current = json.loads(current_path.read_text())
    backup = Path(current.get('backup') or '')
    if not current.get('backup'):
        raise ValueError('This deployment has no previous installation backup')
    if component == 'family-publisher' and (backup / 'first-install').exists():
        label = 'com.jarvis.family-calendar-publisher'
        if launch_loaded(label):
            raise ValueError(f'{label} is loaded. Boot it out before rollback')
        runtime = Path.home() / 'Library/Application Support/Jarvis/Publishers'
        plist = Path.home() / 'Library/LaunchAgents' / f'{label}.plist'
        shutil.rmtree(runtime)
        plist.unlink()
        receipt = {'component': component, 'state': 'rolled-back-untracked',
                   'rolled_back_at': datetime.now(timezone.utc).isoformat(),
                   'rolled_back_from': current.get('build_id'), 'files': {}}
        write_json(current_path, receipt)
        return receipt
    if component == 'echomuse':
        host = ha_host or current.get('ha_host')
        if host != current.get('ha_host') or not re.fullmatch(r'[A-Za-z0-9_.-]+', host or ''):
            raise ValueError('Use the same Home Assistant SSH host as the deployment receipt')
        remote = '/addons/echomuse_henry_live'
        subprocess.run(['ssh', host, f'test -d {shlex.quote(str(backup))}'], check=True)
        subprocess.run(['ssh', host, f'cp -a {shlex.quote(str(backup))}/. {remote}/ && '
                        'ha apps rebuild --force local_echomuse_henry_live && '
                        'ha apps info local_echomuse_henry_live'], check=True)
    elif component == 'android-apk':
        serial = device or current.get('device')
        if serial != current.get('device') or not (backup / 'previous.apk').is_file():
            raise ValueError('Original tablet APK or matching device is unavailable')
        subprocess.run(['adb', '-s', serial, 'install', '-r', str(backup / 'previous.apk')], check=True)
    else:
        paths = {
            'website': [RUNTIME / RUNTIME_WEB],
            'bridge': [RUNTIME / 'Bridge', Path.home() / 'Library/LaunchAgents/com.ai.openclaw.jarvis-voice-bridge.plist'],
            'family-publisher': [Path.home() / 'Library/Application Support/Jarvis/Publishers',
                                 Path.home() / 'Library/LaunchAgents/com.jarvis.family-calendar-publisher.plist'],
            'echo-adapter': [RUNTIME / 'EchoRuntime', Path.home() / 'Library/LaunchAgents/com.ai.openclaw.jarvis-echo-adapter.plist'],
            'owner-relay': [RUNTIME / 'OwnerRelayRuntime', Path.home() / 'Library/LaunchAgents/com.ai.openclaw.jarvis-echo-owner-relay.plist'],
            'tablet-proxy': [RUNTIME / 'TabletRuntime/proxy.py', Path.home() / 'Library/LaunchAgents/com.ai.openclaw.jarvis-tablet.plist'],
        }[component]
        label = {'bridge': 'com.ai.openclaw.jarvis-voice-bridge',
                 'family-publisher': 'com.jarvis.family-calendar-publisher',
                 'echo-adapter': 'com.ai.openclaw.jarvis-echo-adapter',
                 'owner-relay': 'com.ai.openclaw.jarvis-echo-owner-relay',
                 'tablet-proxy': 'com.ai.openclaw.jarvis-tablet'}.get(component)
        if label and launch_loaded(label):
            raise ValueError(f'{label} is loaded. Close active work and boot it out before rollback')
        restore_paths(backup, paths)
        if label:
            plist = paths[-1]
            subprocess.run(['launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)], check=True)
    previous = backup / 'previous.json'
    receipt = json.loads(previous.read_text()) if previous.is_file() else {
        'component': component, 'state': 'rolled-back-untracked', 'files': {}}
    receipt['rolled_back_at'] = datetime.now(timezone.utc).isoformat()
    receipt['rolled_back_from'] = current.get('build_id')
    write_marker(component, receipt)
    write_json(current_path, receipt)
    return receipt


def status() -> list[dict]:
    observed = {'website': RUNTIME / RUNTIME_WEB, 'bridge': RUNTIME / 'Bridge',
                'family-publisher': Path.home() / 'Library/Application Support/Jarvis/Publishers/publish_tablets_calendar.py',
                'echo-adapter': RUNTIME / 'EchoRuntime/adapter.py',
                'owner-relay': RUNTIME / 'OwnerRelayRuntime/owner_relay.py',
                'tablet-proxy': RUNTIME / 'TabletRuntime/proxy.py'}
    rows = []
    for component in COMPONENTS:
        row = {'component': component}
        for target in ('test', 'live'):
            record = STORE / target / component / 'current.json'
            if record.exists():
                value = json.loads(record.read_text())
                if target == 'test':
                    value['offline_passed'] = (STORE / 'test-results' / component /
                                               f"{value['build_id']}.json").exists()
                if target == 'live' and value.get('files'):
                    value['drifted_files'] = [name for name, expected in value['files'].items()
                                               if not Path(name).is_file() or sha256(Path(name)) != expected]
                if target == 'live' and runtime_marker(component):
                    marker = runtime_marker(component)
                    try:
                        value['marker_matches'] = (marker.is_file() and
                                                   json.loads(marker.read_text()).get('build_id') == value.get('build_id'))
                    except (OSError, ValueError):
                        value['marker_matches'] = False
                row[target] = value
            else:
                path = observed.get(component) if target == 'live' else None
                row[target] = ({'state': 'untracked', 'path': str(path)}
                               if path and path.exists() else None)
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('list')
    sub.add_parser('status')
    for action in ('build', 'stage', 'verify', 'test', 'deploy-live', 'preview', 'rollback'):
        command = sub.add_parser(action)
        command.add_argument('component', choices=COMPONENTS)
        if action not in ('build', 'rollback'):
            command.add_argument('build_id')
        if action == 'preview':
            command.add_argument('--website-build')
            command.add_argument('--port', type=int, default=18965)
        if action == 'test':
            command.add_argument('--docker-host')
        if action == 'deploy-live':
            command.add_argument('--device')
            command.add_argument('--ha-host')
        if action == 'rollback':
            command.add_argument('--device')
            command.add_argument('--ha-host')
    args = parser.parse_args()
    try:
        if args.action == 'list':
            print('\n'.join(COMPONENTS))
        elif args.action == 'status':
            print(json.dumps(status(), indent=2))
        elif args.action == 'build':
            print(build(args.component))
        elif args.action == 'stage':
            print(stage(args.component, args.build_id))
        elif args.action == 'test':
            test_build(args.component, args.build_id, docker_host=args.docker_host)
            print(f'Passed offline artifact checks: {args.component} {args.build_id}')
        elif args.action == 'deploy-live':
            print(json.dumps(deploy_live(args.component, args.build_id,
                                         device=args.device, ha_host=args.ha_host), indent=2))
        elif args.action == 'rollback':
            print(json.dumps(rollback(args.component, device=args.device,
                                      ha_host=args.ha_host), indent=2))
        elif args.action == 'preview':
            preview(args.component, args.build_id,
                    website_build=args.website_build, port=args.port)
        else:
            location, manifest = load_build(args.component, args.build_id)
            print(json.dumps({'path': str(location), 'source_sha256': manifest['source_sha256'],
                              'output_sha256': manifest['output_sha256']}, indent=2))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'{error}\n')
