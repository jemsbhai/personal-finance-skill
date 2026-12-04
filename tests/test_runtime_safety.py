"""HTTP and credential regressions using only synthetic local files and loopback."""
from __future__ import annotations

import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from finlib import credentials, db, server, simplefin


class RuntimeHTTP(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cfg = self.root / "config"
        self.cfg.mkdir()
        self.static = self.root / "dashboard"
        self.static.mkdir()
        (self.static / "index.html").write_text("synthetic dashboard", encoding="utf-8")
        self.reports = self.root / "reports"
        self.reports.mkdir()
        (self.reports / "private.md").write_text("synthetic private report", encoding="utf-8")
        self.balance_path = self.cfg / "balances.json"
        self.original = {"accounts": {"chk": 1234}, "source": "SimpleFIN", "pending": []}
        self.balance_path.write_text(json.dumps(self.original), encoding="utf-8")
        self.db_path = self.root / "data" / "fixture.db"
        with closing(db.connect(self.db_path)) as conn:
            conn.executemany("INSERT INTO accounts(id,name,type) VALUES (?,?,?)",
                             [("chk", "Synthetic checking", "bank"), ("card", "Synthetic card", "credit")])
            conn.commit()

    def start(self, demo=False):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0),
            server.make_handler(self.db_path, self.cfg / "rules.json", self.static, demo, self.cfg))
        thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        def stop():
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
        self.addCleanup(stop)
        self.port = httpd.server_port

    def request(self, path, body=None, *, method="POST", headers=None):
        payload = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
        supplied = {"Content-Type": "application/json", "X-Finances": "1"} if headers is None else headers
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)) as conn:
            conn.request(method, path, body=payload, headers=supplied)
            response = conn.getresponse()
            return response.status, response.read(), dict(response.getheaders())

    def test_demo_never_reads_private_reports_or_mutates_real_config(self):
        self.start(demo=True)
        self.assertEqual(self.request("/reports/private.md", method="GET")[0], 404)
        self.assertEqual(self.request("/api/balances", {"accounts": {"chk": 99}})[0], 400)
        self.assertEqual(json.loads(self.balance_path.read_text(encoding="utf-8")), self.original)
        for route in ("connect", "match", "sync", "disconnect", "budget", "quadrant"):
            with self.subTest(route=route):
                self.assertEqual(self.request("/api/" + route, {})[0], 400)
        data = json.loads(self.request("/api/data", method="GET")[1])
        self.assertIsNone(data["health"])
        self.assertFalse(data["connection"]["available"])

    def test_non_demo_report_and_balance_update_still_work(self):
        self.start()
        status, body, _ = self.request("/reports/private.md", method="GET")
        self.assertEqual((status, body), (200, b"synthetic private report"))
        self.assertEqual(self.request("/api/balances", {"accounts": {"chk": 98.76}})[0], 200)
        self.assertEqual(json.loads(self.balance_path.read_text(encoding="utf-8"))["accounts"]["chk"], 98.76)

    def test_browser_boundaries_and_security_headers(self):
        self.start()
        self.assertEqual(self.request("/api/data", method="GET", headers={"Host": "attacker.example"})[0], 403)
        # Send no body: rejection does not depend on how the OS handles an unread body.
        self.assertEqual(self.request("/api/status", headers={})[0], 403)
        self.assertEqual(self.request("/../config/balances.json", method="GET")[0], 404)
        status, _, headers = self.request("/", method="GET")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_invalid_json_returns_400_and_server_keeps_working(self):
        self.start()
        for payload in (b"null", b"[]", b"42", b'"text"', b"{", b"\xff", b'{"amount": NaN}'):
            with self.subTest(payload=payload):
                status, body, _ = self.request("/api/status", payload)
                self.assertEqual(status, 400)
                self.assertIn("error", json.loads(body))
        self.assertEqual(self.request("/api/status", {"key": "synthetic", "status": "keep"})[0], 200)

    def test_bad_content_lengths_are_rejected_without_reading_a_body(self):
        self.start()
        for length, expected in (("-1", 400), ("oops", 400), ("100001", 413)):
            with self.subTest(length=length):
                status, _, _ = self.request("/api/status", headers={"X-Finances": "1", "Content-Length": length})
                self.assertEqual(status, expected)

    def test_bad_transfer_and_field_types_do_not_write_state(self):
        self.start()
        for transfer in ({}, [], {"from": "chk", "to": "card", "amount_cents": "many"},
                         {"from": "chk", "to": "card", "amount_cents": True},
                         {"from": "chk", "to": "card", "amount_cents": -1},
                         {"from": "unknown", "to": "card", "amount_cents": 100}):
            self.assertEqual(self.request("/api/action", {"id": "fixture", "status": "done", "transfer": transfer})[0], 400)
        self.assertEqual(self.request("/api/status", {"key": [], "status": "keep"})[0], 400)
        self.assertEqual(self.request("/api/status", {"key": "fixture", "status": "keep", "note": {}})[0], 400)
        self.assertEqual(self.request("/api/category", {"merchant_key": "fixture", "category": []})[0], 400)
        with closing(db.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM action_status").fetchone()[0], 0)
        self.assertEqual(self.request("/api/action", {"id": "fixture", "status": "done",
                         "transfer": {"from": "chk", "to": "card", "amount_cents": 100}})[0], 200)


class CredentialStorage(unittest.TestCase):
    # Intentionally fake, local-only storage fixtures: .invalid cannot name a real bank feed.
    # These tests never make network requests; production SimpleFIN host validation stays strict.
    TEST_ACCESS_URL = "https://TEST_USER:TEST_PASSWORD_NOT_REAL@simplefin.invalid/simplefin"
    TEST_REPLACEMENT_ACCESS_URL = "https://TEST_REPLACEMENT_USER:TEST_REPLACEMENT_PASSWORD_NOT_REAL@simplefin.invalid/simplefin"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = simplefin.access_path(self.root)

    def test_round_trip_and_actual_platform_protection(self):
        simplefin.save_access(self.root, self.TEST_ACCESS_URL)
        self.assertEqual(simplefin.load_access(self.root), self.TEST_ACCESS_URL)
        if os.name == "nt":
            encrypted = self.path.read_bytes()
            self.assertTrue(encrypted.startswith(credentials.WINDOWS_PREFIX))
            self.assertNotIn(b"TEST_PASSWORD_NOT_REAL", encrypted)
            self.assertEqual(credentials._dpapi(encrypted[len(credentials.WINDOWS_PREFIX):], decrypt=True).decode().strip(), self.TEST_ACCESS_URL)
        else:
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_failed_atomic_replace_preserves_previous_connection(self):
        simplefin.save_access(self.root, self.TEST_ACCESS_URL)
        before = self.path.read_bytes()
        with patch("finlib.credentials.os.replace", side_effect=OSError("synthetic failure")):
            with self.assertRaises(simplefin.SimpleFinError) as caught:
                simplefin.save_access(self.root, self.TEST_REPLACEMENT_ACCESS_URL)
        self.assertNotIn("TEST_REPLACEMENT", str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.glob(".connection-*.tmp")), [])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI migration")
    def test_windows_upgrades_old_plaintext_connections(self):
        self.path.write_text(self.TEST_ACCESS_URL, encoding="utf-8")
        self.assertEqual(simplefin.load_access(self.root), self.TEST_ACCESS_URL)
        self.assertTrue(self.path.read_bytes().startswith(credentials.WINDOWS_PREFIX))
        self.assertNotIn(b"TEST_PASSWORD_NOT_REAL", self.path.read_bytes())

    def test_storage_fixture_is_not_an_allowed_simplefin_network_address(self):
        for fixture in (self.TEST_ACCESS_URL, self.TEST_REPLACEMENT_ACCESS_URL):
            with self.assertRaises(simplefin.SimpleFinError):
                simplefin._checked(fixture)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI error handling")
    def test_windows_corrupt_ciphertext_fails_without_secret_output(self):
        self.path.write_bytes(credentials.WINDOWS_PREFIX + b"not a valid protected connection")
        with self.assertRaises(simplefin.SimpleFinError) as caught:
            simplefin.load_access(self.root)
        self.assertIn("could not be unlocked", str(caught.exception))
        self.assertNotIn("not a valid", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
