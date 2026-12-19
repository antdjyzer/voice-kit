"""Device-scoped TLS transport to the installed Jarvis adapter; no alternate agent route."""
import argparse
import asyncio
import contextlib
import hmac
import json
import ssl
from pathlib import Path
from aiohttp import ClientSession, ClientTimeout, WSMsgType, web


def validate_command(text):
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError('Expected object')
    kind = obj.get('type')
    if kind == 'start' and set(obj) <= {'type', 'sample_rate'} and obj.get('sample_rate') == 16000:
        return {'type': 'start', 'sample_rate': 16000}
    if kind == 'mute' and set(obj) == {'type', 'muted'} and type(obj['muted']) is bool:
        return obj
    if kind in {'stop', 'interrupt', 'ping'} and set(obj) == {'type'}:
        return obj
    raise ValueError('Unsupported device command')


class TabletProxy:
    def __init__(self, device_token, upstream_token, upstream_url):
        self.device_token = device_token
        self.upstream_token = upstream_token
        self.upstream_url = upstream_url
        self.lock = asyncio.Lock()
        self.active = False
        self.sockets = set()

    def authorize(self, request):
        if request.headers.get('Origin'):
            raise web.HTTPForbidden()
        if not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + self.device_token):
            raise web.HTTPUnauthorized()

    async def health(self, request):
        self.authorize(request)
        return web.json_response({'service': 'Jarvis Tablet', 'ok': True, 'active': self.active})

    async def voice(self, request):
        self.authorize(request)
        async with self.lock:
            if self.active:
                raise web.HTTPConflict(text='Tablet conversation already active')
            self.active = True
        try:
            async with ClientSession(timeout=ClientTimeout(total=None, sock_connect=5)) as http:
                try:
                    upstream = await http.ws_connect(self.upstream_url, headers={'Authorization': 'Bearer ' + self.upstream_token}, heartbeat=20, max_msg_size=262144)
                except Exception as exc:
                    if getattr(exc, 'status', None) == 409:
                        raise web.HTTPConflict(text='Jarvis is busy on the Echo. Try after that conversation ends.') from None
                    raise web.HTTPServiceUnavailable(text='Jarvis audio adapter is unavailable') from None
                async with upstream:
                    device = web.WebSocketResponse(heartbeat=20, max_msg_size=262144)
                    await device.prepare(request)
                    self.sockets.add(device)
                    async def to_adapter():
                        async for msg in device:
                            if msg.type == WSMsgType.TEXT:
                                try:
                                    command = validate_command(msg.data)
                                except (ValueError, TypeError):
                                    await device.send_json({'type': 'error', 'message': 'Unsupported tablet command'})
                                    break
                                await upstream.send_json(command)
                            elif msg.type == WSMsgType.BINARY:
                                if not msg.data or len(msg.data) > 4096 or len(msg.data) % 2:
                                    break
                                await upstream.send_bytes(msg.data)
                            elif msg.type in {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR}:
                                break
                    async def to_device():
                        async for msg in upstream:
                            if msg.type == WSMsgType.TEXT:
                                await device.send_str(msg.data)
                            elif msg.type == WSMsgType.BINARY:
                                await device.send_bytes(msg.data)
                            else:
                                break
                    tasks = [asyncio.create_task(to_adapter()), asyncio.create_task(to_device())]
                    try:
                        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for task in tasks:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        self.sockets.discard(device)
                        await device.close()
                    return device
        finally:
            self.active = False

    async def shutdown(self, app):
        for ws in list(self.sockets):
            await ws.close(code=1001, message=b'Tablet transport stopping')

    def application(self):
        app = web.Application(client_max_size=262144)
        app.router.add_get('/health', self.health)
        app.router.add_get('/voice', self.voice)
        app.on_shutdown.append(self.shutdown)
        return app


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--host', required=True)
    p.add_argument('--port', type=int, default=18869)
    args = p.parse_args()
    state = args.state
    config = json.loads((state / 'config.json').read_text())
    upstream = state / 'jarvis-upstream.token'
    if not upstream.is_file():
        upstream = Path(config['adapter_token_file'])
    proxy = TabletProxy((state / 'device.token').read_text().strip(), upstream.read_text().strip(), config['adapter_url'])
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(state / 'server.pem', state / 'server.key')
    web.run_app(proxy.application(), host=args.host, port=args.port, ssl_context=tls, access_log=None, print=None)


if __name__ == '__main__':
    main()
