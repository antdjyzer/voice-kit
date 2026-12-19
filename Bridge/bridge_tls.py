"""Issue or upgrade the local Bridge certificates without changing existing keys."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile


# The macOS system openssl is LibreSSL and lacks the strict verification options.
BREW_OPENSSL = Path("/opt/homebrew/opt/openssl@3/bin/openssl")
OPENSSL = str(BREW_OPENSSL) if BREW_OPENSSL.is_file() else "openssl"
CONFIG = """[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid:always
subjectAltName = IP:{ip},IP:127.0.0.1,DNS:localhost
"""


def openssl(*args):
    return subprocess.run([OPENSSL, *args], check=True, text=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=60).stdout.strip()


def verify(ca, server, key, ip):
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(server), str(key), password=b"")
    for option, name in (("-verify_ip", ip), ("-verify_ip", "127.0.0.1"), ("-verify_hostname", "localhost")):
        openssl("verify", "-x509_strict", "-purpose", "sslserver", "-CAfile", ca, option, name, server)


def check_legacy(ca, ca_key, server, ip):
    # Only migrate the two names issued by historical versions of this installer.
    subject = openssl("x509", "-in", ca, "-noout", "-nameopt", "RFC2253", "-subject")
    if subject not in ("subject=CN=Henry Voice Local CA", "subject=CN=Jarvis Voice Local CA"):
        raise ValueError("Unrecognized Bridge CA. Inspect the existing certificates before updating.")
    if "Basic Constraints" in openssl("x509", "-in", ca, "-noout", "-ext", "basicConstraints"):
        raise ValueError("This is not a legacy Bridge CA. Inspect the existing chain.")
    if not ca_key.is_file() or (openssl("pkey", "-in", ca_key, "-pubout") !=
                                openssl("x509", "-in", ca, "-noout", "-pubkey")):
        raise ValueError("Missing or mismatched Bridge CA key. Restore the original key.")
    openssl("verify", "-check_ss_sig", "-CAfile", ca, "-purpose", "sslserver",
            "-verify_ip", ip, server)


def ensure_certificates(tls: Path, address: str) -> None:
    ip = str(ipaddress.IPv4Address(address))
    ca, server = tls / "ca.crt", tls / "server.crt"
    ca_key, key = tls / "ca.key", tls / "server.key"
    tls.mkdir(mode=0o700, parents=True, exist_ok=True)
    existing = any(path.exists() for path in (ca, ca_key, server, key))
    if existing:
        if not all(path.is_file() for path in (ca, server, key)):
            raise ValueError("Incomplete Bridge TLS installation. Restore it before updating.")
        try:
            verify(ca, server, key, ip)
            return
        except subprocess.CalledProcessError:
            check_legacy(ca, ca_key, server, ip)

    # Build and verify the whole chain before replacing either public file.
    with tempfile.TemporaryDirectory(dir=tls) as directory:
        work = Path(directory)
        config = work / "openssl.cnf"
        config.write_text(CONFIG.format(ip=ip))
        root, leaf, csr = work / "ca.crt", work / "server.crt", work / "server.csr"
        if existing:
            # Keep the trusted subject, public key and expiry of the original root.
            openssl("x509", "-in", ca, "-signkey", ca_key, "-preserve_dates",
                    "-set_serial", "0x" + secrets.token_hex(16), "-clrext", "-sha256",
                    "-extfile", config, "-extensions", "ca", "-out", root)
        else:
            ca_key, key = work / "ca.key", work / "server.key"
            openssl("req", "-new", "-x509", "-newkey", "rsa:3072", "-nodes", "-days", "3650",
                    "-subj", "/CN=Jarvis Voice Local CA", "-sha256", "-config", config,
                    "-extensions", "ca", "-keyout", ca_key, "-out", root)
            openssl("genrsa", "-out", key, "3072")
        openssl("req", "-new", "-key", key, "-subj", "/CN=" + ip, "-config", config, "-out", csr)
        openssl("x509", "-req", "-in", csr, "-CA", root, "-CAkey", ca_key, "-days", "365",
                "-set_serial", "0x" + secrets.token_hex(16), "-sha256",
                "-extfile", config, "-extensions", "server", "-out", leaf)
        verify(root, leaf, key, ip)
        if existing:
            # Existing clients that accepted the old root must still verify the leaf.
            openssl("verify", "-CAfile", ca, "-purpose", "sslserver", "-verify_ip", ip, leaf)
        else:
            for path in (ca_key, key):
                path.chmod(0o600)
                os.replace(path, tls / path.name)
        for path in (leaf, root):
            path.chmod(0o600)
            os.replace(path, tls / path.name)


if __name__ == "__main__":
    try:
        ensure_certificates(Path(sys.argv[1]), sys.argv[2])
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Bridge TLS {exc.cmd[1]} failed: {exc.stderr.strip()}")
