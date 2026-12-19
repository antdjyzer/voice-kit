"""Fast answers use the same durable delivery and dedup as slow delegations."""
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import AsyncMock, patch
from adapter import Adapter
from fast_tools.core import Store,Tools,Policy

class FastIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_fast_read_is_completed_once_without_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch('adapter.build_fast_tools',return_value=None):
                app=Adapter(Namespace(state=Path(tmp)))
            try:
                app.fast_tools=Tools(Store(Path(tmp)/'cache'),Policy(frozenset(['clock'])))
                conn=Namespace(who=Namespace(owner=True),session_id='test-session',emit=AsyncMock())
                await app.delegate(conn,'d1',"What's the time?",'')
                await app.delegate(conn,'d1',"What's the time?",'')
                rows=app.ledger.rows()
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['status'],'completed')
                self.assertEqual(rows[0]['delivery'],'pending')
                self.assertIsNone(rows[0]['worker'])
                self.assertIn('clock.get',rows[0]['reply'])
                conn.emit.assert_not_called()
            finally:
                app.ledger.db.close();app.audit.file.close()
