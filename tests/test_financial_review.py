"""Maintainer review regressions. All households and saved choices are invented."""
import calendar
import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from finlib import brief, db, forecast, health, report
from tests.test_financial_integrity import ACCOUNTS, TODAY, payroll, txn


class PayrollReview(unittest.TestCase):
    def test_twice_monthly_schedule_survives_both_partial_sample_boundaries(self):
        days = []
        for year in (2025, 2026, 2027):
            for month in range(1, 13):
                days += [date(year, month, 15), date(year, month, calendar.monthrange(year, month)[1])]
        for current in map(date.fromisoformat, ("2026-12-03", "2026-12-14", "2026-12-16", "2026-12-20",
                                               "2026-12-30", "2027-01-02", "2027-01-16", "2027-02-16", "2027-03-01")):
            with self.subTest(current=current):
                observed = [day for day in days if day <= current][-40:]
                result = health.paychecks(payroll(observed), current)
                expected = [str(day) for day in days if day > observed[-1] and day >= current][:4]
                self.assertEqual(result["cadence"], "Twice a month")
                self.assertEqual(result["next_dates"], expected)
                self.assertEqual(result["per_year_cents"], 24 * 200000)

    def test_true_biweekly_payroll_is_not_changed_to_calendar_dates(self):
        days = [TODAY - timedelta(days=1 + i * 14) for i in range(20)]
        result = health.paychecks(payroll(days), TODAY)
        self.assertEqual(result["cadence"], "Every 2 weeks")
        self.assertEqual(result["next_dates"][0], str(TODAY + timedelta(days=13)))

    def test_missing_interior_payday_is_not_discarded_as_a_partial_boundary(self):
        days = list(map(date.fromisoformat, ("2026-08-31", "2026-09-15", "2026-09-30",
                                             "2026-10-15", "2026-11-15", "2026-11-30", "2026-12-15")))
        self.assertEqual(health._semimonthly_days(days, date(2026, 12, 20)), [])


class WarningReview(unittest.TestCase):
    def test_configured_apr_including_zero_does_not_need_interest_history(self):
        for apr in (0, 22.5):
            for statements in (0, 1, 2):
                with self.subTest(apr=apr, statements=statements):
                    rows = [txn(f"2026-{11-i:02d}-20", -3000, "card", "Purchase interest", "Fees & Interest")
                            for i in range(statements)]
                    card = {"account_id": "card", "name": "Rewards", "balance": 1000, "purchase_apr": apr,
                            "minimum_due": 50, "autopay_amount": 100}
                    result = health.compute(rows, [], list(ACCOUNTS.values()), [card], {}, {}, TODAY)
                    self.assertFalse(any("interest statements" in w or "APR" in w for w in result["warnings"]))
                    self.assertEqual(result["cards"][0]["apr"], apr)

    def test_missing_apr_is_still_unknown_with_inadequate_interest_evidence(self):
        for statements in (0, 1, 2):
            with self.subTest(statements=statements):
                rows = [txn(f"2026-{11-i:02d}-20", -3000, "card", "Purchase interest", "Fees & Interest")
                        for i in range(statements)]
                result = health.compute(rows, [], list(ACCOUNTS.values()),
                                        [{"account_id": "card", "balance": 1000, "minimum_due": 50}], {}, {}, TODAY)
                self.assertIsNone(result["cards"][0]["apr"])
                self.assertTrue(any("APR" in w for w in result["warnings"]))

    def test_empty_and_inactive_accounts_do_not_create_history_warnings(self):
        accounts = {**ACCOUNTS, "balance-only": {"type": "bank", "name": "Savings"},
                    "extra-folder": {"type": "bank", "name": "Unused inbox"},
                    "old": {"type": "bank", "name": "Closed account"}}
        rows = [txn(TODAY - timedelta(days=i)) for i in range(1, 92)]
        rows += [txn("2025-01-01", account="old")]
        result = forecast.learn(rows, accounts, [], {}, None, TODAY)
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["accounts"]["balance-only"]["observed_days"], 0)

    def test_active_short_history_warning_uses_display_name(self):
        rows = [txn(TODAY - timedelta(days=i)) for i in range(1, 15)]
        result = forecast.learn(rows, ACCOUNTS, [], {}, None, TODAY)
        self.assertEqual(len(result["warnings"]), 1)
        self.assertTrue(result["warnings"][0].startswith("Checking: only 14 days"))
        self.assertEqual(result["accounts"]["chk"]["per_day_cents"], 10000)

    def test_first_transaction_today_warns_about_missing_completed_history(self):
        result = forecast.learn([txn(TODAY)], ACCOUNTS, [], {}, None, TODAY)
        self.assertEqual(result["accounts"]["chk"]["observed_days"], 0)
        self.assertEqual(len(result["warnings"]), 1)
        self.assertTrue(result["warnings"][0].startswith("Checking: only 0 days"))

    def test_brief_deduplicates_quality_health_and_projection_warnings(self):
        result = health.compute([], [], list(ACCOUNTS.values()), [], {}, {}, TODAY)
        result.update(balances={}, warnings=["Check history"], projection={"warnings": ["Check history", "Check rate"]},
                      data_quality={"status": "unknown", "warnings": ["Check history", "Check rate"]})
        text = brief.render({"health": result, "accounts": list(ACCOUNTS.values())}, {"connected": False}, [], None,
                            TODAY, datetime(2026, 12, 3, 12))
        self.assertEqual(text.count("WARNING: Check history"), 1)
        self.assertEqual(text.count("WARNING: Check rate"), 1)


