"""Exercise the raw Mac installer against a disposable checkout and HOME."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from Deploy import manager


# zsh functions also shadow commands invoked by absolute path.
STUBS = """
function /usr/bin/security /opt/homebrew/bin/uv /usr/bin/python3 launchctl {
  print -r -- "$0" >> "$HOME/services.log"
}
function /sbin/route { echo 'interface: en0' }
function /usr/sbin/ipconfig { echo '127.0.0.1' }
"""


@unittest.skipUnless(shutil.which('zsh'), 'Bridge installer requires zsh')
class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.repo = self.home / 'source checkout'
        self.script = self.repo / 'Bridge/install-bridge.sh'
        self.script.parent.mkdir(parents=True)
        self.script.write_text(STUBS + (manager.REPO / 'Bridge/install-bridge.sh').read_text())
        self.public = self.repo / 'Website/public'
        self.web = self.home / 'Library/Application Support/Jarvis/Bridge/web'
        self.assets = ('index.html', 'app.js', 'manifest.webmanifest')

    def install(self, *args, check=True):
        return subprocess.run(['zsh', '-f', self.script, *args], cwd=self.home,
                              env={'HOME': str(self.home), 'PATH': '/bin:/usr/bin'},
                              check=check, capture_output=True, text=True)

    def test_full_and_bridge_only(self):
        for path in manager.source_files('bridge'):
            target = self.repo / path.relative_to(manager.REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch()
        self.public.mkdir(parents=True)
        for asset in self.assets:
            shutil.copyfile(manager.REPO / 'Website/public' / asset, self.public / asset)
        (self.public / 'private.txt').write_text('do not install')
        self.install()
        self.assertEqual(set(self.assets), {p.name for p in self.web.iterdir()})
        for asset in self.assets:
            self.assertEqual((self.public / asset).read_bytes(), (self.web / asset).read_bytes())

        shutil.rmtree(self.repo / 'Website')
        (self.web / 'index.html').write_text('independent website')
        self.install('--bridge-only')
        self.assertEqual('independent website', (self.web / 'index.html').read_text())

    def test_web_only_requires_complete_assets_and_preserves_label_and_service(self):
        self.web.mkdir(parents=True)
        (self.web / 'build.json').write_text('managed label')
        (self.web / 'index.html').write_text('old page')
        self.public.mkdir(parents=True)
        (self.public / 'index.html').write_text('new page')
        self.assertNotEqual(0, self.install('--web-only', check=False).returncode)
        self.assertEqual('old page', (self.web / 'index.html').read_text())

        for asset in self.assets:
            (self.public / asset).write_text(asset)
        self.install('--web-only')
        for asset in self.assets:
            self.assertEqual(asset, (self.web / asset).read_text())
        self.assertEqual('managed label', (self.web / 'build.json').read_text())
        self.assertFalse((self.home / 'services.log').exists())

    def test_external_asset_directory_is_rejected(self):
        external = self.home / 'external'
        external.mkdir()
        for asset in self.assets:
            (external / asset).write_text('private')
        self.public.parent.mkdir()
        self.public.symlink_to(external, target_is_directory=True)
        self.web.mkdir(parents=True)
        self.assertNotEqual(0, self.install('--web-only', check=False).returncode)
        self.assertEqual([], list(self.web.iterdir()))
