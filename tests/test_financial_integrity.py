"""Regressions for money availability and incomplete financial evidence. Synthetic data only."""
import sqlite3
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from finlib import actions, brief, budget, db, forecast, health, recurring, report


TODAY = date(2026, 12, 3)
ACCOUNTS = {"chk": {"id": "chk", "name": "Checking", "type": "bank"},
            "card": {"id": "card", "name": "Card", "type": "credit"}}


def txn(day, cents=-10000, account="chk", merchant="Shop", category="Groceries", kind="spend"):
    return {"date": str(day), "amount_cents": cents, "account_id": account,
            "merchant": merchant, "merchant_key": merchant.lower().replace(" ", "-"),
            "description": merchant, "category": category, "kind": kind}


def payroll(days, amount=200000, employer="Employer PAYROLL"):
    return [txn(d, amount, merchant=employer, category="Income", kind="income") for d in days]


class EvidenceCoverage(unittest.TestCase):
    def test_forty_days_are_not_diluted_by_fifty_one_missing_days(self):
        rows = [txn(TODAY - timedelta(days=i)) for i in range(1, 41)]
        model = forecast.learn(rows, ACCOUNTS, [], {}, None, TODAY)
        self.assertEqual(model["days"], 40)
        self.assertEqual(model["accounts"]["chk"]["per_day_cents"], 10000)
        self.assertEqual(model["accounts"]["chk"]["by_weekday"], [10000] * 7)
        self.assertTrue(model["warnings"])

    def test_new_account_does_not_inherit_old_accounts_zero_days(self):
        accts = {**ACCOUNTS, "new": {"type": "bank"}}
        rows = [txn(TODAY - timedelta(days=i)) for i in range(1, 92)]
        rows += [txn(TODAY - timedelta(days=i), account="new") for i in range(1, 15)]
        model = forecast.learn(rows, accts, [], {}, None, TODAY)
        self.assertEqual(model["accounts"]["new"]["observed_days"], 14)
        self.assertEqual(model["accounts"]["new"]["per_day_cents"], 10000)
        self.assertEqual(model["accounts"]["all"]["per_day_cents"], 20000)

    def test_missing_history_is_explicit(self):
        model = forecast.learn([], ACCOUNTS, [], {}, None, TODAY)
        self.assertEqual(model["days"], 0)
        self.assertEqual(model["warnings"], [])  # A balance-only account has no spending model to warn about.
        self.assertEqual(forecast.habits(model), {})

    def test_monthly_budget_does_not_divide_one_month_by_three(self):
        rows = [txn(date(2026, 11, 1) + timedelta(days=i)) for i in range(30)]
        result = budget.monthly(rows, [], [], ACCOUNTS, 500000, {}, TODAY)
        self.assertEqual(result["history_days"], 30)
        self.assertTrue(result["history_limited"])
        self.assertGreater(result["usual_total_cents"], 290000)

    def test_one_interest_statement_does_not_become_three(self):
        rows = [txn("2026-11-20", -3000, "card", "Purchase interest", "Fees & Interest")]
        card = health.card_table([{"account_id": "card", "balance": 1000, "minimum_due": 50}], rows, TODAY)[0]
        self.assertEqual(card["monthly_interest_cents"], 3000)
        self.assertEqual(card["interest_observations"], 1)
        self.assertTrue(card["interest_history_limited"])
        self.assertIsNone(card["apr"])

    def test_zero_apr_is_a_known_rate(self):
        self.assertEqual(health.payoff(100000, 0, 10000), {"months": 10, "interest_cents": 0, "status": "ok"})
        self.assertEqual(health.payoff(100001, 0, 10000)["months"], 11)

    def test_stale_account_does_not_backdate_fresh_account(self):
        accounts = {"fresh": {"type": "bank"}, "stale": {"type": "bank"}}
        rows = [txn(TODAY - timedelta(days=i), -1000, account) for account in accounts for i in range(1, 41)]
        model = forecast.learn(rows, accounts, [], {}, None, TODAY)
        balances = {"accounts": {"fresh": 1000, "stale": 1000}, "as_of": "2026-12-01",
                    "as_of_by_account": {"fresh": "2026-12-03T08:00:00", "stale": "2026-12-01T08:00:00"}}
        views = forecast.project(model, [], balances, accounts, TODAY)["views"]
        self.assertEqual(views["fresh"]["days"][0]["expected_cents"], 100000)
        self.assertEqual(views["stale"]["days"][0]["expected_cents"], 98000)
        self.assertEqual(views["all"]["days"][0]["expected_cents"], 198000)
        self.assertEqual(views["all"]["days"][1]["expected_cents"], 196000)

    def test_pending_matching_uses_its_own_accounts_date(self):
        events = [{"account_id": account, "date": "2026-12-06", "kind": "bill", "name": "Bill",
                   "affects_cash": True, "amount_cents": -10000} for account in ("fresh", "stale")]
        balances = {"accounts": {"fresh": 900, "stale": 900}, "posted": {"fresh": 1000, "stale": 1000},
                    "as_of": "2026-12-01", "as_of_by_account": {"fresh": "2026-12-03", "stale": "2026-12-01"},
                    "pending": [{"account_id": account, "amount_cents": -10000} for account in ("fresh", "stale")]}
        health.mark_in_balance(events, balances)
        self.assertTrue(events[0].get("in_balance"))
        self.assertFalse(events[1].get("in_balance"))

    def test_explicit_unknown_account_date_does_not_use_another_accounts_date(self):
        event = {"account_id": "chk", "date": str(TODAY), "kind": "bill", "name": "Bill",
                 "affects_cash": True, "amount_cents": -10000}
        balances = {"accounts": {"chk": 900}, "posted": {"chk": 1000}, "as_of": str(TODAY),
                    "as_of_by_account": {"chk": None}, "pending": [{"account_id": "chk", "amount_cents": -10000}]}
        health.mark_in_balance([event], balances)
        self.assertFalse(event.get("in_balance"))

    def test_brief_surfaces_financial_warnings_without_other_batches(self):
        h = health.compute([], [], list(ACCOUNTS.values()), [], {}, {}, TODAY)
        h.update(balances={}, projection={"warnings": ["Short observed history."]}, warnings=["Income unconfirmed."])
        text = brief.render({"health": h, "accounts": list(ACCOUNTS.values())}, {"connected": False}, [], None,
                            TODAY, datetime(2026, 12, 3, 12))
        self.assertIn("WARNING: Income unconfirmed.", text)
        self.assertIn("WARNING: Short observed history.", text)


