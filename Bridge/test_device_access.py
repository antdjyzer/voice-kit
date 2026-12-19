"""Exercise the actual credential boundary with a temporary database."""
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import jarvis_voice_bridge as bridge
from voice.access import Access


class DeviceAccessTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = bridge.BridgeState('legacy', self.root/'audit')
        self.access = self.state.access
        self.access.policy['profiles'] = {'owner':['ask_henry','family_calendar'],
                                          'household':['family_calendar'], 'guest':['family_calendar']}
        for profile in self.access.policy['profiles']:
            self.access.policy['devices'][profile] = dict(name='Test', room='Kitchen',
                profile=profile, environment='live', interface='browser')

    def test_bound_token_rejects_other_transport_environment_and_changed_profile(self):
        token = self.access.issue('household')
        self.assertFalse(self.access.identify(token,'website').owner)
        self.assertIsNone(self.access.identify(token,'echo'))
        self.assertIsNone(Access(self.root/'access','staging').identify(token,'website'))
        self.access.policy['devices']['household']['profile'] = 'owner'
        self.assertIsNone(self.access.identify(token,'website'))
        new = self.access.issue('household')
        self.assertTrue(self.access.identify(new,'website').owner)
        self.assertIsNone(self.access.identify(token,'website'))
        self.access.revoke('household')
        self.assertIsNone(self.access.identify(new,'website'))

    def test_pairing_is_single_use_and_scope_bound(self):
        path = self.root/'pair.json'
        with patch.object(bridge, 'PAIRING_PATH', path):
            path.write_text(json.dumps(dict(code='pair',expires=time.time()+5,
                                            device='owner',profile='owner')))
            token = self.state.exchange_pairing_code('pair')
            self.assertNotEqual(token,'legacy')
            self.assertTrue(self.access.identify(token,'website').owner)
            self.assertIsNone(self.state.exchange_pairing_code('pair'))
            self.assertFalse(self.access.identify('legacy','website','legacy').owner)

    def test_forged_browser_id_cannot_admit_read_or_acknowledge_owner_jobs(self):
        handler = object.__new__(bridge.Handler)
        handler.server = type('Server', (), {'state':self.state})()
        body = json.dumps(dict(client_id='live-owner-owner', profile='owner',
                               latest='Private request', request_ids=['private'])).encode()
        replies = []
        handler._json = lambda status, payload: replies.append((status,payload))
        for token in ['legacy',self.access.issue('guest'),self.access.issue('household')]:
            handler.headers = {'Authorization':'Bearer ' + token, 'Content-Length':str(len(body))}
            for path in ['/delegate','/api/results/ack']:
                handler.path = path
                handler.rfile = io.BytesIO(body)
                handler.do_POST()
                self.assertEqual(replies[-1][0],403)
            handler.path = '/api/results?client_id=live-owner-owner&request_id=private'
            with patch.object(bridge.voice_jobs, 'lookup') as lookup:
                handler.do_GET()
                self.assertEqual(replies[-1],(200,{'ok':True,'results':[]}))
                lookup.assert_not_called()
            config = self.access.session(handler.who, 'website')
            self.assertNotIn('henry', config)
            self.assertEqual([t['name'] for t in config['responses']['tools']], ['family_calendar'])
