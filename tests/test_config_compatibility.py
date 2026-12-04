"""Maintainer review regressions; every account, setting and transfer here is invented."""
import http.client
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from finlib import brief, budget, config, db, health, importer, quadrants, report, server, simplefin


class ConfigCompatibility(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "config"
        self.cfg.mkdir()
        self.conn = db.connect(self.root / "data" / "test.db")
        self.addCleanup(self.conn.close)
        self.now = datetime.now()
        self.today = self.now.date()
        self.old = (self.today - timedelta(days=1)).isoformat() + "T09:00:00"
        self.recorded = (self.today - timedelta(days=1)).isoformat() + "T12:00:00"
        self.new = self.now.isoformat(timespec="seconds")
        self.accounts = [{"id": "checking", "name": "Checking", "type": "bank", "folder": "Checking"},
                         {"id": "savings", "name": "Savings", "type": "bank", "folder": "Savings"}]
        self.write("accounts.json", {"accounts": self.accounts})
        self.write("cards.json", {"cards": []})
        self.write("balances.json", {"as_of_time": self.new, "as_of": self.today.isoformat(),
                                     "accounts": {"checking": 500, "savings": 3000}})
        importer.sync_accounts(self.conn, self.accounts, self.root / "inbox")
        self.conn.commit()

    def write(self, name, value):
        (self.cfg / name).write_text(json.dumps(value), encoding="utf-8")

    def build(self):
        return report.build(self.conn, config_dir=self.cfg)

    def briefing(self, data):
        return brief.render(data, {"connected": False}, [], None, self.today, self.now)

    def api_data(self, method="GET", path="/api/data", body=None):
        handler = server.make_handler(self.root / "data" / "test.db", self.cfg / "rules.json",
                                      self.root / "dashboard", False, self.cfg)
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"X-Finances": "1", "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=5)

    def test_legacy_retirement_and_account_notes_keep_dashboard_and_brief_usable(self):
        balances = {"as_of": self.today.isoformat(), "accounts": {"_note": "typed Dec 1", "checking": 1200.50},
                    "retirement": {"401k": 25000, "as_of": "2026-11-30"}}
        self.write("balances.json", balances)
        status, data = self.api_data()
        self.assertEqual(status, 200, data)
        self.assertEqual(data["health"]["balances"]["accounts"], {"checking": 1200.50})
        warnings = data["health"]["data_quality"]["warnings"]
        self.assertTrue(any("retirement.as_of" in text for text in warnings))
        self.assertFalse(any("_note" in text for text in warnings))
        self.assertIn("retirement.as_of", self.briefing(data))
        # Read-time filtering never rewrites the user's file.
        self.assertEqual(json.loads((self.cfg / "balances.json").read_text(encoding="utf-8")), balances)

    def test_notes_are_ignored_recursively_in_every_dynamic_map(self):
        note = {"_note": {"not": "a financial value"}}
        cases = {
            "accounts.json": {**note, "accounts": [{**self.accounts[0], **note, "amount_sign": -1}]},
            "cards.json": {**note, "cards": [{"account_id": "card", "balance": 0, **note}]},
            "balances.json": {**note, "accounts": {"checking": 500, **note}, "posted": {"checking": 500, **note},
                              "retirement": {"401k": 25000, **note}, "as_of_by_account": {"checking": self.new, **note},
                              "remap_warnings": note, "pending": [{"account_id": "checking", "amount_cents": 1, **note}],
                              "invested": {"broker": {"cash": 1, **note}, **note},
                              "source_by_account": {"checking": {"source": "you", **note}, **note}},
            "budget.json": {"limits": {"Groceries": 100, **note}, **note},
            "income.json": {"sources": {"synthetic-pay": "E", **note}, **note},
            "simplefin_map.json": {"accounts": {"synthetic-feed": {"account": "checking", **note}, **note}, **note},
            "today.json": {"items": {"cancel:example": {"link": {"label": "Example", "url": "#subs", **note}, **note}, **note}, **note},
        }
        for name, value in cases.items():
            with self.subTest(name=name):
                self.write(name, value)
                warnings = []
                clean = config.load_json(self.cfg / name, {}, warnings=warnings)
                self.assertNotIn("_note", json.dumps(clean))
                self.assertEqual(warnings, [])
        self.assertEqual(budget.load_limits(self.cfg), {"Groceries": 10000})
        self.assertEqual(quadrants.load(self.cfg), {"synthetic-pay": "E"})

    def test_unknown_fields_warn_without_becoming_numeric_inputs(self):
        self.write("profile.json", {"annual_gross_income": 10000, "custom_note": {"arbitrary": [1, "two"]}})
        self.write("budget.json", {"limits": {"Groceries": 100}, "custom_note": "example"})
        data = self.build()
        warnings = data["health"]["data_quality"]["warnings"]
        self.assertTrue(any("profile.json: custom_note" in text for text in warnings))
        self.assertTrue(any("budget.json: custom_note" in text for text in warnings))
        self.assertEqual(data["health"]["data_quality"]["status"], "unknown")

    def test_brief_deduplicates_config_financial_and_balance_warnings(self):
        self.write("balances.json", {"accounts": {}, "as_of": self.today.isoformat()})
        data = self.build()
        warning = data["health"]["data_quality"]["warnings"][0]
        data["health"]["warnings"] = [warning]
        data["health"]["projection"]["warnings"] = [warning]
        self.assertEqual(self.briefing(data).count("WARNING: " + warning), 1)

    def test_manual_balance_edit_preserves_notes_and_reconciles_only_the_edited_side(self):
        self.record_transfer()
        self.write("balances.json", {"_note": "Keep this household note", "as_of": self.old[:10],
                   "accounts": {"checking": 500, "savings": 3000, "_note": "Keep these balance notes"},
                   "as_of_by_account": {"checking": self.old, "savings": self.old, "_note": "Bank dates"}})
        status, result = self.api_data("POST", "/api/balances", {"accounts": {"checking": 700}})
        self.assertEqual(status, 200, result)
        saved = json.loads((self.cfg / "balances.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["_note"], "Keep this household note")
        self.assertEqual(saved["accounts"]["_note"], "Keep these balance notes")
        self.assertEqual(saved["as_of_by_account"]["_note"], "Bank dates")
        self.assertEqual(saved["as_of_by_account"]["savings"], self.old)
        status, data = self.api_data()
        self.assertEqual(status, 200)
        h = data["health"]
        self.assertEqual(h["projection"]["views"]["checking"]["days"][0]["expected_cents"], 70000)
        self.assertEqual(h["spend"]["periods"][0]["available_cents"], 350000)

    def test_existing_settings_writers_keep_notes_out_of_computation(self):
        self.write("budget.json", {"_note": "Budget note", "limits": {"_note": "Category note", "Groceries": 100}})
        self.assertEqual(budget.save_limits(self.cfg, {"Groceries": 200}, {"Groceries"}), {"Groceries": 200})
        self.assertEqual(json.loads((self.cfg / "budget.json").read_text())["limits"]["_note"], "Category note")
        self.write("income.json", {"sources": {"_note": "Income note", "synthetic": "E"}})
        self.assertEqual(quadrants.save(self.cfg, "synthetic", "S", {"synthetic"}), {"synthetic": "S"})
        self.assertEqual(json.loads((self.cfg / "income.json").read_text())["sources"]["_note"], "Income note")
        self.write("cards.json", {"cards": [{"account_id": "first", "balance": 1, "_note": "First card"},
                                             {"account_id": "second", "balance": 2, "_note": "Second card"}]})
        # The local sync writer can reorder rows; a note must follow its card ID, not its old list index.
        simplefin._write_json(str(self.cfg / "cards.json"), {"cards": [{"account_id": "second", "balance": 3},
                                                                        {"account_id": "first", "balance": 4}]})
        saved = json.loads((self.cfg / "cards.json").read_text())["cards"]
        self.assertEqual([row["_note"] for row in saved], ["Second card", "First card"])

    def test_consumed_financial_values_and_nonobject_roots_still_fail(self):
        for value in ([], None, "notes", {"accounts": {"checking": "unknown"}},
                      {"accounts": {}, "retirement": {"401k": "unknown"}},
                      {"accounts": {}, "retirement": {"401k": True}}):
            with self.subTest(value=value):
                self.write("balances.json", value)
                status, result = self.api_data()
                self.assertEqual(status, 422)
                self.assertEqual(result["code"], "invalid_config")
                self.assertNotIn("health", result)

    def test_example_files_and_sync_provenance_do_not_warn(self):
        for path in (Path(__file__).resolve().parents[1] / "config.example").glob("*.json"):
            with self.subTest(filename=path.name):
                warnings = []
                config.load_json(path, {}, warnings=warnings)
                self.assertEqual(warnings, [])
        warnings = config.validate("cards.json", {"cards": [{"account_id": "card", "balance": 1,
                                    "balance_identity": "invented", "balance_reconfirmation_required": False,
                                    "balance_source": "SimpleFIN", "balance_as_of_time": self.new}]})
        self.assertEqual(warnings, [])

    def test_untracked_inbox_and_retired_rows_do_not_invalidate_assessment(self):
        # A clean assessment also requires enough real observations for the financial-history checks.
        # Savings intentionally has only a balance; all activity belongs to the configured checking account.
        self.conn.executemany(
            "INSERT INTO transactions(uid,account_id,date,description,merchant,merchant_key,amount_cents,category,kind) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(f"synthetic-history-{i}", "checking", (self.today - timedelta(days=i)).isoformat(),
              "Synthetic groceries", "Groceries", "groceries", -100, "Groceries", "spend") for i in range(1, 215)])
        (self.root / "inbox" / "Venmo").mkdir(parents=True)
        importer.sync_accounts(self.conn, self.accounts, self.root / "inbox")
        self.conn.executemany("INSERT INTO accounts(id,name,type) VALUES(?,?,?)",
                              [("retired-bank", "Old checking", "bank"), ("retired-card", "Old card", "credit")])
        self.conn.commit()
        data = self.build()
        self.assertEqual(data["health"]["data_quality"], {"status": "ok", "warnings": []})
        self.assertNotIn("Assessment incomplete", self.briefing(data))

    def test_configured_missing_bank_or_card_still_warns_even_without_database_row(self):
        tracked = self.accounts + [{"id": "new-bank", "name": "New bank", "type": "bank"},
                                   {"id": "new-card", "name": "New card", "type": "credit"}]
        self.write("accounts.json", {"accounts": tracked})
        data = self.build()
        warnings = data["health"]["data_quality"]["warnings"]
        self.assertTrue(any(text.startswith("New bank: no bank balance") for text in warnings))
        self.assertTrue(any(text.startswith("New card: card settings are missing") for text in warnings))
        self.assertIn("New bank: no bank balance", self.briefing(data))

    def record_transfer(self):
        info = {"type": "transfer", "from": "savings", "to": "checking", "amount_cents": 20000,
                "date": self.recorded[:10]}
        self.conn.execute("INSERT INTO action_status(id,status,data,updated_at) VALUES(?,?,?,?)",
                          ("synthetic-move", "done", json.dumps(info), self.recorded))
        self.conn.commit()
        return {"id": "synthetic-move", "info": info, "updated_at": self.recorded}

    def test_manual_transfer_reconciles_each_leg_and_combined_cash_totals(self):
        self.record_transfer()
        for received, sent in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(received=received, sent=sent):
                self.write("balances.json", {"accounts": {"checking": 700 if received else 500, "savings": 2800 if sent else 3000},
                           "as_of": self.old[:10], "as_of_time": self.old,
                           "as_of_by_account": {"checking": self.new if received else self.old,
                                                "savings": self.new if sent else self.old}})
                h = self.build()["health"]
                events = h["bills"]["events"]
                self.assertEqual({e["account_id"] for e in events},
                                 ({"checking"} if not received else set()) | ({"savings"} if not sent else set()))
                for acct, cents in (("checking", 70000), ("savings", 280000), ("all", 350000)):
                    self.assertEqual(h["projection"]["views"][acct]["days"][0]["expected_cents"], cents)
                self.assertEqual(h["spend"]["periods"][0]["available_cents"], 350000)
                banks = {a["id"]: a for a in self.accounts}
                # Add a future payday to exercise the household 'left before payday' summary too.
                with_payday = {"events": events + [{"date": (self.today + timedelta(days=1)).isoformat(), "name": "Paycheck",
                              "account_id": "checking", "amount_cents": 100000, "kind": "pay", "affects_cash": True,
                              "balance_after_cents": 170000}]}
                balances = config.load_json(self.cfg / "balances.json", {})
                outlook = health.account_outlook(with_payday, balances, banks, None, None, self.today)
                self.assertEqual(outlook["left_before_payday_cents"], 350000)

    def test_transfer_fallback_unknown_observation_and_timezones(self):
        row = self.record_transfer()
        accounts = {a["id"]: a for a in self.accounts}
        cases = [({"as_of_time": self.old}, (True, True)),
                 ({"as_of_time": self.new}, (False, False)),
                 ({"as_of": self.old[:10]}, (True, True)),
                 ({"as_of": self.today.isoformat()}, (False, False)),
                 ({"as_of_time": self.new, "as_of_by_account": {"savings": None}}, (True, False))]
        for balances, expected in cases:
            with self.subTest(balances=balances):
                self.assertEqual(report.transfer_sides(row, balances, [], accounts, self.today), expected)
        row["updated_at"] = "2026-12-03T12:00:00-05:00"
        self.assertEqual(report.transfer_sides(row, {"as_of_by_account": {"savings": "2026-12-03T17:01:00+00:00",
                                                                        "checking": "2026-12-03T16:59:00+00:00"}},
                                              [], accounts, self.today), (False, True))
        # Equal instants are not proof of a newer balance, even with different UTC offsets.
        self.assertEqual(report.transfer_sides(row, {"as_of_by_account": {"savings": "2026-12-03T17:00:00+00:00",
                                                                        "checking": "2026-12-03T12:00:00-05:00"}},
                                              [], accounts, self.today), (True, True))


if __name__ == "__main__":
    unittest.main()
