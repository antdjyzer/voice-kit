"""Verify source readers reach both private runtime snapshot layouts."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import owner_service
import service


class ReaderDeploymentTests(unittest.TestCase):
    def test_echo_snapshot_contains_calendar_and_student_readers(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(service, 'RUNTIME', Path(temporary)), \
             patch.object(service, 'DOMAIN', 'gui/test'), \
             patch.object(service.subprocess, 'run', return_value=Mock(returncode=1)), \
             patch.object(sys, 'argv', ['service.py', 'deploy']):
            service.main()
            runtime = Path(temporary)
            manifest = json.loads((runtime / 'manifest.json').read_text())
            for relative in ('calendar_today.py', 'voice/family.py', 'voice/query_schema.py',
                             'voice/prompts/tools/family.md', 'voice/prompts/tools/family-live.md',
                             'readers/calendar/icloud-caldav.py',
                             'readers/calendar/requirements.lock',
                             'readers/student/today-summary.py', 'readers/student/ttrs_stats.py',
                             'readers/student/words.ts'):
                self.assertTrue((runtime / relative).is_file(), relative)
                self.assertIn(relative, manifest)
            self.assertFalse((runtime / 'readers/student/__pycache__').exists())

    def test_owner_snapshot_contains_student_readers(self):
        with tempfile.TemporaryDirectory() as temporary, \
             patch.object(owner_service, 'RUNTIME', Path(temporary)), \
             patch.object(owner_service, 'DOMAIN', 'gui/test'), \
             patch.object(owner_service.subprocess, 'run', return_value=Mock(returncode=1)), \
             patch.object(sys, 'argv', ['owner_service.py', 'deploy']):
            owner_service.main()
            runtime = Path(temporary)
            manifest = json.loads((runtime / 'manifest.json').read_text())
            for relative in ('readers/student/today-summary.py', 'readers/student/ttrs_stats.py',
                             'readers/student/words.ts'):
                self.assertTrue((runtime / relative).is_file(), relative)
                self.assertIn(relative, manifest)
