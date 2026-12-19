"""Browser HTTP -> shared queue -> owner result -> passive lookup, no live services."""
import asyncio
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen

from durable_jobs import Ledger
import owner_relay
import relay

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'Bridge'))
import jarvis_voice_bridge as bridge


class VoiceReceipts(unittest.TestCase):
    def test_correction_only_retires_unsent_generic_request(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory)/'jobs.sqlite')
            self.addCleanup(ledger.db.close)
            ledger.begin('first','Create a shopping list for Monday',session_id='one')
            ledger.begin('other','Ask Helper a question',session_id='two')
            ledger.begin('corrected','Sorry, I meant Tuesday',session_id='one')
            self.assertEqual(ledger.get('first')['delivery'],'quarantined')
            self.assertEqual(ledger.get('other')['status'],'queued')
            ledger.update('corrected',status='waiting',worker='Henry')
            ledger.begin('later','Correction: Wednesday',session_id='one')
            self.assertEqual(ledger.get('corrected')['status'],'waiting')

    def test_web_generic_admission_duplicate_poll_and_ack(self):
        with tempfile.TemporaryDirectory() as directory:
            db_path = Path(directory)/'jobs.sqlite'
            ledger = Ledger(db_path)
            self.addCleanup(ledger.db.close)
            server = bridge.ThreadingHTTPServer(('127.0.0.1',0),bridge.Handler)
            server.state = bridge.BridgeState('test',Path(directory)/'audit')
            server.state.access.policy['profiles']['owner'] = ['ask_henry']
            server.state.access.policy['devices']['test'] = dict(name='Test', profile='owner',
                environment='live', interface='browser', room='Office')
            token = server.state.access.issue('test')
            thread = threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            def call(path, body=None):
                req = Request('http://127.0.0.1:%s%s' % (server.server_port,path),
                              data=json.dumps(body).encode() if body else None,
                              headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
                with urlopen(req) as response:
                    return json.load(response)
            with patch.object(bridge.light_commands,'DB',db_path):
                for agent in ('Home Agent','Example','Helper','Henry'):
                    body = dict(client_id='test',voice_session_id='session',latest='What does '+agent+' report?',
                                delegation_id=agent,async_result=True)
                    identity = call('/delegate',body)['request_id']
                    url = '/api/results?client_id=test&request_id='+identity
                    self.assertTrue(call(url)['pending'])
                    self.assertEqual(call('/delegate',body)['request_id'],identity)
                    ledger.finish(identity,'completed','Verified fixture for '+agent)
                    self.assertEqual(call(url)['reply'],'Verified fixture for '+agent)
                    self.assertFalse(call(url)['pending'])
                    call('/api/results/ack',dict(client_id='test',request_ids=[identity]))
                self.assertEqual(call('/api/results?client_id=test')['results'],[])
                self.assertEqual(len(ledger.rows()),4)
                self.assertFalse(ledger.rows("device_id='office'"))
