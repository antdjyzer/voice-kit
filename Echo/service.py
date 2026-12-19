#!/usr/bin/env python3
"""Install the Office Echo adapter as a private per-user launchd service.

No credentials are copied into launchd. The existing login Keychain is consulted
only when a fresh wake starts a cloud session. FileVault/login remains required.
"""
import argparse
import json
import os
import hashlib
import shutil
from pathlib import Path
import plistlib
import subprocess
import urllib.request

ROOT = Path(__file__).resolve().parent
LABEL = 'com.ai.openclaw.jarvis-echo-adapter'
PLIST = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
STATE = Path.home() / 'Library/Application Support/Jarvis/Echo'
RUNTIME = Path.home() / 'Library/Application Support/Jarvis/EchoRuntime'
DOMAIN = f'gui/{os.getuid()}'


def definition(host, delegation_mode='responses'):
    return {
        'Label': LABEL,
        'ProgramArguments': [str(RUNTIME / '.venv/bin/python'), str(RUNTIME / 'service_runner.py'),
                             '--host', host, '--port', '18867', '--state', str(STATE),
                             '--delegation-mode', delegation_mode],
        'WorkingDirectory': str(RUNTIME),
        'RunAtLoad': True,
        'KeepAlive': True,
        'ThrottleInterval': 10,
        'ExitTimeOut': 240,
        'ProcessType': 'Background',
        'Umask': 0o077,
        # Runner rotates its own startup diagnostics before redirecting output.
        'StandardOutPath': '/dev/null',
        'StandardErrorPath': '/dev/null',
    }


def health(host):
    with urllib.request.urlopen(f'http://{host}:18867/health', timeout=3) as response:
        return json.load(response)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=['deploy', 'install', 'uninstall', 'status'])
    p.add_argument('--host', default='192.0.2.80')
    p.add_argument('--delegation-mode', choices=('responses',), default='responses',
                   help='Install the Responses delegation voice service')
    args = p.parse_args()
    if args.action == 'deploy':
        if subprocess.run(['/bin/launchctl','print',f'{DOMAIN}/{LABEL}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
            raise SystemExit('Service is loaded. Close any active voice session, verify inactive health, then bootout before deploying a new snapshot.')
        RUNTIME.mkdir(parents=True,exist_ok=True,mode=0o700)
        manifest={}
        package=RUNTIME/'fast_tools';package.mkdir(exist_ok=True)
        for source in (ROOT.parent/'Shared/fast_tools').glob('*.py'):
            destination=package/source.name
            shutil.copyfile(source,destination);destination.chmod(0o600)
            manifest['fast_tools/'+source.name]=hashlib.sha256(destination.read_bytes()).hexdigest()
        source=ROOT.parent/'Shared/calendar_today.py';destination=RUNTIME/'calendar_today.py'
        shutil.copyfile(source,destination);destination.chmod(0o600)
        manifest['calendar_today.py']=hashlib.sha256(destination.read_bytes()).hexdigest()
        for source in (ROOT.parent/'Shared/voice').rglob('*'):
            if source.suffix not in ('.py', '.json', '.md'):continue
            relative=source.relative_to(ROOT.parent/'Shared')
            destination=RUNTIME/relative
            destination.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copyfile(source,destination);destination.chmod(0o600)
            manifest[str(relative)]=hashlib.sha256(destination.read_bytes()).hexdigest()
        for source in (ROOT.parent/'Shared/readers').rglob('*'):
            if not source.is_file() or source.suffix not in ('.py', '.ts', '.lock'):
                continue
            relative=source.relative_to(ROOT.parent/'Shared')
            destination=RUNTIME/relative
            destination.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copyfile(source,destination);destination.chmod(0o600)
            manifest[str(relative)]=hashlib.sha256(destination.read_bytes()).hexdigest()
        for name in ['voice_jobs.py','light_commands.py','light_executor.py','fast_home.py','adapter.py','durable_jobs.py','relay.py','completion_recovery.py','freshness.py','service_runner.py','requirements.txt']:
            source=(ROOT.parent/'Shared' if name=='fast_home.py' else ROOT)/name; destination=RUNTIME/name
            shutil.copyfile(source,destination);destination.chmod(0o600)
            manifest[name]=hashlib.sha256(destination.read_bytes()).hexdigest()
        subprocess.run(['/opt/homebrew/bin/uv','venv','--python','3.12.12',str(RUNTIME/'.venv')],check=True)
        subprocess.run(['/opt/homebrew/bin/uv','pip','install','--python',str(RUNTIME/'.venv/bin/python'),
                        '-r',str(RUNTIME/'requirements.txt'),'-r',str(RUNTIME/'readers/calendar/requirements.lock')],check=True)
        (RUNTIME/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        (RUNTIME/'manifest.json').chmod(0o600)
        print('Deployed private runtime snapshot; no credentials copied.')
    elif args.action == 'install':
        if not (RUNTIME / '.venv/bin/python').exists():
            raise SystemExit('Run service.py deploy first')
        if PLIST.exists():
            raise SystemExit('Service already installed; inspect before replacing it')
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        PLIST.parent.mkdir(parents=True, exist_ok=True)
        with PLIST.open('xb') as f:
            os.fchmod(f.fileno(), 0o600)
            plistlib.dump(definition(args.host, args.delegation_mode), f)
        result=subprocess.run(['/bin/launchctl', 'bootstrap', DOMAIN, str(PLIST)])
        if result.returncode:
            raise SystemExit(f'Bootstrap failed; plist retained. Inspect launchctl, then retry: launchctl bootstrap {DOMAIN} "{PLIST}"')
        print(f'Installed {LABEL}; starts at user login and recovers after exit.')
    elif args.action == 'uninstall':
        disabled = PLIST.with_suffix('.plist.disabled')
        if disabled.exists():
            raise SystemExit('Existing disabled backup retained; inspect before unloading')
        # Never interrupt an active cloud session for routine removal.
        try:
            if health(args.host).get('active'):
                raise SystemExit('Active Echo session; close it before unloading the service')
        except (OSError, ValueError):
            pass
        subprocess.run(['/bin/launchctl', 'bootout', f'{DOMAIN}/{LABEL}'], check=True)
        PLIST.rename(disabled)
        print(f'Unloaded; recoverable plist preserved at {disabled}')
    else:
        subprocess.run(['/bin/launchctl', 'print', f'{DOMAIN}/{LABEL}'], check=True)
        print(json.dumps(health(args.host)))


if __name__ == '__main__':
    main()
