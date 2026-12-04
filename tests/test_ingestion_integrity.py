"""Regression cases for source identity and lossless imports; all data is synthetic."""
import hashlib
import http.client
import json
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

from finlib import db, importer, server, simplefin
from finlib.parsers import RawTxn, UnknownFormat, parse_file, parse_money


TODAY = date(2026, 12, 3)


def bank_tx(tx_id, day="2026-12-01", merchant="Coffee Shop", cents=-500):
    return {"id": tx_id, "date": day, "description": merchant, "amount_cents": cents, "payee": None}


def bank_account(transactions, **kwargs):
    return {"id": "remote-a", "org": "Example Bank", "name": "Checking", "currency": "USD",
            "transactions": transactions, **kwargs}


class IngestionIntegrity(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        for account in ("a", "b"):
            self.conn.execute("INSERT INTO accounts(id, name, type) VALUES(?, ?, 'bank')", (account, account))

    def csv(self, rows, account="a"):
        return importer.insert_transactions(self.conn, account, rows, "Checking/export.csv")

    def sync(self, rows, account="a", **kwargs):
        return simplefin.import_account(self.conn, account, bank_account(rows, **kwargs), {}, TODAY)

    def rows(self):
        return [dict(row) for row in self.conn.execute("SELECT account_id, description, amount_cents FROM transactions ORDER BY id")]

    def test_same_amount_different_merchants_survive_in_both_import_orders(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.assertEqual(self.sync([bank_tx("parking", "2026-12-03", "Parking Garage")])["added"], 1)
        self.sync([bank_tx("book", "2026-12-01", "Book Shop")], account="b")
        self.assertEqual(self.csv([RawTxn("2026-12-02", "Flower Shop", -500)], account="b"), 1)
        self.assertEqual(len(self.rows()), 4)

    def test_matched_csv_source_cannot_hide_a_new_bank_transaction_on_later_sync(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        first = bank_tx("one")
        self.assertEqual(self.sync([first])["added"], 0)
        self.assertEqual(self.sync([bank_tx("two", "2026-12-02")])["added"], 1)
        self.assertEqual(self.sync([first, bank_tx("two", "2026-12-02")])["added"], 0)
        self.assertEqual(len(self.rows()), 2)

    def test_matched_bank_source_cannot_hide_new_csv_row(self):
        self.sync([bank_tx("one")])
        first = RawTxn("2026-12-01", "Coffee Shop", -500)
        self.assertEqual(self.csv([first]), 0)
        self.assertEqual(self.csv([first, RawTxn("2026-12-02", "Coffee Shop", -500)]), 1)
        self.assertEqual(len(self.rows()), 2)

    def test_ambiguous_candidate_matches_are_kept(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)] * 2)
        self.assertEqual(self.sync([bank_tx("unknown")])["added"], 1)
        self.assertEqual(len(self.rows()), 3)

    def test_known_merchant_posting_date_drift_is_still_reconciled(self):
        self.csv([RawTxn("2026-11-29", "NETFLIX.COM", -1799)])
        self.assertEqual(self.sync([bank_tx("netflix", "2026-12-01", "Netflix", -1799)])["added"], 0)
        self.assertEqual(len(self.rows()), 1)

    def test_bank_transaction_correction_updates_existing_row(self):
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one", "2026-12-02", "Corrected Coffee Shop", -600)])
        self.assertEqual(self.rows(), [{"account_id": "a", "description": "Corrected Coffee Shop", "amount_cents": -600}])

    def test_bank_correction_updates_amount_and_date_on_csv_linked_row(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one", "2026-12-02", "Corrected Coffee Shop", -600)])
        row = self.conn.execute("SELECT date, amount_cents FROM transactions").fetchone()
        self.assertEqual(tuple(row), ("2026-12-02", -600))
        self.assertEqual(len(self.rows()), 1)

    def test_refreshed_csv_reuses_corrected_identity_without_losing_extra_occurrences(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one", "2026-12-02", "Corrected Coffee Shop", -600)])
        corrected = RawTxn("2026-12-02", "Coffee Shop", -600)
        self.assertEqual(self.csv([corrected]), 0)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.csv([corrected, corrected]), 1)
        self.assertEqual(len(self.rows()), 2)

    def test_remapping_moves_history_outside_current_fetch_window(self):
        self.sync([bank_tx("old", "2026-01-01"), bank_tx("new")])
        self.sync([bank_tx("new")], account="b")
        self.assertEqual([row["account_id"] for row in self.rows()], ["b", "b"])
        self.assertEqual(self.sync([bank_tx("new")], account="b")["added"], 0)

    def test_remapping_preserves_independently_imported_csv_history(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one")], account="b")
        self.assertEqual([row["account_id"] for row in self.rows()], ["a", "b"])

    def test_remapping_a_bank_row_later_linked_to_csv_does_not_conflict(self):
        self.sync([bank_tx("one")])
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")], account="b")
        self.assertEqual([row["account_id"] for row in self.rows()], ["a", "b"])

    def test_remapping_shared_history_away_and_back_rejoins_original_csv(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        for _ in range(2):
            self.sync([bank_tx("one")], account="b")
            self.sync([bank_tx("one")], account="a")
            self.assertEqual(self.rows(), [{"account_id": "a", "description": "Coffee Shop", "amount_cents": -500}])

    def test_remap_round_trip_preserves_independent_csv_in_both_accounts(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one")], account="b")
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)], account="b")
        self.sync([bank_tx("one")], account="a")
        self.sync([bank_tx("one")], account="b")
        self.assertEqual([row["account_id"] for row in self.rows()], ["a", "b"])

    def test_remap_back_keeps_corrected_csv_alias_outside_fetch_window(self):
        self.csv([RawTxn("2026-12-01", "Coffee Shop", -500)])
        self.sync([bank_tx("one")])
        self.sync([bank_tx("one", "2026-12-02", "Coffee Shop", -600)], account="b")
        self.sync([], account="a")
        self.assertEqual(self.csv([RawTxn("2026-12-02", "Coffee Shop", -600)]), 0)
        self.assertEqual(len(self.rows()), 1)

    def test_protocol_scopes_prevent_account_and_transaction_id_collisions(self):
        payload = {"accounts": [
            {"id": "checking", "conn_id": connection, "name": "Checking", "currency": "USD",
             "transactions": [{"id": "1", "posted": 1796083200, "description": connection, "amount": amount}]}
            for connection, amount in (("connection-one", "-12.00"), ("connection-two", "-99.00"))]}
        accounts, _ = simplefin.normalize(payload)
        self.assertNotEqual(simplefin._identity(accounts[0]), simplefin._identity(accounts[1]))
        self.assertNotEqual(simplefin._choice_id(accounts[0]), simplefin._choice_id(accounts[1]))
        for target, account in zip(("a", "b"), accounts):
            self.assertEqual(simplefin.import_account(self.conn, target, account, {}, TODAY)["added"], 1)
        self.assertEqual([row["amount_cents"] for row in self.rows()], [-1200, -9900])

    def test_v1_account_identity_is_scoped_to_organization(self):
        accounts, _ = simplefin.normalize({"accounts": [
            {"id": "checking", "name": "Checking", "org": {"domain": organization}}
            for organization in ("one.example", "two.example")]})
        self.assertNotEqual(simplefin._identity(accounts[0]), simplefin._identity(accounts[1]))

    def test_non_usd_feed_is_rejected_before_transactions_are_imported(self):
        for currency in ("EUR", "CAD", "", "https://example.test/points"):
            with self.subTest(currency=currency), self.assertRaises(simplefin.SimpleFinError):
                self.sync([bank_tx(currency)], currency=currency)
        self.assertEqual(self.rows(), [])

    def test_existing_bank_uid_is_adopted_without_duplication(self):
        self.sync([bank_tx("one")])
        legacy = hashlib.sha1(b"sfin|remote-a|one").hexdigest()
        self.conn.execute("DELETE FROM transaction_sources")
        self.conn.execute("UPDATE transactions SET uid = ?", (legacy,))
        account = bank_account([bank_tx("one")], source_identity='sf:["v2","conn","remote-a"]')
        self.assertEqual(simplefin.import_account(self.conn, "a", account, {}, TODAY)["added"], 0)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(self.conn.execute("SELECT account_identity FROM transaction_sources").fetchone()[0], account["source_identity"])

    def test_unambiguous_legacy_mapping_upgrades_and_ambiguous_mapping_does_not_guess(self):
        one = {"id": "checking", "source_identity": "scope-one", "id_is_unique": True}
        mapping = {"checking": {"account": "a"}}
        simplefin._prepare_mapping(mapping, [one], {})
        self.assertEqual(mapping["scope-one"]["account"], "a")
        ambiguous = [{**one, "id_is_unique": False}, {**one, "source_identity": "scope-two", "id_is_unique": False}]
        mapping = {"checking": {"account": "a"}}
        simplefin._prepare_mapping(mapping, ambiguous, {})
        self.assertIsNone(mapping["scope-one"]["account"])
        self.assertIsNone(mapping["scope-two"]["account"])


class CsvValidation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def file(self, content):
        path = self.root / "statement.csv"
        path.write_text(content, encoding="utf-8")
        return path

    def test_malformed_rows_reject_the_whole_file_with_row_diagnostics(self):
        path = self.file("Date,Description,Amount\n2026-12-01,Valid,-12.00\n2026-12-02,Bill,not-money\ninvalid-date,Rent,-100\n")
        with self.assertRaisesRegex(UnknownFormat, "row 3: invalid or missing amount; row 4: invalid or missing date"):
            parse_file(path, "bank")

    def test_invalid_debit_does_not_become_zero(self):
        path = self.file("Transaction Date,Description,Debit,Credit\n2026-12-01,Rent,invalid,\n")
        with self.assertRaisesRegex(UnknownFormat, "invalid or missing amount"):
            parse_file(path, "credit")

    def test_malformed_quotes_do_not_merge_transaction_rows(self):
        path = self.file('Date,Description,Amount\n2026-12-01,"Unclosed merchant,-12.00\n')
        with self.assertRaisesRegex(UnknownFormat, "Malformed CSV"):
            parse_file(path, "bank")

    def test_unquoted_thousands_separator_is_not_imported_as_one_dollar(self):
        path = self.file("Date,Description,Amount\n2026-12-01,Rent,1,000.00\n")
        with self.assertRaisesRegex(UnknownFormat, "more fields than the header"):
            parse_file(path, "bank")

    def test_generic_parser_does_not_silently_fall_back_to_unused_date_column(self):
        path = self.file("Transaction Date,Posted Date,Description,Amount\ninvalid,2026-12-01,Rent,-1000\n")
        with self.assertRaisesRegex(UnknownFormat, "invalid or missing date"):
            parse_file(path, "bank")

    def test_empty_statement_is_not_marked_successful(self):
        with self.assertRaisesRegex(UnknownFormat, "No valid transaction"):
            parse_file(self.file("Date,Description,Amount\n"), "bank")

    def test_refund_only_card_export_requires_explicit_convention(self):
        path = self.file("Date,Description,Amount\n2026-12-01,Merchant refund,12.00\n2026-12-02,Other refund,20.00\n")
        with self.assertRaisesRegex(UnknownFormat, "amount sign is ambiguous"):
            parse_file(path, "credit")
        _, rows = parse_file(path, "credit", amount_sign=1)
        self.assertEqual([row.amount_cents for row in rows], [1200, 2000])

    def test_merchant_payment_word_is_not_evidence_of_card_repayment(self):
        for description in ("HOSPITAL PAYMENT", "INSURANCE AUTOPAY", "AUTOMATIC PAYMENT TO MERCHANT"):
            path = self.file(f"Date,Description,Amount\n2026-12-01,{description},100.00\n2026-12-02,GROCERY,50.00\n")
            with self.subTest(description=description), self.assertRaisesRegex(UnknownFormat, "amount sign is ambiguous"):
                parse_file(path, "credit")

    def test_explicit_positive_purchase_convention(self):
        path = self.file("Date,Description,Amount\n2026-12-01,Merchant,12.00\n")
        self.assertEqual(parse_file(path, "credit", amount_sign=-1)[1][0].amount_cents, -1200)

    def test_nonfinite_money_is_invalid(self):
        for value in ("NaN", "Infinity", "-Infinity", "1E99999"):
            with self.subTest(value=value):
                self.assertIsNone(parse_money(value))

    def test_partial_file_is_not_recorded_and_can_be_retried(self):
        inbox = self.root / "inbox" / "Checking"
        inbox.mkdir(parents=True)
        config = self.root / "accounts.json"
        config.write_text(json.dumps({"accounts": [{"id": "a", "name": "A", "type": "bank", "folder": "Checking"}]}))
        path = inbox / "statement.csv"
        path.write_text("Date,Description,Amount\n2026-12-01,Coffee,-5\n2026-12-02,Rent,bad\n")
        with closing(db.connect(self.root / "test.db")) as conn:
            result = importer.import_inbox(conn, inbox.parent, config, self.root / "rules.json")
            self.assertEqual(result[0]["status"], "error")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0], 0)
            path.write_text(path.read_text().replace(",bad", ",-900"))
            self.assertEqual(importer.import_inbox(conn, inbox.parent, config, self.root / "rules.json")[0]["added"], 2)

    def test_identical_files_in_different_accounts_are_independently_imported(self):
        accounts = []
        for account in ("a", "b"):
            folder = self.root / "inbox" / account
            folder.mkdir(parents=True)
            (folder / "export.csv").write_text("Date,Description,Amount\n2026-12-01,Monthly fee,-5\n")
            accounts.append({"id": account, "name": account, "type": "bank", "folder": account})
        config = self.root / "accounts.json"
        config.write_text(json.dumps({"accounts": accounts}))
        with closing(db.connect(self.root / "test.db")) as conn:
            result = importer.import_inbox(conn, self.root / "inbox", config, self.root / "rules.json")
            self.assertEqual([row["added"] for row in result], [1, 1])
            again = importer.import_inbox(conn, self.root / "inbox", config, self.root / "rules.json")
            self.assertTrue(all(row["status"] == "already imported" for row in again))


