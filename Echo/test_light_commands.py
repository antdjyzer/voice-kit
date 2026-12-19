import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import light_commands as commands
import light_executor


class LightingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'jobs.sqlite'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        commands.schema(self.db)
        self.device = {'state':'off','attributes':{}}
        self.writes = []

    def admit(self, key, text, session='tablet'):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            return commands.admit(self.db, key, session, text)

    def io(self, path, payload=None):
        if payload is not None:
            self.writes.append(payload)
            self.device['state'] = path.rsplit('_',1)[1]
            if 'brightness_pct' in payload:
                self.device['attributes']['brightness'] = round(payload['brightness_pct'] * 2.55)
        return self.device

    def tick(self):
        light_executor.tick(self.path, lambda:self.io)

    def test_supersession_deduplication_and_result_only_recovery(self):
        self.assertTrue(self.admit('dim','Hey, can you dim the lights in my office to 10 percent, please'))
        self.tick()
        self.assertTrue(self.admit('up','Can you turn them up, please'))
        self.assertTrue(self.admit('off','Sorry, I meant turn them off'))
        self.tick()
        self.assertTrue(self.admit('up','Can you turn them up, please'))
        self.tick()
        self.assertEqual(len(self.writes),2)
        self.assertEqual(commands.result(self.path,'up')['status'],'superseded')
        for _ in range(3):
            receipt = commands.result(self.path,'off')
            self.assertEqual(receipt['id'],'off')
            self.assertEqual(receipt['evidence']['state'],'off')
        self.assertEqual(len(self.writes),2)

    def test_correction_after_claim_and_cross_client_order(self):
        self.admit('original','Turn on office lights')
        def during(path,payload=None):
            if payload:
                self.admit('other','Set office lights to 50%', 'web')
                self.admit('correction','Actually turn them off')
            return self.io(path,payload)
        light_executor.tick(self.path,lambda:during)
        self.tick()
        self.tick()
        self.assertEqual([p.get('brightness_pct') for p in self.writes],[None,50,None])
        self.assertEqual(self.device['state'],'off')

    def test_active_claim_never_reposted(self):
        self.admit('x','Set office lights to 10%')
        self.db.execute("UPDATE light_commands SET status='executing'")
        self.db.commit()
        self.tick()
        self.assertEqual(self.writes,[])
        self.assertEqual(commands.result(self.path,'x')['status'],'executing')

    def test_no_cross_conversation_or_unrelated_pronoun(self):
        self.admit('a','Turn on office lights')
        self.assertTrue(self.admit('b','Turn them off','web'))
        self.assertEqual(commands.result(self.path,'b')['status'],'clarify')
        self.assertFalse(self.admit('c','What about the bedroom fan?'))
        self.assertTrue(self.admit('d','Turn it off'))
        self.assertEqual(commands.result(self.path,'d')['status'],'clarify')
        self.assertFalse(self.admit('e',"Don't turn on the kitchen lights"))

    def test_wrong_brightness_not_success(self):
        self.admit('x','Dim office lights to 10%')
        self.device = {'state':'on','attributes':{'brightness':255}}
        with patch('light_executor.time.sleep'):
            light_executor.tick(self.path, lambda: lambda *args:self.device)
        self.assertEqual(commands.result(self.path,'x')['status'],'unverified')
