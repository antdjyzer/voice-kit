import json
import unittest
from aiohttp import web, WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from proxy import TabletProxy, validate_command


class CommandTests(unittest.TestCase):
    def test_protocol_only_not_arbitrary_tools(self):
        for obj in [{'type': 'execute', 'command': 'anything'}, {'type': 'start', 'sample_rate': 48000}, {'type': 'mute', 'muted': 'false'}, {'type': 'stop', 'url': 'https://elsewhere'}, [], {'type': 'start', 'sample_rate': 16000, 'instructions': 'override'}]:
            with self.assertRaises(ValueError):
                validate_command(json.dumps(obj))
        for obj in [{'type': 'start', 'sample_rate': 16000}, {'type': 'mute', 'muted': False}, {'type': 'interrupt'}, {'type': 'stop'}]:
            self.assertEqual(validate_command(json.dumps(obj)), obj)


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.received = []
        self.connections = 0
        self.busy = False
        self.upstream_closed = False
        async def endpoint(request):
            self.assertEqual(request.headers.get('Authorization'), 'Bearer master-test')
            if self.busy:
                raise web.HTTPConflict()
            self.connections += 1
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({'type': 'hello'})
            try:
                async for msg in ws:
                    self.received.append(msg.data)
                    if msg.type == WSMsgType.TEXT:
                        await ws.send_json({'type': 'transcript', 'role': 'You', 'delta': 'test'})
                    elif msg.type == WSMsgType.BINARY:
                        await ws.send_bytes(msg.data)
            finally:
                self.upstream_closed = True
            return ws
        app = web.Application()
        app.router.add_get('/echo', endpoint)
        self.upstream = TestServer(app)
        await self.upstream.start_server()
        self.proxy = TabletProxy('tablet-test', 'master-test', str(self.upstream.make_url('/echo')))
        self.client = TestClient(TestServer(self.proxy.application()))
        await self.client.start_server()
        self.headers = {'Authorization': 'Bearer tablet-test'}

    async def asyncTearDown(self):
        await self.client.close()
        await self.upstream.close()

    async def test_bad_credentials_and_browser_origin_never_reach_adapter(self):
        for headers, status in [({}, 401), ({'Authorization': 'Bearer master-test'}, 401), ({**self.headers, 'Origin': 'https://browser'}, 403)]:
            with self.assertRaises(WSServerHandshakeError) as e:
                await self.client.ws_connect('/voice', headers=headers)
            self.assertEqual(e.exception.status, status)
        self.assertEqual(self.connections, 0)

    async def test_forwards_transcripts_pcm_and_only_explicit_start(self):
        ws = await self.client.ws_connect('/voice', headers=self.headers)
        self.assertEqual((await ws.receive_json())['type'], 'hello')
        self.assertEqual(self.received, [])
        await ws.send_json({'type': 'start', 'sample_rate': 16000})
        self.assertEqual((await ws.receive_json())['role'], 'You')
        await ws.send_bytes(b'\0\0' * 320)
        self.assertEqual((await ws.receive()).data, b'\0\0' * 320)
        await ws.close()
        self.assertEqual(self.connections, 1)

    async def test_echo_busy_is_not_preempted_or_retried(self):
        self.busy = True
        with self.assertRaises(WSServerHandshakeError) as e:
            await self.client.ws_connect('/voice', headers=self.headers)
        self.assertEqual(e.exception.status, 409)
        self.assertFalse(self.proxy.active)
        self.assertEqual(self.connections, 0)

    async def test_invalid_commands_do_not_forward(self):
        ws = await self.client.ws_connect('/voice', headers=self.headers)
        await ws.receive_json()
        await ws.send_json({'type': 'execute', 'command': 'not allowed'})
        self.assertEqual((await ws.receive_json())['type'], 'error')
        await ws.receive()
        self.assertEqual(self.received, [])
