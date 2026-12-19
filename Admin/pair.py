"""Issue a credential for one configured device, outside the web editor."""
import argparse
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

from Shared.voice import read_policy
from Shared.voice.access import Access, DATA


def private_write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as f:
        f.write(contents)
    os.replace(f.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('device')
    parser.add_argument('--revoke', action='store_true')
    args = parser.parse_args()
    policy = read_policy()
    device = policy['devices'].get(args.device)
    if not device:
        parser.error('Choose a registered device ID.')
    env = device['environment']
    access = Access(DATA, env, policy)
    if args.revoke:
        access.revoke(args.device)
        print('Credential revoked for future connections.')
        return
    root = DATA.parent
    if device['interface'] == 'browser':
        if env == 'staging':
            staging = root / 'Staging'
            commit = json.loads((staging / 'current.json').read_text())['commit']
            bridge = staging / 'releases' / commit / 'source/Bridge'
            url = 'https://staging.jarvisvoice.example.invalid/'
        else:
            bridge = root / 'Bridge'
            url = (bridge / 'public-url').read_text().strip().rstrip('/') + '/'
        if not url.startswith('https://') or not bridge.is_dir():
            parser.error('A deployed HTTPS website is required.')
        code = secrets.token_hex(16)
        private_write(bridge / 'web-pairing.json', json.dumps({
            'device': args.device, 'profile': device['profile'],
            'code': code, 'expires': time.time()+900}))
        print(url + '#pair=' + code)
    else:
        target = DATA / env / (args.device + '.token')
        if device['interface'] == 'android' and env == 'live' and args.device == 'sample-tablet':
            target = root / 'Tablet/jarvis-upstream.token'
        private_write(target, access.issue(args.device))
        print('Private token file:', target)


if __name__ == '__main__':
    main()