class SavedActionReview(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cfg = Path(self.temp.name)
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(db.SCHEMA)
        self.accounts = [{"id": "A", "name": "Checking", "type": "bank"}]
        self.set_accounts(self.accounts)
        self.write("balances", {"as_of": str(TODAY), "accounts": {"A": 10000}})
        self.write("cards", {"cards": []})
        self.write("profile", {})

    def write(self, name, value):
        (self.cfg / (name + ".json")).write_text(json.dumps(value), encoding="utf-8")

    def set_accounts(self, accounts):
        self.write("accounts", {"accounts": accounts})
        for account in accounts:
            self.conn.execute("INSERT OR IGNORE INTO accounts(id,name,type) VALUES(?,?,?)",
                              (account["id"], account["name"], account["type"]))

    def add_rows(self, rows):
        for row in rows:
            self.conn.execute("INSERT INTO transactions(uid,account_id,date,description,merchant,merchant_key,amount_cents,category,kind) "
                              "VALUES(?,?,?,?,?,?,?,?,?)", (str(self.conn.total_changes), row["account_id"], row["date"],
                              row["description"], row["merchant"], row["merchant_key"], row["amount_cents"], row["category"], row["kind"]))

    def subscriptions(self, account="A"):
        self.add_rows([txn(f"2026-{month:02d}-{day:02d}", -amount, account, merchant, "Streaming & Media")
                       for month in (9, 10, 11)
                       for day, merchant, amount in ((1, "Netflix", 1599), (5, "Hulu", 1899), (20, "Hulu", 999))])

    def cancel(self, key):
        self.conn.execute("INSERT OR REPLACE INTO recurring_status VALUES(?,?,?,?)", (key, "cancel", "", str(TODAY)))

    def mark(self, aid, status="done", until=None):
        self.conn.execute("INSERT OR REPLACE INTO action_status VALUES(?,?,?,?,?)",
                          (aid, status, until, json.dumps({"title": "Saved cancellation"}), str(TODAY)))

    def result(self):
        with patch("finlib.report.date", wraps=date) as clock, \
                patch("finlib.report.datetime", wraps=datetime, create=True) as time:
            clock.today.return_value = TODAY
            time.now.return_value = datetime(2026, 12, 3, 12)
            return report.build(self.conn, config_dir=self.cfg)

    def cancellations(self):
        return [action for action in self.result()["health"]["actions"] if action["kind"] == "cancel"]

    def test_legacy_merchant_and_amount_customizations_survive(self):
        self.subscriptions()
        for key in ("netflix", "hulu|1899"):
            self.cancel(key)
        self.write("today", {"items": {"cancel:netflix": {"title": "Custom Netflix", "group": "now"},
                                      "cancel:hulu|1899": {"title": "Custom Hulu", "group": "now"}}})
        actions = self.cancellations()
        self.assertEqual({a["title"] for a in actions}, {"Custom Netflix", "Custom Hulu"})
        self.assertEqual({a["group"] for a in actions}, {"now"})
        self.assertTrue(all("|account:A" in a["id"] for a in actions))

    def test_legacy_done_and_snooze_marks_hide_actions_and_keep_undo_ids(self):
        self.subscriptions()
        for key in ("netflix", "hulu|1899"):
            self.cancel(key)
        self.mark("cancel:netflix")
        self.mark("cancel:hulu|1899", "later", "2026-12-10")
        result = self.result()["health"]
        self.assertFalse(any(a["kind"] == "cancel" for a in result["actions"]))
        self.assertEqual({a["id"] for a in result["actions_hidden"]}, {"cancel:netflix", "cancel:hulu|1899"})
        self.conn.execute("DELETE FROM action_status WHERE id=?", ("cancel:netflix",))
        self.assertEqual(len(self.cancellations()), 1)

    def test_expired_legacy_snooze_does_not_hide_action(self):
        self.subscriptions()
        self.cancel("netflix")
        self.mark("cancel:netflix", "later", str(TODAY))
        self.assertEqual(len(self.cancellations()), 1)

    def test_explicit_current_ids_override_legacy_copy_and_done_mark(self):
        self.subscriptions()
        self.cancel("netflix")
        current = "cancel:netflix|account:A"
        self.write("today", {"items": {"cancel:netflix": {"title": "Old wording", "group": "now"},
                                      current: {"title": "New wording", "group": "spending"}}})
        self.mark("cancel:netflix")
        self.mark(current, "later", str(TODAY))
        result = self.result()["health"]
        action = next(a for a in result["actions"] if a["kind"] == "cancel")
        self.assertEqual((action["title"], action["group"]), ("New wording", "spending"))
        self.assertEqual(result["actions_hidden"], [])

    def test_ambiguous_legacy_copy_and_status_are_not_applied_to_two_accounts(self):
        self.set_accounts(self.accounts + [{"id": "B", "name": "Other checking", "type": "bank"}])
        self.subscriptions("A")
        self.subscriptions("B")
        for account in ("A", "B"):
            self.cancel("netflix|account:" + account)
        self.write("today", {"items": {"cancel:netflix": {"title": "Ambiguous wording", "group": "now"}}})
        self.mark("cancel:netflix")
        actions = self.cancellations()
        self.assertEqual(len(actions), 2)
        self.assertTrue(all(a["title"] != "Ambiguous wording" and a["group"] == "spending" for a in actions))

    def test_configured_household_with_balance_only_account_can_have_clean_verdict(self):
        self.set_accounts(self.accounts + [{"id": "saving", "name": "Savings", "type": "bank"},
                                          {"id": "card", "name": "Rewards", "type": "credit"}])
        self.conn.execute("INSERT INTO accounts(id,name,type) VALUES('extra-folder','Unused inbox','bank')")
        rows = [txn(TODAY - timedelta(days=i), -500, "A") for i in range(1, 215)]
        rows += [txn(day, 200000, "A", "Employer PAYROLL", "Income", "income")
                 for day in ("2026-09-15", "2026-09-30", "2026-10-15", "2026-10-31", "2026-11-15", "2026-11-30")]
        self.add_rows(rows)
        self.write("balances", {"as_of": str(TODAY), "accounts": {"A": 10000, "saving": 10000}})
        self.write("cards", {"cards": [{"account_id": "card", "name": "Rewards", "balance": 100,
                                        "credit_line": 10000, "purchase_apr": 22, "minimum_due": 25,
                                        "due_date": "2026-12-10", "autopay_amount": 100,
                                        "autopay_date": "2026-12-10", "pay_from": "A"}]})
        result = self.result()
        h = result["health"]
        self.assertEqual(h["warnings"], [])
        self.assertEqual(h["projection"]["warnings"], [])
        self.assertEqual(h.get("data_quality", {"status": "ok"})["status"], "ok")
        self.assertEqual(h.get("data_quality", {}).get("warnings", []), [])
        text = brief.render(result, {"connected": False}, [], None, TODAY, datetime(2026, 12, 3, 12))
        self.assertNotIn("WARNING:", text)
        self.assertNotIn("Assessment incomplete", text)


if __name__ == "__main__":
    unittest.main()
