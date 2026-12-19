"""Install a tested editor snapshot for a private draft checkout on the Mac."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile

from .network import SITES

SOURCE = Path(__file__).resolve().parents[1]
HOME = Path.home()
BASE = HOME / 'Library/Application Support/Jarvis/Admin'


def install(site, checkout):
    voice = checkout / 'Shared/voice'
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=checkout, text=True).strip()
    if subprocess.check_output(['git', 'status', '--porcelain', '--', 'Shared/voice/*.py'], cwd=checkout):
        raise ValueError('Use a clean voice compiler')
    label = 'com.jarvis.admin.' + site
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    release = BASE / site / stamp
    release.mkdir(parents=True)
    (release/'Admin').mkdir()
    for name in ('app.js', 'index.html', 'style.css', 'network.py', 'server.py', 'test_server.py'):
        shutil.copy2(SOURCE/'Admin'/name, release/'Admin'/name)
    compiler = release/'Shared/voice'
    compiler.mkdir(parents=True)
    for name in ('__init__.py', 'query_schema.py'):
        if (voice/name).is_file():
            shutil.copy2(voice/name, compiler/name)
    subprocess.run(['node', '--check', 'Admin/app.js'], cwd=release, check=True)
    with tempfile.TemporaryDirectory() as temp:
        test = Path(temp)/'test'
        shutil.copytree(release, test)
        shutil.copytree(voice, test/'Shared/voice', dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns('*.py', '__pycache__'))
        subprocess.run([sys.executable, '-m', 'unittest', 'Admin.test_server', '-q'], cwd=test, check=True)
    (release/'receipt.json').write_text(json.dumps(dict(
        environment=site, draft=str(checkout), base=sha, installed=stamp,
        editor=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=SOURCE, text=True).strip(),
    ), indent=2))
    plist = HOME / 'Library/LaunchAgents' / (label + '.plist')
    domain = f'gui/{os.getuid()}'
    spec = dict(Label=label, WorkingDirectory=str(release), KeepAlive=True, RunAtLoad=True,
                ProgramArguments=[sys.executable, '-s', '-m', 'Admin.network', site, str(voice), sha],
                StandardErrorPath=str(release/'errors.log'), StandardOutPath=str(release/'output.log'))
    if plist.exists():
        shutil.copy2(plist, release/'previous.plist')
        subprocess.run(['launchctl', 'bootout', domain + '/' + label], check=True)
    plist.write_bytes(plistlib.dumps(spec))
    subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], check=True)
    print(site, sha[:7], release)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('site', choices=SITES)
    parser.add_argument('checkout', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    install(args.site, args.checkout.resolve())
