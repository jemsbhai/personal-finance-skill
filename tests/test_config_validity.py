"""Regression cases use only temporary, invented configuration and balances."""
import json
import http.client
import tempfile
import threading
import unittest
from datetime import date, datetime
from pathlib import Path

from finlib import brief, budget, config, db, health, importer, quadrants, report, server, simplefin
from finlib.parsers import RawTxn


class ConfigurationValidity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = self.root / "config"
        self.cfg.mkdir()
        self.conn = db.connect(self.root / "data" / "test.db")
        self.addCleanup(self.conn.close)
        self.accounts = [{"id": "bank", "name": "Checking", "type": "bank", "folder": "Bank"},
                         {"id": "card", "name": "Credit", "type": "credit", "folder": "Card"}]
        self.write("accounts.json", {"accounts": self.accounts})
        self.write("balances.json", {"as_of": "2026-12-03", "accounts": {"bank": 1000}})
        self.write("cards.json", {"cards": [{"account_id": "card", "name": "Credit", "balance": 6000,
                    "credit_line": 5000, "minimum_due": 100, "purchase_apr": 25, "past_due": True}]})
        importer.sync_accounts(self.conn, self.accounts, self.root / "inbox")
        importer.insert_transactions(self.conn, "bank", [RawTxn("2026-12-02", "Coffee", -500)], "synthetic")
        importer.recategorize(self.conn, self.cfg / "rules.json")
        self.conn.commit()

    def write(self, name, value):
        (self.cfg / name).write_text(json.dumps(value), encoding="utf-8")

    def test_invalid_cards_never_become_zero_debt(self):
        before = report.build(self.conn, config_dir=self.cfg)
        self.assertEqual(before["health"]["debt"]["total_cents"], 600000)
        (self.cfg / "cards.json").write_text('{"cards": [', encoding="utf-8")
        with self.assertRaisesRegex(config.ConfigError, r"cards.json: invalid JSON"):
            report.build(self.conn, config_dir=self.cfg)

    def test_dashboard_returns_explicit_error_instead_of_empty_finances(self):
        handler = server.make_handler(self.root / "data" / "test.db", self.cfg / "rules.json",
                                      self.root / "dashboard", False, self.cfg)
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            (self.cfg / "cards.json").write_text('{"cards": [', encoding="utf-8")
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                conn.request("GET", "/api/data")
                response = conn.getresponse()
                self.assertEqual(response.status, 422)
                result = json.loads(response.read())
                self.assertEqual(result["code"], "invalid_config")
                self.assertIn("cards.json", result["error"])
                self.assertNotIn("health", result)
            finally:
                conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def request(self, path, body):
        handler = server.make_handler(self.root / "data" / "test.db", self.cfg / "rules.json",
                                      self.root / "dashboard", False, self.cfg)
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        try:
            conn.request("POST", path, json.dumps(body), {"X-Finances": "1", "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_invalid_budget_post_preserves_configuration_error_status(self):
        (self.cfg / "budget.json").write_text("{", encoding="utf-8")
        status, result = self.request("/api/budget", {"limits": {"Groceries": 100}})
        self.assertEqual(status, 422)
        self.assertEqual(result["code"], "invalid_config")
        self.assertEqual((self.cfg / "budget.json").read_text(encoding="utf-8"), "{")

    def test_manual_balance_edit_preserves_other_accounts_metadata(self):
        self.conn.execute("INSERT INTO accounts(id,name,type) VALUES('other','Other','bank')")
        self.conn.commit()
        self.write("balances.json", {"accounts": {"bank": 100, "other": 900}, "as_of": "2026-11-01",
                   "posted": {"bank": 100, "other": 950},
                   "pending": [{"account_id": "bank", "amount_cents": -100, "date": None},
                               {"account_id": "other", "amount_cents": -5000, "date": None}],
                   "source_by_account": {"other": {"source": "SimpleFIN", "identity": "synthetic"}},
                   "remap_warnings": {"bank": "Reconfirm checking", "other": "Reconfirm other"}})
        status, result = self.request("/api/balances", {"accounts": {"bank": 200}})
        self.assertEqual(status, 200, result)
        balances = config.load_json(self.cfg / "balances.json", {})
        self.assertEqual(balances["as_of"], "2026-11-01")
        self.assertEqual(balances["posted"], {"other": 950})
        self.assertEqual([p["account_id"] for p in balances["pending"]], ["other"])
        self.assertEqual(balances["source_by_account"]["bank"], {"source": "you"})
        self.assertEqual(balances["source_by_account"]["other"]["identity"], "synthetic")
        self.assertEqual(balances["remap_warnings"], {"other": "Reconfirm other"})

    def test_missing_optional_file_is_different_from_bad_existing_file(self):
        self.assertEqual(health.load_json(self.cfg / "profile.json", {}), {})
        (self.cfg / "profile.json").write_text("null", encoding="utf-8")
        with self.assertRaises(config.ConfigError):
            health.load_json(self.cfg / "profile.json", {})

    def test_budget_and_income_errors_are_not_silently_reset(self):
        for filename, read in (("budget.json", budget.load_limits), ("income.json", quadrants.load)):
            with self.subTest(filename=filename):
                (self.cfg / filename).write_text("{", encoding="utf-8")
                with self.assertRaises(config.ConfigError):
                    read(self.cfg)
        with self.assertRaises(config.ConfigError):
            budget.save_limits(self.cfg, {"Groceries": 100}, {"Groceries"})
        self.assertEqual((self.cfg / "budget.json").read_text(encoding="utf-8"), "{")

    def test_shapes_dates_and_nonfinite_numbers_are_rejected(self):
        examples = [('{"cards": {}}', "cards.json"), ('{"cards": [{"account_id": "card", "balance": true}]}', "cards.json"),
                    ('{"accounts": {"bank": NaN}}', "balances.json"),
                    ('{"accounts": {"bank": 20}, "as_of": "2026-02-31"}', "balances.json"),
                    ('{"cards": [{"account_id": "card", "minimum_due": -1}]}', "cards.json")]
        examples += [('{"accounts": {}, "pending": [null]}', "balances.json"),
                     ('{"accounts": {}, "remap_warnings": []}', "balances.json"),
                     ('{"cards": [{"account_id": "card", "minimum_payment_cleared_for": "yesterday"}]}', "cards.json"),
                     ('{"accounts": {}, "invested": {"broker": {"cash": "bad"}}}', "balances.json"),
                     ('{"cards": [{"account_id": "card", "pay_from": {}}]}', "cards.json"),
                     ('{"accounts": []}', "simplefin_map.json"),
                     ('{"accounts": {"feed": {"account": "bank", "amount_sign": true}}}', "simplefin_map.json")]
        for text, name in examples:
            with self.subTest(text=text):
                (self.cfg / name).write_text(text, encoding="utf-8")
                with self.assertRaises(config.ConfigError):
                    config.load_json(self.cfg / name, {})

    def test_sync_will_not_overwrite_corrupt_settings(self):
        path = self.cfg / "balances.json"
        path.write_text('{"accounts":', encoding="utf-8")
        with self.assertRaises(config.ConfigError):
            simplefin._apply_balances(self.cfg, [], date(2026, 12, 3))
        self.assertEqual(path.read_text(encoding="utf-8"), '{"accounts":')

    def test_date_only_staleness_is_visible_in_brief(self):
        self.write("balances.json", {"as_of": "2026-10-01", "accounts": {"bank": 500}})
        data = report.build(self.conn, config_dir=self.cfg)
        text = brief.render(data, {"connected": False}, [], None, date(2026, 12, 3), datetime(2026, 12, 3, 9))
        self.assertIn("WARNING:", text)
        self.assertIn("older than a day and a half", text)
        self.assertIn("Assessment incomplete", text)
        self.assertEqual(data["health"]["data_quality"]["status"], "unknown")

    def test_missing_card_terms_are_not_a_clean_assessment(self):
        (self.cfg / "cards.json").unlink()
        data = report.build(self.conn, config_dir=self.cfg)
        self.assertTrue(any("card settings are missing" in x for x in data["health"]["data_quality"]["warnings"]))
        self.assertNotEqual(data["health"]["headline"], "Afloat")

    def test_mapping_warning_remains_visible_without_a_live_connection(self):
        self.write("balances.json", {"accounts": {"bank": 500}, "as_of": "2026-12-03",
                   "remap_warnings": {"bank": "Checking balance needs reconfirmation after remapping."}})
        data = report.build(self.conn, config_dir=self.cfg)
        self.assertIn("Checking balance needs reconfirmation after remapping.",
                      data["health"]["data_quality"]["warnings"])
        text = brief.render(data, {"connected": False}, [], None, date(2026, 12, 3), datetime(2026, 12, 3, 9))
        self.assertIn("reconfirmation after remapping", text)

    def test_partial_sync_preserves_old_account_dates_and_pending(self):
        self.write("accounts.json", {"accounts": self.accounts + [{"id": "other", "name": "Other", "type": "bank"}]})
        self.write("balances.json", {"as_of": "2026-11-01", "accounts": {"bank": 100, "other": 900},
                    "posted": {"bank": 100, "other": 950},
                    "pending": [{"account_id": "other", "date": "2026-11-02", "amount_cents": -5000, "description": "Bill"}]})
        sf = {"balance_cents": 20000, "available_cents": 20000, "balance_date": "2026-12-03T09:00:00", "pending": []}
        simplefin._apply_balances(self.cfg, [(sf, self.accounts[0], {})], date(2026, 12, 3))
        balances = config.load_json(self.cfg / "balances.json", {})
        self.assertEqual(balances["accounts"], {"bank": 200, "other": 900})
        self.assertEqual(balances["as_of"], "2026-11-01")
        self.assertEqual(balances["as_of_by_account"]["other"], "2026-11-01")
        self.assertEqual(balances["pending"][0]["account_id"], "other")
        warnings = config.balance_warnings(balances, [{"id": "other", "type": "bank", "name": "Other"}], datetime(2026, 12, 3, 10))
        self.assertTrue(any("older" in warning for warning in warnings))

    def test_sync_does_not_substitute_fetch_time_for_missing_observation(self):
        sf = {"balance_cents": 20000, "available_cents": 20000, "balance_date": None, "pending": []}
        simplefin._apply_balances(self.cfg, [(sf, self.accounts[0], {})], date(2026, 12, 3))
        balances = config.load_json(self.cfg / "balances.json", {})
        self.assertIsNone(balances["as_of_by_account"]["bank"])
        self.assertTrue(any("unknown" in x for x in config.balance_warnings(balances, self.accounts, datetime(2026, 12, 3))))

    def test_timezone_aware_and_date_only_observations(self):
        accounts = [{"id": "bank", "type": "bank", "name": "Checking"}]
        for stamp, now in (("2026-12-03T10:00:00-05:00", datetime.fromisoformat("2026-12-03T12:00:00-05:00")),
                           ("2026-12-03T10:00:00-05:00", datetime.fromisoformat("2026-12-03T17:00:00+00:00")),
                           ("2026-12-03", datetime(2026, 12, 3, 12))):
            self.assertEqual(config.balance_warnings({"accounts": {"bank": 10}, "as_of_time": stamp},
                                                    accounts, now), [])
        # The same wall-clock hour in UTC is earlier than the offset observation.
        warnings = config.balance_warnings({"accounts": {"bank": 10}, "as_of_time": "2026-12-03T10:00:00-05:00"},
                                          accounts, datetime.fromisoformat("2026-12-03T12:00:00+00:00"))
        self.assertTrue(any("future" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