class BalanceRemapSafety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = Path(self.temp.name)
        self.accounts = [{"id": key, "name": key.upper(), "type": "bank", "folder": key} for key in ("a", "b", "c")]
        self.write("accounts.json", {"accounts": self.accounts})
        self.write("cards.json", {"cards": []})
        self.write("balances.json", {"accounts": {}})
        self.sf = bank_account([], source_identity="sf:test", balance_cents=100000,
                               available_cents=100000, balance_date="2026-12-03T09:00:00", pending=[])

    def write(self, name, value):
        (self.cfg / name).write_text(json.dumps(value), encoding="utf-8")

    def read(self, name):
        return json.loads((self.cfg / name).read_text(encoding="utf-8"))

    def apply(self, target, entry):
        simplefin._apply_balances(self.cfg, [(self.sf, next(a for a in self.accounts if a["id"] == target), entry)], TODAY)

    def test_provenance_matched_old_balance_is_invalidated_on_remap(self):
        self.apply("a", {})
        self.apply("b", {"previous_account": "a"})
        balances = self.read("balances.json")
        self.assertEqual(balances["accounts"], {"b": 1000})
        self.assertEqual(balances["source_by_account"], {"b": {"source": "SimpleFIN", "identity": "sf:test"}})
        self.assertEqual(balances["remap_warnings"], {})

    def test_manual_and_other_provider_balances_survive_remap(self):
        for origin in ({"source": "you"}, {"source": "SimpleFIN", "identity": "different-provider"}):
            with self.subTest(origin=origin):
                self.write("balances.json", {"accounts": {"a": 500}, "source_by_account": {"a": origin}})
                self.apply("b", {"previous_account": "a"})
                balances = self.read("balances.json")
                self.assertEqual(balances["accounts"], {"a": 500, "b": 1000})
                self.assertEqual(balances["remap_warnings"], {})

    def test_legacy_balance_is_preserved_with_persistent_status_warning(self):
        self.write("balances.json", {"accounts": {"a": 500}})
        self.apply("b", {"previous_account": "a"})
        self.apply("b", {})
        balances = self.read("balances.json")
        self.assertEqual(balances["accounts"]["a"], 500)
        self.assertIn("Confirm a current balance", balances["remap_warnings"]["a"])
        with closing(db.connect(":memory:")) as conn:
            status = simplefin.status(conn, self.cfg / "data", self.cfg)
        self.assertTrue(any(message["code"] == "account.remap" for message in status["messages"]))

    def test_known_old_card_balance_is_invalidated_without_deleting_terms(self):
        self.accounts = [{"id": key, "name": key.upper(), "type": "credit", "folder": key} for key in ("a", "b")]
        self.write("accounts.json", {"accounts": self.accounts})
        self.write("cards.json", {"cards": [{"account_id": key, "balance": 200, "purchase_apr": 25} for key in ("a", "b")]})
        self.apply("a", {})
        self.apply("b", {"previous_account": "a"})
        old, current = self.read("cards.json")["cards"]
        self.assertIsNone(old["balance"])
        self.assertEqual(old["purchase_apr"], 25)
        self.assertTrue(old["balance_reconfirmation_required"])
        self.assertEqual(current["balance_identity"], "sf:test")
        self.assertEqual(current["balance"], 1000)
        self.assertIn("balance is unknown", self.read("balances.json")["remap_warnings"]["a"])
        with closing(db.connect(":memory:")) as conn:
            status = simplefin.status(conn, self.cfg / "data", self.cfg)
        self.assertTrue(any("balance is unknown" in message["msg"] for message in status["messages"]))

    def test_manual_balance_confirmation_clears_only_confirmed_account_warning(self):
        self.write("balances.json", {"accounts": {"a": 500, "b": 1000},
                   "source_by_account": {"a": {"source": "SimpleFIN", "identity": "old"},
                                         "b": {"source": "SimpleFIN", "identity": "other"}},
                   "remap_warnings": {"a": "Confirm A", "b": "Confirm B"}})
        database = self.cfg / "data" / "test.db"
        with closing(db.connect(database)) as conn:
            importer.sync_accounts(conn, self.accounts, self.cfg / "inbox")
            conn.commit()
        handler = server.make_handler(database, self.cfg / "rules.json", self.cfg / "dashboard", False, self.cfg)
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
            try:
                connection.request("POST", "/api/balances", json.dumps({"accounts": {"a": 550}}),
                                   {"Content-Type": "application/json", "X-Finances": "1"})
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                self.assertTrue(json.loads(response.read())["ok"])
            finally:
                connection.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            worker.join(timeout=5)
        balances = self.read("balances.json")
        self.assertEqual(balances["source_by_account"]["a"], {"source": "you"})
        self.assertEqual(balances["source_by_account"]["b"], {"source": "SimpleFIN", "identity": "other"})
        self.assertEqual(balances["remap_warnings"], {"b": "Confirm B"})

    def test_legacy_card_balance_is_not_deleted_without_provenance(self):
        self.write("cards.json", {"cards": [{"account_id": "a", "balance": 200, "purchase_apr": 25}]})
        self.apply("b", {"previous_account": "a"})
        self.assertEqual(self.read("cards.json")["cards"][0]["balance"], 200)
        self.assertIn("a", self.read("balances.json")["remap_warnings"])

    def test_repeated_mapping_edits_keep_original_previous_destination(self):
        simplefin.save_map(self.cfg, {"remote-a": {"account": "a"}})
        simplefin.set_matches(self.cfg, {"remote-a": "b"})
        simplefin.set_matches(self.cfg, {"remote-a": "c"})
        self.assertEqual(simplefin.load_map(self.cfg)["remote-a"]["previous_account"], "a")

    def test_sync_result_surfaces_legacy_remap_warning(self):
        self.write("balances.json", {"accounts": {"a": 500}})
        simplefin.save_map(self.cfg, {"remote-a": {"account": "b", "previous_account": "a"}})
        payload = {"accounts": [{"id": "remote-a", "conn_id": "connection", "name": "Checking", "currency": "USD",
                                 "balance": "1000", "balance-date": 1796256000, "transactions": []}]}
        with closing(db.connect(":memory:")) as conn, patch.object(simplefin, "load_access", return_value="synthetic-offline-access"):
            result = simplefin.sync(conn, self.cfg / "data", self.cfg, self.cfg / "rules.json", today=TODAY,
                                    fetcher=lambda *args: payload)
        self.assertTrue(any(message["code"] == "account.remap" for message in result["messages"]))


if __name__ == "__main__":
    unittest.main()