class PayrollSchedules(unittest.TestCase):
    def test_old_large_employer_cannot_displace_current_employer(self):
        rows = payroll(["2025-01-15", "2025-02-15", "2025-03-15", "2025-04-15"], 500000, "Old PAYROLL")
        rows += payroll(["2026-10-15", "2026-11-15"], 400000, "New PAYROLL")
        pay = health.paychecks(rows, TODAY)
        self.assertEqual(pay["source"], "New PAYROLL")
        self.assertEqual(pay["per_month_cents"], 400000)

    def test_expired_and_single_paychecks_are_not_future_income(self):
        self.assertIsNone(health.paychecks(payroll(["2025-01-15", "2025-02-15"]), TODAY))
        self.assertIsNone(health.paychecks(payroll(["2026-11-30"]), TODAY))

    def test_semimonthly_is_24_paychecks_not_26(self):
        rows = payroll(["2026-09-15", "2026-09-30", "2026-10-15", "2026-10-31", "2026-11-15", "2026-11-30"])
        pay = health.paychecks(rows, TODAY)
        self.assertEqual(pay["cadence"], "Twice a month")
        self.assertEqual(pay["next_dates"][:2], ["2026-12-15", "2026-12-31"])
        self.assertEqual(pay["per_year_cents"], 4800000)
        bills = health.upcoming_bills([], [], ACCOUNTS, {"accounts": {"chk": 0}}, pay, TODAY)
        self.assertEqual([e["date"] for e in bills["events"]][:2], ["2026-12-15", "2026-12-31"])

    def test_month_end_anchor_survives_february(self):
        got = list(health._occurrences(date(2027, 1, 31), "Monthly", date(2027, 2, 1), date(2027, 4, 30)))
        self.assertEqual(got, [date(2027, 2, 28), date(2027, 3, 31), date(2027, 4, 30)])


