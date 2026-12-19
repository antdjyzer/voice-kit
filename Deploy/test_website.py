from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from Deploy.website import activate, install


class WebsiteTests(unittest.TestCase):
    def test_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            slot = Path(directory).resolve()
            a, b = (slot / (letter * 40) for letter in 'ab')
            a.mkdir()
            b.mkdir()
            for release in (a, b, b):
                activate(slot, release)
            activate(slot, None)
            self.assertEqual((slot / 'current').resolve(), a)
            self.assertEqual((slot / 'previous').resolve(), b)

    def test_isolated_slots_and_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
            install('feature/example', sha, root)
            self.assertFalse((root / 'production').exists())
            install('main', sha, root)
            for slot in ('production', 'staging'):
                link = root / slot / 'current'
                self.assertEqual(link.resolve(), root / slot / sha)
                self.assertTrue((link / 'Bridge/demo.py').exists())
                self.assertEqual({'public/index.html', 'public/app.js', 'public/manifest.webmanifest'},
                                 {str(p.relative_to(link / 'Website'))
                                  for p in (link / 'Website').rglob('*') if p.is_file()})
                self.assertFalse((link / '.git').exists())
            with self.assertRaises(ValueError):
                install('main', 'f' * 40, root)
            with patch('Deploy.website.subprocess.check_output', return_value=sha), patch(
                    'Deploy.website.subprocess.run', side_effect=RuntimeError):
                with self.assertRaises(RuntimeError):
                    install('main', sha, root)
            self.assertEqual(link.resolve(), root / 'staging' / sha)
            self.assertEqual((root / 'production/current').resolve(), root / 'production' / sha)
