"""Use disposable keys and a private directory. No live credentials or listeners."""

import shutil
import ssl
import subprocess
import tempfile
import unittest
from pathlib import Path

import bridge_tls as tls


IP = "192.0.2.8"


class BridgeTLSTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "tls"
        self.ca = self.directory / "ca.crt"
        self.cert = self.directory / "server.crt"
        self.key = self.directory / "server.key"
        self.ca_key = self.directory / "ca.key"

    def legacy(self, name="Henry Voice Local CA"):
        self.directory.mkdir()
        config = self.root / "legacy.cnf"
        config.write_text("[req]\ndistinguished_name=dn\n[dn]\n[server]\n"
                          f"subjectAltName=IP:{IP},IP:127.0.0.1,DNS:localhost\n"
                          "extendedKeyUsage=serverAuth\n")
        # Reproduce the original installer with the system binary on macOS.
        binary = "/usr/bin/openssl"
        help_text = subprocess.run([binary, "req", "-help"], capture_output=True, text=True)
        version = ["-x509v1"] if "-x509v1" in help_text.stderr + help_text.stdout else []

        def issue(*args):
            subprocess.run([binary, *args], check=True, capture_output=True, timeout=30)

        issue("req", "-x509", *version, "-newkey", "rsa:2048", "-nodes", "-days", "10", "-config", config,
              "-subj", "/CN=" + name, "-keyout", self.ca_key, "-out", self.ca)
        csr = self.root / "server.csr"
        issue("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=" + IP,
              "-keyout", self.key, "-out", csr, "-config", config)
        issue("x509", "-req", "-days", "5", "-in", csr, "-CA", self.ca, "-CAkey", self.ca_key,
              "-set_serial", "100", "-extfile", config, "-extensions", "server", "-out", self.cert)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.directory.iterdir()}

    def assert_strict(self):
        tls.verify(self.ca, self.cert, self.key, IP)
        with self.assertRaises(subprocess.CalledProcessError):
            tls.openssl("verify", "-x509_strict", "-CAfile", self.ca, "-verify_ip", "192.0.2.9", self.cert)
        self.assertIn("CA:TRUE", tls.openssl("x509", "-in", self.ca, "-noout", "-ext", "basicConstraints"))
        self.assertIn("Authority Key Identifier",
                      tls.openssl("x509", "-in", self.cert, "-noout", "-ext", "authorityKeyIdentifier"))

    def test_fresh_install_and_repeat(self):
        tls.ensure_certificates(self.directory, IP)
        self.assert_strict()
        for path in (self.key, self.ca_key):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        initial = self.snapshot()
        tls.ensure_certificates(self.directory, IP)
        self.assertEqual(self.snapshot(), initial)

    def test_migrates_original_ca_and_preserves_both_keys(self):
        self.legacy()
        original = self.root / "previous.crt"
        shutil.copy2(self.ca, original)
        initial = self.snapshot()
        tls.ensure_certificates(self.directory, IP)
        self.assert_strict()
        for path in (self.key, self.ca_key):
            self.assertEqual(path.read_bytes(), initial[path.name])

        def identity(path):
            return tls.openssl("x509", "-in", path, "-noout", "-subject", "-dates", "-pubkey")

        self.assertEqual(identity(self.ca), identity(original))
        tls.openssl("verify", "-CAfile", original, "-purpose", "sslserver", self.cert)
        updated = self.snapshot()
        tls.ensure_certificates(self.directory, IP)
        self.assertEqual(self.snapshot(), updated)

    def test_incomplete_or_mismatched_keys_do_not_replace_trust(self):
        self.legacy()
        original = self.snapshot()
        for missing in (self.ca_key, self.key, self.ca, self.cert):
            with self.subTest(missing=missing.name):
                missing.unlink()
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    tls.ensure_certificates(self.directory, IP)
                self.assertEqual(self.snapshot(), before)
                missing.write_bytes(original[missing.name])
        for key, other in ((self.ca_key, self.key), (self.key, self.ca_key)):
            with self.subTest(mismatch=key.name):
                key.write_bytes(original[other.name])
                before = self.snapshot()
                with self.assertRaises((ValueError, ssl.SSLError)):
                    tls.ensure_certificates(self.directory, IP)
                self.assertEqual(self.snapshot(), before)
                key.write_bytes(original[key.name])

    def test_unknown_ca_is_never_resigned(self):
        self.legacy(name="External CA")
        before = self.snapshot()
        with self.assertRaises(ValueError):
            tls.ensure_certificates(self.directory, IP)
        self.assertEqual(self.snapshot(), before)