class ManualMinimums(unittest.TestCase):
    def make(self, due="2026-12-04", **extra):
        cfg = {"account_id": "card", "name": "Card", "balance": 1000, "minimum_due": 50,
               "due_date": due, "autopay_amount": None, **extra}
        card = health.card_table([cfg], [], TODAY)[0]
        balances = {"as_of": str(TODAY), "accounts": {"chk": 500}}
        bills = health.upcoming_bills([card], [], ACCOUNTS, balances, None, TODAY)
        return card, balances, bills

    def test_known_minimum_reduces_available_money(self):
        card, balances, bills = self.make()
        period = budget.pay_periods(bills, balances, ACCOUNTS, None, TODAY)["periods"][0]
        self.assertEqual((period["reserved_cents"], period["available_cents"]), (5000, 45000))

    def test_reserve_reduces_projection_once_with_known_source(self):
        card, balances, bills = self.make(pay_from="chk")
        model = forecast.learn([], ACCOUNTS, [], {}, None, TODAY)
        projected = forecast.project(model, bills["events"], balances, ACCOUNTS, TODAY)
        for key in ("chk", "all"):
            self.assertEqual(projected["views"][key]["days"][1]["expected_cents"], 45000)
            self.assertEqual(projected["views"][key]["days"][2]["expected_cents"], 45000)

    def test_overdue_minimum_remains_unconfirmed_until_specific_statement_paid(self):
        card, balances, bills = self.make("2026-12-02")
        obligation = next(e for e in bills["events"] if e.get("reserve_cents"))
        self.assertTrue(obligation["overdue"])
        self.assertEqual(obligation["payment_status"], "unconfirmed")
        h = {"bills": bills, "cards": [card], "debt": {"total_cents": 100000, "limits_cents": 0, "monthly_interest_cents": 0}}
        acts = actions.build(h, ACCOUNTS, {}, balances, [], {}, TODAY)
        reminder = next(a for a in acts if a["id"].startswith("minimum:"))
        self.assertEqual(reminder["due"], str(TODAY))
        self.assertIn("confirm", reminder["title"].lower())
        acknowledged = self.make("2026-12-02", minimum_paid_for="2026-12-02")[2]
        self.assertTrue(any(e.get("reserve_cents") for e in acknowledged["events"]))
        self.assertEqual(acknowledged["events"][0]["payment_status"], "confirmed_pending_clear")
        self.assertFalse(acknowledged["events"][0]["overdue"])
        paid = self.make("2026-12-02", minimum_paid_for="2026-12-02", pay_from="chk",
                         minimum_payment_cleared_for="2026-12-02", minimum_payment_cleared_at="2026-12-02")[2]
        self.assertFalse(any(e.get("reserve_cents") for e in paid["events"]))
        next_statement = self.make("2027-01-02", minimum_paid_for="2026-12-02")[2]
        self.assertTrue(any(e.get("reserve_cents") for e in next_statement["events"]))

    def test_confirmation_does_not_free_cash_before_payment_clears(self):
        card, balances, bills = self.make("2026-12-02", minimum_paid_for="2026-12-02", pay_from="chk",
                                          minimum_payment_cleared_for="2026-12-02", minimum_payment_cleared_at="2026-12-03T10:00:00")
        self.assertTrue(any(e.get("reserve_cents") for e in bills["events"]))
        balances["as_of_by_account"] = {"chk": "2026-12-03T09:00:00"}
        self.assertTrue(any(e.get("reserve_cents") for e in health.upcoming_bills([card], [], ACCOUNTS, balances, None, TODAY)["events"]))
        balances["as_of_by_account"]["chk"] = "2026-12-03T11:00:00"
        self.assertFalse(any(e.get("reserve_cents") for e in health.upcoming_bills([card], [], ACCOUNTS, balances, None, TODAY)["events"]))

    def test_clearing_confirmation_needs_known_funding_account(self):
        bills = self.make("2026-12-02", minimum_paid_for="2026-12-02", minimum_payment_cleared_for="2026-12-02",
                          minimum_payment_cleared_at="2026-12-01")[2]
        self.assertTrue(any(e.get("reserve_cents") for e in bills["events"]))

    def test_old_clearing_metadata_does_not_release_newly_acknowledged_statement(self):
        bills = self.make("2026-12-02", minimum_paid_for="2026-12-02", pay_from="chk",
                          minimum_payment_cleared_for="2026-11-02", minimum_payment_cleared_at="2026-11-03")[2]
        self.assertTrue(any(e.get("reserve_cents") for e in bills["events"]))

    def test_monthly_budget_covers_short_autopay(self):
        cards = [{"balance_cents": 100000, "autopay_cents": 1000, "minimum_cents": 5000}]
        out = budget.monthly([], [], cards, ACCOUNTS, 100000, {}, TODAY)
        self.assertEqual(out["card_payments_cents"], 5000)


