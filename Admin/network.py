"""LAN/VPN editor, run once per environment behind the private HTTPS proxy."""
import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import ssl

from .server import Handler, snapshot, save

SITES = {
    'live': ('admin.jarvisvoice.example.invalid', 18778),
    'staging': ('staging.admin.jarvisvoice.example.invalid', 18779),
}
PROXY = '192.0.2.254'
MAC = '192.0.2.80'


def workspace(root, environment, commit, changes=None):
    config = snapshot(root)
    devices = config['policy']['devices']
    hidden = {k: d for k, d in devices.items() if d['environment'] != environment}
    if changes is not None:
        if changes['workspace'] != {'environment': environment, 'commit': commit}:
            raise ValueError('Wrong workspace. Reload before saving.')
        incoming = changes['policy']['devices']
        if (not isinstance(incoming, dict) or hidden.keys() & incoming.keys()
                or any(d['environment'] != environment for d in incoming.values())):
            raise ValueError('Device belongs to another environment.')
        # Merge the edited inventory without changing devices on the other site.
        changes['policy']['devices'] = {**incoming, **hidden}
        config = save(root, changes)
    config['policy']['devices'] = {k: d for k, d in config['policy']['devices'].items()
                                   if d['environment'] == environment}
    config['workspace'] = {'environment': environment, 'commit': commit}
    return config


class NetworkHandler(Handler):
    def valid_origin(self):
        host = SITES[self.server.environment][0]
        origin = self.headers.get('Origin')
        return (self.headers.get('Host') == host
                and (origin == 'https://' + host or (origin is None and self.command == 'GET'))
                and (self.command == 'GET' or self.headers.get_content_type() == 'application/json'))

    def authorized(self):
        # Browser cross-origin requests cannot send this header without preflight.
        return self.headers.get('X-Jarvis-Admin') == '1'

    def config(self, changes=None):
        return workspace(self.server.root, self.server.environment, self.server.commit, changes)


class ProxyServer(ThreadingHTTPServer):
    def verify_request(self, request, client_address):
        return client_address[0] == PROXY

    def finish_request(self, request, client_address):
        request.settimeout(12)
        with self.tls.wrap_socket(request, server_side=True) as secure:
            super().finish_request(secure, client_address)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('environment', choices=SITES)
    parser.add_argument('root', type=Path)
    parser.add_argument('commit')
    args = parser.parse_args()
    tls = Path.home() / 'Library/Application Support/Jarvis/Bridge/tls'
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls/'server.crt', tls/'server.key')
    workspace(args.root, args.environment, args.commit)
    with ProxyServer((MAC, SITES[args.environment][1]), NetworkHandler) as server:
        server.tls = context
        server.environment = args.environment
        server.commit = args.commit
        server.root = args.root
        server.serve_forever()


if __name__ == '__main__':
    main()
