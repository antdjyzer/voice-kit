"""Install a tested, self-contained website checkout without starting a live session."""
import argparse
import os
import sys
import fcntl
from pathlib import Path
import re
import subprocess
import tempfile

from .components import WEBSITE_ASSETS, WEBSITE_PUBLIC

ROOT = Path.home() / 'Library/Application Support/VoiceKit'


def activate(slot, dest):
    with (slot / '.lock').open('a') as lock, tempfile.TemporaryDirectory(dir=slot) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = slot / 'current'
        if dest is None:
            dest = (slot / 'previous').resolve(strict=True)
        if dest.parent != slot or not re.fullmatch('[0-9a-f]{40}', dest.name) or not dest.is_dir():
            raise ValueError('Invalid release')
        if current.is_symlink():
            old = current.resolve(strict=True)
            if old == dest:
                return
            previous = Path(tmp) / 'previous'
            previous.symlink_to(old)
            previous.replace(slot / 'previous')
        link = Path(tmp) / 'current'
        link.symlink_to(dest)
        link.replace(current)


def install(branch, sha, root=ROOT):
    if not branch or not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('A branch and full commit are required')
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if head != sha:
        raise ValueError('Unexpected checkout')
    slot = root.resolve() / ('production' if branch == 'main' else 'staging')
    slot.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=slot) as temp:
        archive = Path(temp) / 'source.tar'
        subprocess.run(['git', 'archive', '--output', archive, sha,
                        'Bridge', 'Shared', 'Admin', 'Jarvis Admin.command',
                        *(f'{WEBSITE_PUBLIC}/{name}' for name in WEBSITE_ASSETS)], check=True)
        release = Path(temp) / 'release'
        release.mkdir()
        subprocess.run(['tar', '-xf', archive, '-C', release], check=True)
        for name in WEBSITE_ASSETS:
            asset = release / WEBSITE_PUBLIC / name
            if asset.is_symlink() or not asset.is_file():
                raise ValueError(f'Missing or invalid website asset: {name}')
        subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover',
                        '-s', 'Bridge', '-p', 'test_demo.py', '-q'], cwd=release, check=True)
        dest = slot / sha
        if not dest.exists():
            release.rename(dest)
        activate(slot, dest)
    print(f'Installed {slot.name} revision {sha}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['install', 'status', 'run', 'rollback'])
    parser.add_argument('environment', choices=['staging', 'production'])
    args = parser.parse_args()
    slot = ROOT.resolve() / args.environment
    if args.action == 'install':
        branch = os.environ['BRANCH']
        if (branch == 'main') != (args.environment == 'production'):
            parser.error('Only main deploys to production. All other branches use staging.')
        install(branch, os.environ['COMMIT'])
    else:
        if args.action == 'rollback':
            if not (slot / 'previous').is_symlink():
                parser.error('No previous release')
            activate(slot, None)
        if not (slot / 'current').is_dir():
            parser.error('No installed release')
        release = (slot / 'current').resolve(strict=True)
        print(args.environment, release.name, flush=True)
        if args.action == 'run':
            os.chdir(release)
            os.execv(sys.executable, [sys.executable, '-B', 'Bridge/demo.py'])