class TransferFunding(unittest.TestCase):
    def setup_plan(self):
        accounts = {k: {"id": k, "name": k, "type": "bank"} for k in ("A", "B", "C")}
        balances = {"accounts": {"A": 100, "B": 100, "C": 600}}
        events = [{"date": "2026-12-04", "name": "Bill " + k, "account_id": k, "kind": "bill",
                   "amount_cents": -60000, "affects_cash": True, "balance_after_cents": -50000} for k in ("A", "B")]
        h = {"bills": {"events": events, "shortfalls": [{"account_id": k} for k in ("A", "B")]},
             "cards": [], "debt": {"total_cents": 0, "limits_cents": 0, "monthly_interest_cents": 0}}
        return accounts, balances, h

    def test_donor_money_is_not_promised_twice(self):
        accounts, balances, h = self.setup_plan()
        moves = [a["transfer"] for a in actions.build(h, accounts, {}, balances, [], {}, TODAY) if a["kind"] == "transfer"]
        self.assertEqual(sum(m["amount_cents"] for m in moves if m["from"] == "C"), 50000)
        self.assertEqual(sum(m["from"] is None for m in moves), 1)

    def test_donor_needs_its_ordinary_spending_money(self):
        accounts, balances, h = self.setup_plan()
        h["projection"] = {"views": {"C": {"days": [{"date": "2026-12-04", "expected_cents": 20000}]}}}
        moves = [a["transfer"] for a in actions.build(h, accounts, {}, balances, [], {}, TODAY) if a["kind"] == "transfer"]
        self.assertTrue(all(m["from"] is None for m in moves))


class RecurringIdentity(unittest.TestCase):
    def rows(self, accounts=("A", "B")):
        return [txn(f"2026-{month:02d}-{day:02d}", -1000, account, "Netflix", "Streaming & Media")
                for account, day in zip(accounts, (1, 15)) for month in (9, 10, 11)]

    def test_two_account_subscriptions_keep_monthly_schedule(self):
        streams = recurring.detect(self.rows())
        self.assertEqual(len(streams), 2)
        self.assertTrue(all(s["cadence"] == "Monthly" for s in streams))
        self.assertEqual(sum(s["per_month_cents"] for s in streams), 2000)
        self.assertEqual({tuple(s["accounts"]) for s in streams}, {("A",), ("B",)})

    def test_identity_does_not_change_when_another_account_is_added(self):
        one = recurring.detect(self.rows(("A",)))[0]
        both = next(s for s in recurring.detect(self.rows()) if s["accounts"] == ["A"])
        self.assertEqual(one["key"], both["key"])

    def build_report(self, accounts):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript(db.SCHEMA)
        for account in accounts:
            conn.execute("INSERT INTO accounts(id,name,type) VALUES(?,?,?)", (account, account, "bank"))
        for i, row in enumerate(self.rows(accounts)):
            conn.execute("INSERT INTO transactions(uid,account_id,date,description,merchant,merchant_key,amount_cents,category,kind) VALUES(?,?,?,?,?,?,?,?,?)",
                         (str(i), row["account_id"], row["date"], row["description"], row["merchant"], row["merchant_key"], row["amount_cents"], row["category"], row["kind"]))
        conn.execute("INSERT INTO recurring_status VALUES('netflix','canceled','old choice','2026-12-01')")
        return report.build(conn)

    def test_ambiguous_old_cancel_choice_is_not_applied_to_two_accounts(self):
        self.assertEqual({s["status"] for s in self.build_report(("A", "B"))["recurring"]}, {"review"})

    def test_unambiguous_legacy_choice_is_preserved(self):
        self.assertEqual(self.build_report(("A",))["recurring"][0]["status"], "canceled")


if __name__ == "__main__":
    unittest.main()
