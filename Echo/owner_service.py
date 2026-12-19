#!/usr/bin/env python3
"""Install/update the separately authorized private Office owner voice ingress."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent
RUNTIME = Path.home()/'Library/Application Support/Jarvis/OwnerRelayRuntime'
STATE = Path.home()/'Library/Application Support/Jarvis/Echo'
LABEL = 'com.ai.openclaw.jarvis-echo-owner-relay'
PLIST = Path.home()/'Library/LaunchAgents'/f'{LABEL}.plist'
DOMAIN = f'gui/{os.getuid()}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('deploy','install','status'))
    args = parser.parse_args()
    if args.action == 'deploy':
        if subprocess.run(['launchctl','print',f'{DOMAIN}/{LABEL}'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode == 0:
            raise SystemExit('Unload the owner relay before replacing its runtime snapshot')
        RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
        manifest = {}
        for name in ('relay.py','completion_recovery.py','freshness.py','owner_relay.py','owner_gateway.mjs'):
            target = RUNTIME/name
            shutil.copyfile(ROOT/name, target); target.chmod(0o600)
            manifest[name] = hashlib.sha256(target.read_bytes()).hexdigest()
        template = Path('voice/prompts/tools/henry.md')
        target = RUNTIME / template
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(ROOT.parent / 'Shared' / template, target)
        target.chmod(0o600)
        manifest[str(template)] = hashlib.sha256(target.read_bytes()).hexdigest()
        for source in (ROOT.parent/'Shared/readers/student').iterdir():
            if not source.is_file():
                continue
            target = RUNTIME/'readers/student'/source.name
            target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
            shutil.copyfile(source,target); target.chmod(0o600)
            manifest[str(target.relative_to(RUNTIME))] = hashlib.sha256(target.read_bytes()).hexdigest()
        (RUNTIME/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        (RUNTIME/'manifest.json').chmod(0o600)
        print('Owner voice runtime deployed; no credentials copied.')
    elif args.action == 'install':
        if PLIST.exists(): raise SystemExit('Existing owner relay plist retained; inspect before replacing')
        if not (RUNTIME/'owner_relay.py').exists(): raise SystemExit('Deploy runtime first')
        definition = {'Label':LABEL,'ProgramArguments':['/opt/homebrew/bin/python3',str(RUNTIME/'owner_relay.py')],
            'WorkingDirectory':str(RUNTIME),'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':10,
            'ExitTimeOut':35,'ProcessType':'Background','Umask':0o077,
            'StandardOutPath':str(STATE/'owner-relay.log'), 'StandardErrorPath':str(STATE/'owner-relay-error.log'),
            'EnvironmentVariables':{'PATH':'/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'}}
        PLIST.parent.mkdir(exist_ok=True)
        with PLIST.open('xb') as stream:
            os.fchmod(stream.fileno(),0o600); plistlib.dump(definition,stream)
        subprocess.run(['launchctl','bootstrap',DOMAIN,str(PLIST)],check=True)
        print('Installed owner voice relay; starts at login.')
    else:
        subprocess.run(['launchctl','print',f'{DOMAIN}/{LABEL}'],check=True)


if __name__ == '__main__': main()
