"""Run with:  python3 -m unittest tests.test_finlib   (every name and number in here is invented)"""
import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from datetime import date, datetime  # noqa: E402

import base64  # noqa: E402
import json  # noqa: E402
import stat  # noqa: E402

from finlib import actions, brief, budget, cancel_guide, counseling, db, demo, forecast, health, importer, quadrants, report, simplefin  # noqa: E402
from finlib.parsers import RawTxn  # noqa: E402
from finlib.categorize import classify  # noqa: E402
from finlib.parsers import parse_file, parse_money  # noqa: E402


def write(tmp: Path, name: str, text: str) -> Path:
    p = tmp / name
    p.write_text(text)
    return p


class Parsers(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_money(self):
        self.assertEqual(parse_money("$1,234.56"), 123456)
        self.assertEqual(parse_money("(12.00)"), -1200)
        self.assertEqual(parse_money("12.00-"), -1200)
        self.assertIsNone(parse_money(""))

    def test_capital_one_purchases_negative(self):
        p = write(self.tmp, "c1.csv", "Transaction Date,Posted Date,Card No.,Description,Category,Debit,Credit\n"
                  "2026-11-08,2026-11-09,4821,NETFLIX.COM,Entertainment,17.99,\n"
                  "2026-11-07,2026-11-08,4821,CAPITAL ONE AUTOPAY PYMT,Payment/Credit,,500.00\n")
        fmt, rows = parse_file(p, "credit")
        self.assertEqual(fmt, "capital_one")
        self.assertEqual([r.amount_cents for r in rows], [-1799, 50000])

    def test_apple_card_flips_sign(self):
        p = write(self.tmp, "a.csv", "Transaction Date,Clearing Date,Description,Merchant,Category,Type,Amount (USD),Purchased By\n"
                  "11/05/2026,11/06/2026,APPLE.COM/BILL,Apple Services,Other,Purchase,2.99,Me\n"
                  "11/07/2026,11/07/2026,ACH DEPOSIT,Payment,Payment,Payment,-500.00,Me\n")
        fmt, rows = parse_file(p, "credit")
        self.assertEqual(fmt, "apple_card")
        self.assertEqual([r.amount_cents for r in rows], [-299, 50000])
        self.assertEqual(rows[1].hint_kind, "transfer")

    def test_wells_fargo_headerless(self):
        p = write(self.tmp, "wf.csv", '"11/02/2026","-17.99","*","","PURCHASE AUTHORIZED ON 11/01 NETFLIX.COM CA S123 CARD 1234"\n')
        fmt, rows = parse_file(p, "bank")
        self.assertEqual((fmt, rows[0].amount_cents, rows[0].date), ("wells_fargo", -1799, "2026-11-02"))

    def test_generic_card_with_positive_purchases_is_flipped(self):
        p = write(self.tmp, "g.csv", "Date,Description,Amount\n11/01/2026,COFFEE SHOP,4.50\n11/02/2026,GROCERY,60.00\n"
                  "11/03/2026,ONLINE PAYMENT THANK YOU,-100.00\n")
        fmt, rows = parse_file(p, "credit")
        self.assertEqual(fmt, "generic")
        self.assertEqual([r.amount_cents for r in rows], [-450, -6000, 10000])

    def test_fidelity_preamble_and_footer(self):
        p = write(self.tmp, "f.csv", "\n\nRun Date,Action,Symbol,Description,Type,Amount ($),Settlement Date\n"
                  "11/04/2026,YOU BOUGHT VTI,VTI,X,Cash,-300.00,\n\"The data and information in this spreadsheet\"\n")
        fmt, rows = parse_file(p, "brokerage")
        self.assertEqual((fmt, len(rows), rows[0].hint_kind), ("fidelity", 1, "investing"))


class Categories(unittest.TestCase):
    def test_card_payment_from_bank_is_transfer(self):
        self.assertEqual(classify("CAPITAL ONE MOBILE PMT 251101", -50000, "wf", "bank")[3], "transfer")

    def test_bills(self):
        self.assertEqual(classify("ANTHROPIC SAN FRANCISCO CA", -10000, "pnc", "credit")[2], "Claude")
        self.assertEqual(classify("GEICO *AUTO 800-841-3000 DC", -14200, "bofa", "credit")[2], "Insurance")

    def test_dashboard_override_wins(self):
        out = classify("ZELLE TO JORDAN LEE ON 11/01 REF # PP0", -215000, "wf", "bank", overrides={"zelle-to-jordan-lee": "Rent"})
        self.assertEqual(out[2:], ("Rent", "spend"))


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        d = demo.make_demo(cls.tmp)
        cls.db_path = cls.tmp / "demo.db"
        with closing(db.connect(cls.db_path)) as conn:
            cls.first = importer.import_inbox(conn, d / "inbox", d / "accounts.json", d / "rules.json")
            cls.second = importer.import_inbox(conn, d / "inbox", d / "accounts.json", d / "rules.json")
            cls.data = report.build(conn)

    def test_every_file_reads(self):
        self.assertTrue(all(r["status"] == "imported" for r in self.first), self.first)

    def test_reimport_adds_nothing(self):
        self.assertTrue(all(r["status"] == "already imported" for r in self.second))

    def test_recurring_found(self):
        live = {s["name"] for s in self.data["recurring"] if not s["possible"] and not s["stopped"]}
        for name in ("Rent (landlord)", "Claude", "Netflix", "Spotify", "GEICO", "Duke Energy", "Water (city)"):
            self.assertIn(name, live)
        self.assertFalse(any(n.startswith(("Whole Foods", "Amazon ·", "Trader Joe")) for n in live), live)

    def test_waste_flags(self):
        w = self.data["waste"]
        self.assertIn("netflix", [key.split("|")[0] for key in w["price_increases"]])
        self.assertIn("spotify", [key.split("|")[0] for key in w["two_accounts"]])
        self.assertEqual(w["double_charges"][0]["name"], "Hulu")
        self.assertIn("adobe", [key.split("|")[0] for key in w["possible"]])

    def test_all_bills_matched(self):
        self.assertTrue(all(b["streams"] for b in self.data["bills"]), self.data["bills"])


class MoneyHealth(unittest.TestCase):
    def test_payoff(self):
        self.assertEqual(health.payoff(0, 20, 100)["status"], "paid")
        self.assertEqual(health.payoff(600000, 29.99, 10000)["status"], "never")      # payment below the interest
        self.assertEqual(health.payoff(150000, 24.99, 0)["status"], "no payment")
        ok = health.payoff(120000, 12.0, 10000)
        self.assertEqual((ok["status"], ok["months"]), ("ok", 13))

    def test_monthly_interest_counts_three_statements_not_four(self):
        # month-end statements: four interest charges can fall inside the 95 days the average looks at
        t = lambda d, cents: {"account_id": "card", "date": d, "amount_cents": -cents, "category": "Fees & Interest",  # noqa: E731
                              "merchant": "Interest charge", "kind": "spend"}
        txns = [t("2026-11-30", 18000), t("2026-10-31", 18300), t("2026-09-30", 17700), t("2026-08-31", 18600), t("2026-07-31", 18900)]
        card = health.card_table([{"account_id": "card", "balance": 9000.0, "credit_line": 10000.0, "purchase_apr": 24.0}],
                                 txns, date(2026, 12, 2))[0]
        self.assertEqual(card["monthly_interest_cents"], 18000)      # (180 + 183 + 177) / 3, not four statements over three

    def test_occurrences_monthly(self):
        dates = list(health._occurrences(date(2026, 11, 8), "Monthly", date(2026, 12, 2), date(2027, 2, 10)))
        self.assertEqual(dates, [date(2026, 12, 8), date(2027, 1, 8), date(2027, 2, 8)])

    def test_transfer_action_covers_bills_until_payday(self):
        ev = lambda d, name, cents, acct, kind, bal: {"date": d, "name": name, "amount_cents": cents, "account_id": acct,  # noqa: E731
                                                      "kind": kind, "balance_after_cents": bal, "affects_cash": True, "note": ""}
        h = {"bills": {"events": [ev("2026-12-03", "Paycheck (estimated)", 240000, "chk", "pay", 440000),
                                  ev("2026-12-03", "Card A payment", -20000, "biz", "card_payment", -15000),
                                  ev("2026-12-14", "Card B payment", -16500, "biz", "card_payment", -31500),
                                  ev("2026-12-17", "Paycheck (estimated)", 240000, "chk", "pay", 680000),
                                  ev("2026-12-20", "Card C payment", -150000, "biz", "card_payment", -181500)],
                       "shortfalls": [{"account_id": "biz", "date": "2026-12-03", "short_cents": 181500, "bill": "Card A payment"}]},
             "cards": [], "debt": {"total_cents": 0, "limits_cents": 0, "monthly_interest_cents": 0}, "waste": []}
        accounts = {"chk": {"type": "bank", "name": "Checking"}, "biz": {"type": "bank", "name": "Business"}}
        acts = actions.build(h, accounts, {"biz": "Side Business"}, {"accounts": {"chk": 2000.0, "biz": 50.0}}, [], {}, date(2026, 12, 2))
        t = next(a for a in acts if a["kind"] == "transfer")
        self.assertEqual(t["transfer"], {"from": "chk", "to": "biz", "amount_cents": 32000})  # $315 short before Dec 17, rounded up to $320
        self.assertIn("Side Business", t["title"])

    def test_money_is_only_asked_from_an_account_that_can_spare_it(self):
        ev = lambda d, name, cents, acct, kind, bal: {"date": d, "name": name, "amount_cents": cents, "account_id": acct,  # noqa: E731
                                                      "kind": kind, "balance_after_cents": bal, "affects_cash": True, "note": ""}
        events = [ev("2026-12-05", "Rent", -180000, "chk", "bill", 3000), ev("2026-12-09", "Insurance", -6500, "chk", "bill", -3500),
                  ev("2026-12-14", "Card A payment", -16000, "biz", "card_payment", 14000), ev("2026-12-16", "Phone", -11000, "biz", "bill", 3000),
                  ev("2026-12-17", "Paycheck (estimated)", 240000, "chk", "pay", 236500)]
        h = {"bills": {"events": events, "shortfalls": [{"account_id": "chk", "date": "2026-12-09", "short_cents": 3500, "bill": "Insurance"}]},
             "cards": [], "debt": {"total_cents": 0, "limits_cents": 0, "monthly_interest_cents": 0}, "waste": []}
        accounts = {"chk": {"type": "bank", "name": "Checking"}, "biz": {"type": "bank", "name": "Business"}, "sav": {"type": "bank", "name": "Savings"}}
        held = {"accounts": {"chk": 1830.00, "biz": 300.00, "sav": 45.00}}
        move = next(a for a in actions.build(h, accounts, {}, held, [], {}, date(2026, 12, 3)) if a["kind"] == "transfer")
        self.assertEqual(move["transfer"], {"from": "sav", "to": "chk", "amount_cents": 4000})   # the business account needs its $300 for its own bills
        held["accounts"]["sav"] = 10.00
        move = next(a for a in actions.build(h, accounts, {}, held, [], {}, date(2026, 12, 3)) if a["kind"] == "transfer")
        self.assertIsNone(move["transfer"]["from"])
        self.assertIn("None of your other bank accounts can spare that much", move["detail"])

    def test_recorded_card_payment_only_takes_cash(self):
        accounts = {"chk": {"type": "bank"}, "biz": {"type": "bank"}, "card": {"type": "credit"}}
        moved = [{"from": "chk", "to": "card", "amount_cents": 9000, "date": "2026-12-02", "from_name": "checking", "to_name": "Example card"},
                 {"from": "chk", "to": "biz", "amount_cents": 35000, "date": "2026-12-02", "from_name": "checking", "to_name": "Side Business"}]
        b = health.upcoming_bills([], [], accounts, {"accounts": {"chk": 2000.0, "biz": 50.0}}, None, date(2026, 12, 2), transfers=moved)
        self.assertEqual(sorted((e["name"], e["account_id"], e["amount_cents"]) for e in b["events"]),
                         [("Your payment to Example card", "chk", -9000),         # nothing shows as money coming in to the card
                          ("Your transfer from checking", "biz", 35000), ("Your transfer to Side Business", "chk", -35000)])
        self.assertEqual(min(e["balance_after_cents"] for e in b["events"] if e["account_id"] == "chk"), 200000 - 9000 - 35000)

    def test_paycheck_the_bank_already_counts_is_not_added_again(self):
        # The day before payday the bank shows the deposit as pending: available $2,650.00, posted $180.00.
        accounts = {"chk": {"type": "bank"}, "biz": {"type": "bank"}}
        pay = {"last_date": "2026-11-19", "cadence": "Every 2 weeks", "typical_cents": 240000, "account_id": "chk"}
        seen = {"as_of": "2026-12-02", "accounts": {"chk": 2650.00, "biz": 400.00}, "posted": {"chk": 180.00, "biz": 90.00}}
        b = health.upcoming_bills([], [], accounts, seen, pay, date(2026, 12, 3), days=30)
        today, later = [e for e in b["events"] if e["kind"] == "pay"][:2]
        self.assertEqual((today["date"], today.get("in_balance"), today["balance_after_cents"]), ("2026-12-03", True, 265000))
        self.assertEqual((later["date"], later.get("in_balance"), later["balance_after_cents"]), ("2026-12-17", None, 265000 + 240000))
        typed = {"as_of": "2026-12-02", "accounts": {"chk": 300.00}}                     # typed in by hand: nothing known about pending
        first = health.upcoming_bills([], [], accounts, typed, pay, date(2026, 12, 3), days=30)["events"][0]
        self.assertEqual((first.get("in_balance"), first["balance_after_cents"]), (None, 30000 + 240000))
        small = dict(seen, posted={"chk": 2300.00, "biz": 90.00})                          # $350 pending is not a paycheck
        self.assertIsNone(health.upcoming_bills([], [], accounts, small, pay, date(2026, 12, 3), days=30)["events"][0].get("in_balance"))

    def test_items_the_bank_lists_as_pending_are_matched_one_to_one(self):
        ev = lambda d, name, cents, kind, **kw: {"date": d, "name": name, "amount_cents": cents, "account_id": "chk",  # noqa: E731
                                                 "kind": kind, "affects_cash": True, "note": "", **kw}
        events = [ev("2026-12-03", "Paycheck (estimated)", 240000, "pay"), ev("2026-12-03", "Card A payment", -10000, "card_payment"),
                  ev("2026-12-04", "Card B payment", -10000, "card_payment"), ev("2026-12-09", "Water", -6500, "bill", varies=True)]
        seen = {"as_of": "2026-12-02", "accounts": {"chk": 3000.0}, "posted": {"chk": 200.0},
                "pending": [{"account_id": "chk", "date": None, "amount_cents": 243000, "description": "ACME CORP PAYROLL"},
                            {"account_id": "chk", "date": "2026-12-03", "amount_cents": -10000, "description": "CARD A AUTOPAY"},
                            {"account_id": "chk", "date": "2026-12-02", "amount_cents": -6300, "description": "WATER CO"}]}
        health.mark_in_balance(events, seen)
        self.assertEqual([bool(e.get("in_balance")) for e in events], [True, True, False, False])   # one pending row covers one item; Dec 9 is too far off

    def test_card_payment_you_made_counts_until_the_bank_shows_it(self):
        accounts = {"chk": {"type": "bank"}, "biz": {"type": "bank"}, "card": {"type": "credit"}}
        paid = {"updated_at": "2026-12-02T19:00:00", "info": {"type": "transfer", "from": "chk", "to": "card", "amount_cents": 9000, "date": "2026-12-02"}}
        moved = {"updated_at": "2026-12-02T17:30:00", "info": {"type": "transfer", "from": "chk", "to": "biz", "amount_cents": 35000, "date": "2026-12-02"}}
        since = "2026-12-02T20:00:00"                                                       # the bank's numbers are newer than both
        self.assertTrue(report.still_coming(paid, since, [], accounts, date(2026, 12, 3)))  # pulled from the bank a day or two later
        self.assertFalse(report.still_coming(moved, since, [], accounts, date(2026, 12, 3)))  # between your own accounts: already in the balances
        taken = [{"account_id": "chk", "amount_cents": -9000, "date": "2026-12-03"}]
        self.assertFalse(report.still_coming(paid, since, taken, accounts, date(2026, 12, 4)))
        self.assertFalse(report.still_coming(paid, since, [], accounts, date(2026, 12, 9)))  # a week on, stop waiting for it

    def test_each_bank_account_lists_what_comes_out_and_what_it_leaves(self):
        accounts = {"chk": {"type": "bank"}, "biz": {"type": "bank"}, "sav": {"type": "bank"}, "card": {"type": "credit"}, "broker": {"type": "brokerage"}}
        pay = {"last_date": "2026-11-19", "cadence": "Every 2 weeks", "typical_cents": 240000, "account_id": "chk"}
        seen = {"as_of": "2026-12-02", "accounts": {"biz": 400.00, "chk": 2650.00, "sav": 45.00, "broker": 5000.00},
                "posted": {"chk": 180.00, "biz": 90.00, "sav": 45.00},
                "invested": {"broker": {"name": "Individual - TOD (3333)", "cash": 800.00, "as_of_time": "2026-12-02T20:00:00"}}}
        cards = [{"name": "Card A", "account_id": "card", "autopay_cents": 20000, "autopay_date": "2026-12-03", "pay_from": "biz", "flags": []},
                 {"name": "Card B", "account_id": "card", "autopay_cents": 150000, "autopay_date": "2026-12-20", "pay_from": "biz", "flags": []}]
        rent = {"stopped": False, "possible": False, "accounts": ["chk"], "last_date": "2026-11-05", "cadence": "Monthly", "name": "Rent",
                "typical_cents": 250000, "category": "Rent", "key": "rent", "variable": False}
        moved = [{"from": "chk", "to": "biz", "amount_cents": 5000, "date": "2026-12-03", "from_name": "checking", "to_name": "Business"}]
        bills = health.upcoming_bills(cards, [rent], accounts, seen, pay, date(2026, 12, 3), transfers=moved)
        b = health.account_outlook(bills, seen, accounts, None, pay, date(2026, 12, 3))
        chk, biz, sav = b["accounts"]
        self.assertEqual([a["id"] for a in b["accounts"]], ["chk", "biz", "sav"])           # the account your pay lands in comes first
        self.assertEqual(b["next_payday"], "2026-12-17")                                    # today's paycheck is already in the balance
        self.assertEqual([(i["date"], i["amount_cents"], i["balance_after_cents"], i["in_balance"]) for i in chk["items"] if i["before_payday"]],
                         [("2026-12-03", -5000, 260000, False), ("2026-12-03", 240000, 260000, True), ("2026-12-05", -250000, 10000, False)])
        self.assertEqual((chk["out_before_payday_cents"], chk["left_before_payday_cents"], chk["low"], chk["pending_cents"]), (255000, 10000, None, 247000))
        self.assertEqual((biz["out_before_payday_cents"], biz["left_before_payday_cents"]), (20000, 40000 + 5000 - 20000))
        self.assertEqual(biz["low"], {"date": "2026-12-20", "name": "Card B payment", "kind": "card_payment",
                                      "balance_after_cents": 40000 + 5000 - 20000 - 150000})
        self.assertEqual((sav["items"], sav["out_cents"], sav["left_before_payday_cents"]), ([], 0, 4500))
        # together: the $50 moved between your own accounts isn't money going out
        self.assertEqual((b["total_cents"], b["out_before_payday_cents"], b["left_before_payday_cents"]), (309500, 270000, 309500 - 270000))
        self.assertLessEqual(max(i["date"] for a in b["accounts"] for i in a["items"]), "2027-01-02")   # thirty days ahead
        # an investment account is listed, with its cash part, and is in none of the totals
        self.assertEqual(b["invested"], [{"id": "broker", "balance_cents": 500000, "name": "Individual - TOD (3333)", "cash_cents": 80000,
                                          "as_of_time": "2026-12-02T20:00:00"}])

    def test_past_due_action_returns_next_cycle(self):
        card = {"account_id": "card", "name": "Card", "balance_cents": 10000, "apr": 10.0, "monthly_interest_cents": 83,
                "flags": [{"level": "critical", "text": "Past due"}], "due_date": "2026-12-08", "minimum_cents": 9000, "autopay_cents": None}
        h = {"bills": {"events": [], "shortfalls": []}, "cards": [card], "waste": [],
             "debt": {"total_cents": 10000, "limits_cents": 50000, "monthly_interest_cents": 83}}
        ids = lambda: [a["id"] for a in actions.build(h, {"card": {"type": "credit", "name": "Card"}}, {}, {"accounts": {}}, [], {},  # noqa: E731
                                                      date(2026, 12, 2))]
        self.assertIn("pastdue:card:2026-12-08", ids())     # marking this one done must not hide the next time it's late
        card["due_date"] = "2027-01-08"
        self.assertIn("pastdue:card:2027-01-08", ids())
        card["due_date"] = None
        self.assertIn("pastdue:card:2026-12", ids())

    def test_card_without_autopay_gets_an_action(self):
        card = {"account_id": "card", "name": "Card", "balance_cents": 10000, "apr": 10.0, "monthly_interest_cents": 83,
                "flags": [{"level": "warning", "text": "No autopay"}, {"level": "critical", "text": "3 late fees this year"}],
                "due_date": "2026-12-08", "minimum_cents": 0, "autopay_cents": None, "autopay_note": "Set it up after the next statement."}
        h = {"bills": {"events": [], "shortfalls": []}, "cards": [card], "waste": [],
             "debt": {"total_cents": 10000, "limits_cents": 50000, "monthly_interest_cents": 83}}
        acts = actions.build(h, {"card": {"type": "credit", "name": "Card"}}, {}, {"accounts": {}}, [], {}, date(2026, 12, 2))
        a = next(x for x in acts if x["id"] == "autopay:card")
        self.assertEqual((a["group"], a["level"], a["detail"]), ("now", "serious", "Set it up after the next statement."))
        self.assertIn("3 late fees this year", a["why"])

    def test_today_changes_reword_an_item(self):
        def acts():
            return [{"id": "transfer:a", "group": "now", "level": "critical", "kind": "transfer", "due": "2026-12-19",
                     "title": "t", "why": "w", "detail": None, "link": None, "order": 10},
                    {"id": "cancel:x", "group": "spending", "level": "warning", "kind": "cancel", "due": "2026-12-01",
                     "title": "t", "why": "w", "detail": None, "link": {"label": "Open", "url": "https://example.com"}, "order": 10}]
        change = {"group": "now", "due": "2026-12-10", "title": "{name}, call the bank", "done_label": "Blocked",
                  "link": {"label": "Call", "url": "tel:+18005550100"}, "level": "loud", "kind": "transfer"}
        out = actions.apply_changes(acts(), {"items": {"cancel:x": change, "gone:y": {"title": "never shown"}}}, "Alex")
        self.assertEqual([a["id"] for a in out], ["cancel:x", "transfer:a"])         # moved up to now, sorted by its new date
        a = out[0]
        self.assertEqual((a["group"], a["due"], a["title"], a["done_label"], a["link"]["url"]),
                         ("now", "2026-12-10", "Alex, call the bank", "Blocked", "tel:+18005550100"))
        self.assertEqual((a["kind"], a["level"]), ("cancel", "warning"))              # kind can't change; an unknown level is ignored
        bad = actions.apply_changes(acts(), {"items": {"cancel:x": {"link": {"label": "x", "url": "javascript:alert(1)"}, "due": "soon"}}})
        self.assertEqual((bad[1]["link"]["url"], bad[1]["due"]), ("https://example.com", "2026-12-01"))
        self.assertEqual(actions.apply_changes(acts(), None)[1]["title"], "t")

    def test_titles_work_with_and_without_a_first_name(self):
        card = {"account_id": "card", "name": "Card", "balance_cents": 10000, "apr": 10.0, "monthly_interest_cents": 83,
                "flags": [{"level": "warning", "text": "No autopay"}], "due_date": None, "minimum_cents": 0, "autopay_cents": None}
        h = {"bills": {"events": [], "shortfalls": []}, "cards": [card], "waste": [],
             "debt": {"total_cents": 10000, "limits_cents": 50000, "monthly_interest_cents": 83}}
        seen = {"amazon": [{"name": "iCloud+ 2TB", "price": 9.99, "cadence": "monthly", "renews": "2026-12-10"}]}
        build = lambda **kw: {a["id"].split(":")[0]: a["title"] for a in actions.build(  # noqa: E731
            h, {"card": {"type": "credit", "name": "Card"}}, {}, {"accounts": {}}, [], seen, date(2026, 12, 2), **kw)}
        self.assertEqual(build()["autopay"], "Turn on autopay for your Card")                  # no name: a capital letter, no "Name, "
        self.assertEqual(build(name="  ")["autopay"], "Turn on autopay for your Card")
        self.assertEqual(build(name="Alex")["autopay"], "Alex, turn on autopay for your Card")  # "first_name" in config/profile.json
        self.assertEqual(build()["renew"], "iCloud+ 2TB renews Thu, Dec 10 for $9.99. Keep it?")   # somebody else's name keeps its spelling
        self.assertEqual(build(name="Alex")["renew"], "Alex, iCloud+ 2TB renews Thu, Dec 10 for $9.99. Keep it?")

    def test_your_own_wording_leaves_the_name_out_when_there_is_none(self):
        self.assertEqual(actions.fill_name("{name}, call the bank", "Alex"), "Alex, call the bank")
        self.assertEqual(actions.fill_name("{name}, call the bank"), "Call the bank")
        self.assertEqual(actions.fill_name("Thanks, {name}."), "Thanks.")
        self.assertEqual(actions.fill_name("Call the bank"), "Call the bank")
        item = {"id": "x", "group": "now", "level": "warning", "kind": "task", "due": None, "title": "t", "why": "w", "detail": None,
                "link": None, "order": 1}
        out = actions.apply_changes([item], {"items": {"x": {"title": "{name}, call the bank"}}})
        self.assertEqual(out[0]["title"], "Call the bank")

    def test_buttons_for_report_files_that_are_not_there_are_dropped(self):
        def acts():
            return [{"id": "a", "link": {"label": "Open call scripts", "url": actions.CALL_SCRIPTS}},
                    {"id": "b", "link": None, "links": [{"label": "Open your prep sheet", "url": actions.PREP}, dict(actions.DMP_LINK)]},
                    {"id": "c", "link": {"label": "Open Example Bank", "url": "https://example.com"}},
                    {"id": "d", "link": {"label": "Up", "url": "/reports/../fin.py"}}]
        with tempfile.TemporaryDirectory() as tmp:
            reports = Path(tmp) / "reports"
            (Path(tmp) / "fin.py").write_text("x")
            a, b, c, d = actions.drop_missing_links(acts(), reports)                  # no reports folder yet
            self.assertEqual((a["link"], b["links"], c["link"]["url"], d["link"]), (None, [actions.DMP_LINK], "https://example.com", None))
            reports.mkdir()
            (reports / "credit-counseling-prep.md").write_text("x")                   # what `fin.py counseling-prep` writes
            a, b, c, d = actions.drop_missing_links(acts(), reports)
            self.assertEqual([link["url"] for link in b["links"]], [actions.PREP, actions.DMP_LINK["url"]])
            self.assertEqual((a["link"], d["link"]), (None, None))                    # a path that climbs out of reports/ never counts
            self.assertEqual(actions.drop_missing_links(acts(), None)[1]["links"], [actions.DMP_LINK])

    def test_cancel_guide(self):
        self.assertEqual(cancel_guide.lookup("netflix")["url"], "https://www.netflix.com/cancelplan")
        self.assertEqual(cancel_guide.lookup("at-t|9500")["type"], "bill")
        g = cancel_guide.lookup("google-one|9999", via_paypal=True)
        self.assertIn("PayPal", g["how"])
        self.assertFalse(cancel_guide.lookup("some-unknown-shop")["known"])


class CounselingPrep(unittest.TestCase):
    """The worksheet for a nonprofit credit counseling session."""

    def card(self, acct, balance, apr, **extra):
        return {"account_id": acct, "name": acct, "business": False, "balance_cents": balance, "apr": apr, "apr_estimated": False,
                "monthly_interest_cents": round(balance * apr / 1200), "payment_used_cents": 10000, "flags": [], **extra}

    def test_budget_averages_full_months_and_keeps_interest_apart(self):
        t = lambda d, cat, cents, kind="spend": {"date": d, "category": cat, "amount_cents": cents, "kind": kind, "merchant": cat}  # noqa: E731
        txns = [t("2026-09-01", "Rent", -180000), t("2026-10-01", "Rent", -180000), t("2026-11-01", "Rent", -180000),
                t("2026-11-15", "Fees & Interest", -9000), t("2026-10-03", "Taxes & Government", 6000),
                t("2026-12-01", "Rent", -180000),                       # this month isn't over, so it's left out
                t("2026-08-31", "Dining", -99900),                      # too old
                t("2026-11-20", "Card payment", -50000, "transfer"),    # paying a card isn't spending
                t("2026-11-19", "Paycheck", 240000, "income"), t("2026-10-10", "Side job", 30000, "income")]
        b = counseling.budget(txns, date(2026, 12, 2))
        self.assertEqual((b["from"], b["to"]), (date(2026, 9, 1), date(2026, 11, 30)))
        self.assertEqual(b["rows"], [("Rent", 180000)])
        self.assertEqual((b["interest_cents"], b["refunds_cents"], b["living_cents"]), (3000, 2000, 178000))
        self.assertEqual(counseling.other_income(txns, date(2026, 12, 2), "Paycheck"), 10000)

    def test_plan_cost_uses_each_card_companys_own_rate(self):
        guess = lambda c: dict(c, **counseling.guess_rate(c))  # noqa: E731
        plain, apple, capone = (guess(self.card("wf-card", 1000000, 28.0)), guess(self.card("apple-card", 1000000, 24.99)),
                                guess(self.card("capone-1", 1000000, 27.99)))
        self.assertEqual((plain.get("plan_rate"), apple["plan_rate"], capone["plan_rate"]), (None, 24.99, 10.96))
        five = counseling.plan_cost([plain, apple, capone])[-1]
        self.assertEqual(five["years"], 5)
        self.assertEqual(five["payment_cents"], sum(actions.loan(1000000, r, 60)[0] for r in (8.0, 24.99, 10.96)))
        self.assertEqual(guess(self.card("capone-2", 1000000, 9.0))["plan_rate"], 9.0)      # never above today's rate
        g = counseling.groups([plain, apple, self.card("biz", 500000, 20.0, business=True), self.card("paid", 0, 20.0)])
        self.assertEqual([[c["account_id"] for c in g[k]] for k in ("cut", "no_cut", "business")], [["wf-card"], ["apple-card"], ["biz"]])

    def test_prep_sheet_is_written_from_the_dashboard_numbers(self):
        cards = [self.card("apple-card", 900000, 24.99), self.card("capone-1111", 600000, 19.99, business=True),
                 self.card("capone-2222", 0, 22.99)]
        t = lambda d, cat, cents, kind="spend", m=None: {"date": d, "category": cat, "amount_cents": cents, "kind": kind,  # noqa: E731
                                                         "merchant": m or cat}
        data = {"health": {"cards": cards, "debt": {"monthly_interest_cents": 30000},
                           "income": {"gross_year_cents": 9000000,
                                      "pay": {"typical_cents": 240000, "cadence": "Every 2 weeks", "source": "Payroll", "per_month_cents": 520000}}},
                "transactions": [t("2026-11-05", "Rent", -180000), t("2026-10-05", "Rent", -180000), t("2026-09-08", "Rent", -180000),
                                 t("2026-11-30", "Streaming & Media", -4500)],
                "accounts": [{"id": "apple-card", "type": "credit"}, {"id": "chk", "type": "bank"}],
                "recurring": [{"name": "Netflix", "status": "canceled", "stopped": False, "possible": False, "typical_cents": 4500,
                               "cadence": "Monthly", "charges": [{"date": "2026-11-30", "amount_cents": 4500, "account_id": "apple-card"}]},
                              {"name": "Xfinity", "status": "review", "stopped": False, "possible": False, "typical_cents": 9000,
                               "cadence": "Monthly", "charges": [{"date": "2026-11-12", "amount_cents": 9000, "account_id": "apple-card"}]}]}
        with tempfile.TemporaryDirectory() as tmp:
            text = counseling.write_prep(data, Path(tmp) / counseling.FILE, date(2026, 12, 2)).read_text(encoding="utf-8")
        self.assertIn("You owe **$15,000** on 2 cards", text)                     # the paid-off card is left out
        self.assertIn("| Capital One", text.replace("capone-1111", "Capital One"))
        self.assertIn("| Already cancelled or paid off since then | +$15 |", text)   # Netflix: $45.00 over three months
        self.assertIn("| Xfinity | $90.00 monthly | apple-card |", text)             # still bills a card; Netflix no longer listed
        self.assertNotIn("| Netflix |", text)
        self.assertIn("## 1. Who to call", text)
        self.assertIn("nfcc.org", text)                                           # who to call is on the sheet

    def test_prep_sheet_only_talks_about_the_cards_you_have(self):
        def sheet(cards):
            data = {"health": {"cards": cards, "debt": {"monthly_interest_cents": 10000}, "income": {"gross_year_cents": 6000000, "pay": None}},
                    "transactions": [], "accounts": [], "recurring": []}
            with tempfile.TemporaryDirectory() as tmp:
                return counseling.write_prep(data, Path(tmp) / counseling.FILE, date(2026, 12, 2)).read_text(encoding="utf-8")
        plain = sheet([self.card("wf-card", 500000, 22.0)])
        for absent in ("Apple", "Goldman", "usiness card", "over its limit", "past due"):
            self.assertNotIn(absent, plain)
        self.assertIn("Example: Florida caps them", plain)                           # one state's fee limit, labelled as an example
        mixed = sheet([self.card("apple-card", 900000, 24.99),
                       self.card("pnc-1", 300000, 21.0, business=True, flags=[{"level": "critical", "text": "Over the limit"}]),
                       self.card("wf-card", 200000, 22.0, flags=[{"level": "critical", "text": "Past due"}])])
        for present in ("Apple Card is your biggest balance", "1 of your cards is a business card", "1 of them a business card in my name",
                        "1 is a business card in my name", "1 card is over its limit and 1 card is past due",
                        "Business card: ask if it can go in. No rate published. Ask.", "support.apple.com"):
            self.assertIn(present, mixed)

    def test_chosen_plan_puts_the_call_with_the_urgent_things(self):
        card = self.card("card", 4000000, 25.0, due_date=None, minimum_cents=0, autopay_cents=0)
        h = {"bills": {"events": [], "shortfalls": []}, "cards": [card], "waste": [],
             "debt": {"total_cents": 4000000, "limits_cents": 5000000, "monthly_interest_cents": 83000}}
        build = lambda plan: actions.build(h, {"card": {"type": "credit", "name": "Card"}}, {}, {"accounts": {}}, [], {},  # noqa: E731
                                           date(2026, 12, 2), plan=plan)
        self.assertIn("refi:nfcc", [a["id"] for a in build(None)])
        chosen = build("nonprofit_dmp")
        call = next(a for a in chosen if a["id"] == "plan:dmp:call")
        self.assertEqual((call["group"], call["links"][0]["url"]), ("now", "/reports/credit-counseling-prep.md"))
        self.assertNotIn("refi:nfcc", [a["id"] for a in chosen])     # the same step isn't listed twice


class Budgeting(unittest.TestCase):
    ACCOUNTS = {"chk": {"type": "bank"}, "biz": {"type": "bank"}, "card": {"type": "credit"}}

    def bills(self, today=date(2026, 12, 3)):
        pay = {"last_date": "2026-11-19", "cadence": "Every 2 weeks", "typical_cents": 240000, "account_id": "chk"}
        seen = {"as_of": "2026-12-02", "accounts": {"chk": 2650.00, "biz": 400.00}, "posted": {"chk": 180.00, "biz": 90.00}}
        cards = [{"name": "Card A", "account_id": "card", "autopay_cents": 150000, "autopay_date": "2026-12-20", "pay_from": "biz", "flags": []}]
        rent = {"stopped": False, "possible": False, "accounts": ["chk"], "last_date": "2026-11-05", "cadence": "Monthly", "name": "Rent",
                "typical_cents": 250000, "category": "Rent", "key": "rent", "variable": False}
        moved = [{"from": "chk", "to": "biz", "amount_cents": 5000, "date": "2026-12-03", "from_name": "checking", "to_name": "Business"}]
        return health.upcoming_bills(cards, [rent], self.ACCOUNTS, seen, pay, today, transfers=moved), seen

    def test_each_pay_period_leaves_what_is_not_already_spoken_for(self):
        bills, seen = self.bills()
        projection = {"views": {"all": {"per_day_cents": 9000, "days": [
            {"date": (date(2026, 12, 3) + health.timedelta(days=k)).isoformat(), "everyday_cents": 9000} for k in range(60)]}}}
        out = budget.pay_periods(bills, seen, self.ACCOUNTS, projection, date(2026, 12, 3))
        now, second, third = out["periods"]
        # today's paycheck is already in the balance, and the $50 moved between accounts is not spending
        self.assertEqual((now["from"], now["until"], now["days"], now["starts_with_cents"], now["in_cents"], now["out_cents"]),
                         ("2026-12-03", "2026-12-17", 14, 305000, 0, 250000))
        self.assertEqual((now["available_cents"], now["per_day_cents"], now["usual_cents"]), (55000, round(55000 / 14), 126000))
        self.assertEqual((second["from"], second["starts_with_cents"], second["in_cents"], second["out_cents"], second["available_cents"]),
                         ("2026-12-17", 0, 240000, 150000, 90000))               # its paycheck, minus the card payment on the 20th
        self.assertEqual((third["from"], third["available_cents"]), ("2026-12-31", 240000 - 250000))   # rent on Jan 5 takes more than the paycheck
        self.assertEqual(out["next_payday"], "2026-12-17")

    def test_month_so_far_against_limits_counts_cards_and_cash_app(self):
        t = lambda day, cents, cat, acct="chk", kind="spend", desc="": {  # noqa: E731
            "date": day, "amount_cents": cents, "category": cat, "account_id": acct, "kind": kind, "description": desc}
        txns = [t("2026-12-01", -4000, "Dining"), t("2026-12-02", -6000, "Dining", "card"), t("2026-12-02", 1000, "Dining"),   # a refund
                t("2026-12-02", -2000, "Transfer", kind="transfer", desc="MONEY TRANSFER AUTHORIZED ON 12/01 CASH APP*ALEX"),
                t("2026-12-02", -250000, "Rent"), t("2026-12-02", -500, "Fees & Interest"),
                t("2026-12-02", -50000, "Transfer", kind="transfer", desc="ONLINE TRANSFER TO BUSINESS"),
                t("2026-11-10", -30000, "Dining"), t("2026-10-10", -30000, "Dining"), t("2026-09-10", -30000, "Dining"),
                t("2026-11-11", -9000, "Groceries"), t("2026-08-10", -99999, "Dining")]
        streams = [{"stopped": False, "possible": False, "status": "keep", "category": "Rent", "per_month_cents": 250000},
                   {"stopped": False, "possible": False, "status": "canceled", "category": "Phone", "per_month_cents": 5000},
                   {"stopped": False, "possible": False, "status": "keep", "category": "Streaming & Media", "per_month_cents": 1500}]
        cards = [{"balance_cents": 500000, "autopay_cents": 20000, "minimum_cents": 15000}, {"balance_cents": 100000, "autopay_cents": None, "minimum_cents": 9000},
                 {"balance_cents": 0, "autopay_cents": 5000, "minimum_cents": 0}]
        b = budget.monthly(txns, streams, cards, self.ACCOUNTS, 520000, {"Dining": 20000, "Shopping": 10000}, date(2026, 12, 3))
        rows = {r["category"]: r for r in b["rows"]}
        self.assertEqual((rows["Dining"]["spent_cents"], rows["Dining"]["usual_cents"], rows["Dining"]["left_cents"]), (9000, 30000, 11000))
        self.assertEqual((rows["Cash App"]["spent_cents"], rows["Cash App"]["limit_cents"]), (2000, None))
        self.assertEqual((rows["Groceries"]["usual_cents"], rows["Groceries"]["last_month_cents"]), (3000, 9000))
        self.assertEqual(rows["Shopping"]["left_cents"], 10000)                      # a limit with nothing spent still shows
        self.assertNotIn("Rent", rows)                                               # bills and fees are not flexible spending
        self.assertEqual((b["bills_cents"], b["card_payments_cents"], b["room_cents"]), (250000, 29000, 520000 - 250000 - 29000))
        self.assertEqual((b["limit_total_cents"], b["limits_set"], b["over"], b["spent_total_cents"]), (30000, 2, [], 11000))

    def test_limits_are_saved_merged_and_checked(self):
        cfg = Path(tempfile.mkdtemp())
        known = set(budget.flexible_categories())
        self.assertEqual(budget.load_limits(cfg), {})
        budget.save_limits(cfg, {"Dining": 300, "Groceries": 450.5}, known)
        budget.save_limits(cfg, {"Dining": None, "Cash App": 200}, known)             # clearing one keeps the others
        self.assertEqual(budget.load_limits(cfg), {"Groceries": 45050, "Cash App": 20000})
        for bad in ({"Rent": 100}, {"Dining": -5}, {"Dining": "lots"}, {"Dining": True}, {}):
            with self.assertRaises(ValueError):
                budget.save_limits(cfg, bad, known)
        self.assertEqual(budget.load_limits(cfg), {"Groceries": 45050, "Cash App": 20000})


class IncomeQuadrants(unittest.TestCase):
    def txns(self):
        t = lambda day, cents, key, name, desc, acct="chk", kind="income": {  # noqa: E731
            "date": day, "amount_cents": cents, "merchant_key": key, "merchant": name, "description": desc, "account_id": acct, "kind": kind}
        return [t("2026-11-19", 240000, "acme-payroll", "Acme payroll", "ACME CORP PAYROLL 261119"), t("2026-11-05", 240000, "acme-payroll", "Acme payroll", "ACME CORP PAYROLL 261105"),
                t("2026-10-30", 150000, "stripe-transfer", "Stripe Transfer", "STRIPE TRANSFER ST-1", "biz"),
                t("2026-10-23", 2500, "dividend-received", "Dividend Received", "DIVIDEND RECEIVED ACME CORP", "broker"),
                t("2026-09-01", 4000, "zelle-from-sam", "Zelle from Sam", "ZELLE FROM SAM DINNER"),
                t("2025-06-01", 99999, "old-job", "Old job", "OLD JOB PAYROLL"),                       # more than a year ago
                t("2026-11-20", -5000, "shop", "Shop", "SHOP", kind="spend"), t("2026-11-21", 100000, "move", "Transfer", "TRANSFER", kind="transfer")]

    def test_obvious_sources_are_placed_and_the_rest_wait_for_an_answer(self):
        q = quadrants.build(self.txns(), {}, date(2026, 12, 3))
        box = {x["code"]: x for x in q["quadrants"]}
        self.assertEqual((box["E"]["total_cents"], box["I"]["total_cents"], box["S"]["total_cents"], box["B"]["total_cents"]), (480000, 2500, 0, 0))
        self.assertTrue(box["E"]["sources"][0]["suggested"])
        self.assertEqual([g["key"] for g in q["unsorted"]], ["stripe-transfer|biz", "zelle-from-sam|chk"])   # biggest first, counted in no box
        self.assertEqual((q["unsorted_cents"], q["placed_cents"]), (154000, 482500))
        self.assertEqual((q["left_cents"], q["right_cents"]), (480000, 2500))

    def test_your_answers_move_the_money_between_the_sides(self):
        q = quadrants.build(self.txns(), {"stripe-transfer|biz": "B", "zelle-from-sam|chk": "X", "acme-payroll|chk": "S"}, date(2026, 12, 3))
        box = {x["code"]: x for x in q["quadrants"]}
        self.assertEqual((box["E"]["total_cents"], box["S"]["total_cents"], box["B"]["total_cents"]), (0, 480000, 150000))
        self.assertFalse(box["S"]["sources"][0]["suggested"])                                # your choice wins over the app's guess
        self.assertEqual(([g["key"] for g in q["not_income"]], q["unsorted"]), (["zelle-from-sam|chk"], []))
        self.assertEqual((q["left_share"], q["right_share"]), (round(480000 / 632500, 4), round(152500 / 632500, 4)))
        self.assertEqual(box["B"]["per_month_cents"], 12500)

    def test_answers_are_saved_and_checked(self):
        cfg = Path(tempfile.mkdtemp())
        known = {"stripe-transfer|biz", "zelle-from-sam|chk"}
        quadrants.save(cfg, "stripe-transfer|biz", "B", known)
        quadrants.save(cfg, "zelle-from-sam|chk", "X", known)
        quadrants.save(cfg, "zelle-from-sam|chk", None, known)                               # clearing one keeps the other
        self.assertEqual(quadrants.load(cfg), {"stripe-transfer|biz": "B"})
        for key, box in (("nope|x", "B"), ("stripe-transfer|biz", "Z")):
            with self.assertRaises(ValueError):
                quadrants.save(cfg, key, box, known)


class DailyBriefing(unittest.TestCase):
    def test_briefing_has_what_an_answer_needs(self):
        bills, seen = Budgeting().bills()
        today = date(2026, 12, 3)
        h = {"balances": {"as_of": "2026-12-02", "as_of_time": "2026-12-01T08:00:00", "source": "SimpleFIN"},
             "bank": health.account_outlook(bills, seen, Budgeting.ACCOUNTS, None, {"account_id": "chk", "typical_cents": 240000}, today),
             "spend": budget.pay_periods(bills, seen, Budgeting.ACCOUNTS, None, today), "budget": {}, "bills": bills, "nicknames": {"biz": "Side Business"},
             "actions": [{"id": "a", "group": "now", "level": "critical", "due": "2026-12-04", "title": "Alex, move $40", "why": "The insurance bill comes out.",
                          "detail": None, "link": {"label": "Open Example Bank", "url": "https://example.com"}},
                         {"id": "b", "group": "spending", "level": "warning", "due": None, "title": "Alex, cancel Fox", "why": "", "detail": None, "link": None}],
             "actions_hidden": []}
        data = {"health": h, "accounts": [{"id": "chk", "name": "Example Bank Checking 1111", "institution": "Example Bank", "type": "bank"},
                                          {"id": "biz", "name": "Business checking 2222", "institution": "Example Bank", "type": "bank"}]}
        new = [{"date": "2026-12-02", "amount_cents": -3500, "account_id": "chk", "merchant": "Overdraft fee", "description": "OVERDRAFT FEE",
                "category": "Fees & Interest", "kind": "spend"}]
        text = brief.render(data, {"connected": True, "last_sync": "2026-12-03T08:00:00", "messages": [{"msg": "Authentication failed for Example Bank"}]},
                            new, "2026-12-02T08:00:00", today, datetime(2026, 12, 3, 9, 0))
        for piece in ("MONEY CHECK for Thursday, Dec 3, 2026", "WARNING: that is older than a day and a half",         # 49 hours old
                      "WARNING, SimpleFIN says: Authentication failed for Example Bank",
                      "Example Bank Checking 1111 (Example Bank ...1111): $2,650.00", "already in the balance",
                      "Side Business (Example Bank ...2222): $400.00", "SHORT: this account would be at -$1,050.00 on Sun, Dec 20, after Card A autopay.",
                      "---- next paycheck: Thu, Dec 17 ----", "== AVAILABLE TO SPEND",
                      "Now to Wed, Dec 16 (14 days): $3,050.00 in the accounts, $2,500.00 scheduled out, so $550.00 available (about $39.29 a day).",
                      "1. [Urgent, by Tomorrow] Alex, move $40", "Button: Open Example Bank -> https://example.com",
                      "Dated today or tomorrow: Alex, move $40 (by Tomorrow)", "Cut subscriptions and spending (1 steps, not urgent):",
                      "Overdraft fee  <-- FEE OR RETURNED PAYMENT, mention it"):
            self.assertIn(piece, text)


class BalanceForecast(unittest.TestCase):
    """Projected bank balance by day: scheduled items plus everyday spending learned from history."""
    TODAY = date(2026, 12, 2)                                  # a Wednesday
    ACCOUNTS = {"chk": {"type": "bank"}, "biz": {"type": "bank"}, "card": {"type": "credit"}, "broker": {"type": "brokerage"}}
    OWN = {"1111": "chk", "2222": "biz", "4444": "card", "3333": "broker"}

    def txn(self, day, cents, acct="chk", kind="spend", category="Groceries", merchant="Shop", description=""):
        return {"account_id": acct, "date": day, "amount_cents": cents, "kind": kind, "category": category,
                "merchant": merchant, "description": description or merchant}

    def mondays(self, cents=-10000):
        """Thirteen weeks of the same purchase every Monday, ending Nov 30."""
        return [self.txn((date(2026, 11, 30) - health.timedelta(days=7 * w)).isoformat(), cents) for w in range(13)]

    def event(self, day, name, cents, kind, acct="chk"):
        return {"date": day, "name": name, "amount_cents": cents, "account_id": acct, "kind": kind, "affects_cash": True}

    def test_only_money_without_a_schedule_counts(self):
        t = self.txn
        streams = [{"charges": [{"account_id": "chk", "date": "2026-11-05", "amount_cents": 250000}]}]
        txns = [t("2026-11-05", -250000, category="Rent"),                                         # on the calendar already
                t("2026-11-19", 240000, kind="income", category="Income", merchant="Payroll"),      # so is the paycheck
                t("2026-11-20", -50000, kind="transfer", category="Card Payment"),                  # and card payments
                t("2026-11-10", -20000, kind="transfer", category="Transfer", description="ONLINE TRANSFER TO BUSINESS CHECKING XXXXXX2222 REF"),
                t("2026-11-10", 20000, acct="biz", kind="transfer", category="Transfer", description="ONLINE TRANSFER FROM EVERYDAY CHECKING XXXXXX1111"),
                t("2026-11-12", -80000, kind="transfer", category="Transfer", description="ONLINE TRANSFER REF TO PLATINUM CARD XXXXXXXXXXXX4444"),
                t("2026-11-11", -30000, kind="transfer", category="Transfer", description="ONLINE TRANSFER TO OTHER CORP CHECKING XXXXXX7777"),
                t("2026-11-12", 100000, kind="transfer", category="Transfer", description="BROKERAGE MONEYLINE"),
                t("2026-11-13", -4000, kind="transfer", category="Transfer", description="MONEY TRANSFER CASH APP CARD 8888"),
                t("2026-11-14", -15000, kind="transfer", category="Transfer", description="TRANSFER OUT"),   # no account number: paired below
                t("2026-11-15", 15000, acct="biz", kind="transfer", category="Transfer", description="TRANSFER IN"),
                t("2026-11-16", 7500, kind="income", category="Income", merchant="Zelle from a friend"),
                t("2026-11-17", -6000), t("2026-11-18", -900, acct="card")]
        got = sorted((x["date"], x["amount_cents"], kind) for x, kind in
                     forecast.classify(txns, self.ACCOUNTS, streams, self.OWN, "Payroll"))
        self.assertEqual(got, [("2026-11-11", -30000, "out"), ("2026-11-12", 100000, "topup"), ("2026-11-13", -4000, "out"),
                               ("2026-11-16", 7500, "in"), ("2026-11-17", -6000, "out")])

    def test_typical_day_follows_the_weekday_and_one_off_deposits_are_not_counted(self):
        txns = self.mondays() + [self.txn("2026-10-13", 100000, kind="income", category="Income", merchant="Zelle")]
        model = forecast.learn(txns, self.ACCOUNTS, [], self.OWN, None, self.TODAY)
        m = model["accounts"]["chk"]
        self.assertEqual((model["from"], model["to"]), (date(2026, 9, 7), date(2026, 11, 30)))   # do not invent history before the first row
        self.assertEqual(m["by_weekday"], [10000, 0, 0, 0, 0, 0, 0])                              # Monday is day 0
        self.assertEqual((m["inflow_per_day_cents"], m["in_total_cents"], m["in_weeks"]), (0, 100000, 1))
        weekly = self.mondays() + [self.txn((date(2026, 11, 27) - health.timedelta(days=7 * w)).isoformat(), 7000, kind="income",
                                            category="Income", merchant="Side job") for w in range(13)]
        self.assertEqual(forecast.learn(weekly, self.ACCOUNTS, [], self.OWN, None, self.TODAY)["accounts"]["chk"]["inflow_per_day_cents"], 1000)

    def test_projection_adds_everyday_spending_to_what_is_scheduled(self):
        model = forecast.learn(self.mondays(), self.ACCOUNTS, [], self.OWN, None, self.TODAY)
        events = [self.event("2026-12-04", "Paycheck (estimated)", 50000, "pay"), self.event("2026-12-08", "Rent", -30000, "bill"),
                  self.event("2026-12-09", "Your transfer to Business", -20000, "transfer"),
                  self.event("2026-12-09", "Your transfer from checking", 20000, "transfer", "biz")]
        p = forecast.project(model, events, {"accounts": {"chk": 1200.0, "biz": 50.0}, "as_of": "2026-12-02"}, self.ACCOUNTS, self.TODAY)
        day = {d["date"]: d for d in p["views"]["chk"]["days"]}
        self.assertEqual(p["views"]["chk"]["days"][0]["date"], "2026-12-02")                 # starts today, with nothing spent yet
        self.assertEqual([day[k]["expected_cents"] for k in ("2026-12-02", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09")],
                         [120000, 170000, 160000, 130000, 110000])
        self.assertEqual(day["2026-12-07"]["everyday_cents"], 10000)
        self.assertTrue(all(d["low_cents"] <= d["expected_cents"] for d in p["views"]["chk"]["days"]))
        both = {d["date"]: d["expected_cents"] for d in p["views"]["all"]["days"]}
        self.assertEqual(both["2026-12-09"], 125000 + 50000 - 10000 - 30000)                 # the move between your own accounts cancels out
        s = p["views"]["chk"]["summary"]
        self.assertEqual((s["next_payday"], s["lows"][0]["date"], s["below_zero"]), ("2026-12-04", "2026-12-02", None))

    def test_money_already_in_the_balance_is_left_out_of_the_projection(self):
        model = forecast.learn(self.mondays(), self.ACCOUNTS, [], self.OWN, None, self.TODAY)
        events = [dict(self.event("2026-12-02", "Paycheck (estimated)", 50000, "pay"), in_balance=True),
                  self.event("2026-12-16", "Paycheck (estimated)", 50000, "pay")]
        p = forecast.project(model, events, {"accounts": {"chk": 1000.0}, "as_of": "2026-12-01"}, self.ACCOUNTS, self.TODAY)
        v = p["views"]["chk"]
        self.assertEqual(v["days"][0]["expected_cents"], 100000)                             # not $1,500
        self.assertEqual(v["summary"]["next_payday"], "2026-12-16")

    def test_the_habit_numbers_follow_the_transactions(self):
        steady = forecast.habits(forecast.learn(self.mondays(), self.ACCOUNTS, [], self.OWN, None, self.TODAY))
        self.assertEqual((steady["weeks_learned"], [w["cents"] for w in steady["weeks"]]), (12, [10000] * 13))
        self.assertEqual(steady["observed_days"], 85)
        self.assertEqual((steady["usual_cents"], steady["recent_cents"], steady["before_cents"]), (round(130000 / 85), round(20000 / 14), round(20000 / 14)))
        self.assertEqual((steady["quiet_days"], steady["quiet_of"], steady["top"]), (25, 30, [{"name": "Shop", "cents": 130000}]))
        # two heavy Mondays a month ago, lighter since: the last two weeks read lower than the two before them
        better = self.mondays() + [self.txn("2026-11-09", -30000), self.txn("2026-11-16", -30000)]
        h = forecast.habits(forecast.learn(better, self.ACCOUNTS, [], self.OWN, None, self.TODAY))
        self.assertEqual((h["recent_cents"], h["before_cents"]), (round(20000 / 14), round(80000 / 14)))
        self.assertEqual(forecast.habits({"accounts": {}}), {})

    def test_days_since_the_balance_was_read_are_spent_too(self):
        model = forecast.learn(self.mondays(), self.ACCOUNTS, [], self.OWN, None, self.TODAY)
        p = forecast.project(model, [], {"accounts": {"chk": 1000.0}, "as_of": "2026-11-29"}, self.ACCOUNTS, self.TODAY)
        self.assertEqual(p["views"]["chk"]["days"][0]["expected_cents"], 90000)              # Monday Nov 30 came after the reading

    def test_heavy_stretches_set_the_cautious_line_and_running_out_becomes_an_action(self):
        lumpy = self.mondays() + [self.txn(f"2026-{m}", -40000) for m in ("09-09", "10-01", "10-22", "11-12", "11-25")]
        model = forecast.learn(lumpy, self.ACCOUNTS, [], self.OWN, None, self.TODAY)
        p = forecast.project(model, [self.event("2026-12-17", "Paycheck (estimated)", 100000, "pay")],
                             {"accounts": {"chk": 300.0}, "as_of": "2026-12-02"}, self.ACCOUNTS, self.TODAY)
        v = p["views"]["all"]
        self.assertLess(v["days"][14]["low_cents"], v["days"][14]["expected_cents"])          # two weeks out, a heavy stretch costs more
        self.assertTrue(v["summary"]["below_zero"] and v["summary"]["low_below_zero"] <= v["summary"]["below_zero"])
        h = {"bills": {"events": [], "shortfalls": []}, "cards": [], "waste": [], "projection": p,
             "debt": {"total_cents": 0, "limits_cents": 0, "monthly_interest_cents": 0}}
        acts = actions.build(h, {"chk": {"type": "bank", "name": "Checking"}}, {}, {"accounts": {"chk": 300.0}}, [], {}, self.TODAY)
        warn = next(a for a in acts if a["id"] == "forecast:runout:" + v["summary"]["below_zero"])
        self.assertEqual((warn["group"], warn["link"]["url"]), ("now", "#calendar"))
        self.assertIn("run out", warn["title"])


def _ts(day: str) -> int:
    from datetime import datetime, timezone
    y, m, d = map(int, day.split("-"))
    return int(datetime(y, m, d, 12, tzinfo=timezone.utc).timestamp())


class BankSync(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.data, self.cfg = self.tmp / "data", self.tmp / "config"
        self.cfg.mkdir()
        (self.cfg / "accounts.json").write_text(json.dumps({"accounts": [
            {"folder": "Checking", "id": "chk", "name": "Wells Fargo Everyday Checking 1111", "institution": "Wells Fargo", "type": "bank", "last4": ["1111"]},
            {"folder": "Card", "id": "card", "name": "Capital One Rewards Card 2222", "institution": "Capital One", "type": "credit", "last4": ["2222"]},
            {"folder": "Apple", "id": "apple", "name": "Apple Card", "institution": "Apple", "type": "credit", "last4": []}]}))
        (self.cfg / "balances.json").write_text(json.dumps({"as_of": "2026-12-01", "accounts": {"chk": 100.0}}))
        (self.cfg / "cards.json").write_text(json.dumps({"cards": [{"account_id": "card", "balance": 4200.00, "purchase_apr": 27.99}]}))
        (self.cfg / "profile.json").write_text(json.dumps({"never_import_last4": ["7777"]}))
        (self.cfg / "rules.json").write_text(json.dumps({"rules": []}))
        self.conn = db.connect(self.data / "t.db")
        for a in json.loads((self.cfg / "accounts.json").read_text())["accounts"]:
            self.conn.execute("INSERT INTO accounts(id, name, institution, type, folder) VALUES(?,?,?,?,?)",
                              (a["id"], a["name"], a["institution"], a["type"], a["folder"]))
        # what the CSVs already brought in
        importer.insert_transactions(self.conn, "chk", [RawTxn("2026-11-20", "NETFLIX.COM", -1799), RawTxn("2026-11-28", "CASH APP*ALEX", -2000),
                                                        RawTxn("2026-11-29", "CASH APP*ALEX", -2000), RawTxn("2026-11-30", "KROGER #123", -6500)], "Checking/a.csv")
        importer.insert_transactions(self.conn, "card", [RawTxn("2026-11-02", "PAYPAL *GODADDY", -900), RawTxn("2026-11-14", "AUTOPAY PYMT", 15000),
                                                         RawTxn("2026-11-19", "INTEREST CHARGE:PURCHASES", -9800), RawTxn("2026-11-26", "PP*GOOGLE ONE", -9999)], "Card/a.csv")
        self.conn.commit()
        simplefin.save_access(self.data, "https://user:secret@bridge.simplefin.org/simplefin")

    def tearDown(self):
        self.conn.close()

    def payload(self, extra_chk=(), card_flip=1):
        tx = lambda i, day, amt, desc, **kw: {"id": i, "posted": _ts(day), "amount": f"{amt:.2f}", "description": desc, **kw}  # noqa: E731
        return {"errlist": [{"code": "con.auth", "msg": "Authentication failed for Example Bank", "conn_id": "c9"}],
                "connections": [{"conn_id": "c1", "name": "Wells Fargo - Alex", "org_name": "Wells Fargo", "org_id": "wf", "sfin_url": "x"},
                                {"conn_id": "c2", "name": "Capital One", "org_id": "co", "sfin_url": "x"}],
                "accounts": [
                    {"id": "A1", "conn_id": "c1", "name": "EVERYDAY CHECKING ...1111", "currency": "USD", "balance": "2400.00",
                     "available-balance": "2350.00", "balance-date": _ts("2026-12-02"),
                     "transactions": [tx("t1", "2026-11-21", -17.99, "Netflix"), tx("t2", "2026-11-28", -20, "Cash App"),
                                      tx("t3", "2026-11-29", -20, "Cash App"), tx("t4", "2026-12-01", -65.00, "Kroger"),
                                      tx("t5", "2026-12-02", 1000, "Fidelity transfer"), tx("t6", "2026-12-03", -5, "Coffee", pending=True),
                                      *extra_chk]},
                    {"id": "A2", "conn_id": "c1", "name": "BUSINESS CHECKING ...7777", "currency": "USD", "balance": "750.00",
                     "balance-date": _ts("2026-12-02"), "transactions": [tx("w1", "2026-12-01", -50, "Other company thing")]},
                    {"id": "A3", "conn_id": "c2", "name": "Rewards Card ...2222", "currency": "USD", "balance": f"{-4200.00 * card_flip:.2f}",
                     "balance-date": _ts("2026-12-02"),
                     "transactions": [tx("k1", "2026-11-02", -9.00 * card_flip, "GoDaddy"), tx("k2", "2026-11-14", 150 * card_flip, "Payment"),
                                      tx("k3", "2026-11-19", -98.00 * card_flip, "Interest"), tx("k4", "2026-11-27", -99.99 * card_flip, "Google One"),
                                      tx("k5", "2026-12-01", -42.50 * card_flip, "New charge")]}]}

    def run_sync(self, payload, **kw):
        return simplefin.sync(self.conn, self.data, self.cfg, self.cfg / "rules.json", today=date(2026, 12, 2),
                              fetcher=lambda *a, **k: payload, **kw)

    def test_rejects_tokens_for_other_sites_without_calling_them(self):
        bad = base64.b64encode(b"https://evil.example/claim/abc").decode()
        for token in (bad, "not base64 at all!!", "", base64.b64encode(b"http://bridge.simplefin.org/claim/x").decode()):
            with self.assertRaises(simplefin.SimpleFinError):
                simplefin.claim(token)

    def test_access_file_is_protected(self):
        path = simplefin.access_path(self.data)
        if os.name == "nt":
            from finlib.credentials import WINDOWS_PREFIX
            self.assertTrue(path.read_bytes().startswith(WINDOWS_PREFIX))
            self.assertNotIn(b"user:secret", path.read_bytes())
            self.assertEqual(simplefin.load_access(self.data), "https://user:secret@bridge.simplefin.org/simplefin")
        else:
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_suggest_matches_by_last4_and_skips_the_account_never_to_import(self):
        accounts, messages = simplefin.normalize(self.payload())
        guess = simplefin.suggest(accounts, simplefin.my_accounts(self.cfg), ("7777",))
        self.assertEqual(guess, {"A1": "chk", "A2": "skip", "A3": "card"})
        self.assertEqual(messages, [{"code": "con.auth", "msg": "Authentication failed for Example Bank"}])
        self.assertEqual(len(accounts[0]["transactions"]), 5)   # the pending one is left out

    def test_sync_adds_only_what_the_csvs_missed(self):
        simplefin.set_matches(self.cfg, {"A1": "chk", "A2": "skip", "A3": "card"})
        out = self.run_sync(self.payload())
        self.assertEqual((out["added"], out["accounts"], out["unmatched"]), (2, 2, 0))   # the $1,000 deposit and the new card charge
        again = self.run_sync(self.payload(), force=True)
        self.assertTrue(again.get("skipped"))                                              # too soon: protects the daily quota
        db.set_meta(self.conn, "simplefin_last_sync", "2026-12-01T00:00:00")
        self.assertEqual(self.run_sync(self.payload())["added"], 0)                         # same data again adds nothing
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM transactions").fetchone()["n"]
        self.assertEqual(rows, 10)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) AS n FROM transactions WHERE description LIKE '%Other company%'").fetchone()["n"], 0)
        balances = json.loads((self.cfg / "balances.json").read_text())
        self.assertEqual(balances["accounts"]["chk"], 2350.00)                              # available balance
        self.assertEqual(json.loads((self.cfg / "cards.json").read_text())["cards"][0]["balance"], 4200.00)

    def test_sync_keeps_the_banks_own_date_and_what_is_pending(self):
        simplefin.set_matches(self.cfg, {"A1": "chk", "A2": "skip", "A3": "card"})
        self.run_sync(self.payload())
        balances = json.loads((self.cfg / "balances.json").read_text())
        self.assertEqual(balances["as_of"], balances["as_of_time"][:10])                   # the bank's day, not the day of the sync
        self.assertEqual(balances["posted"], {"chk": 2400.00})
        self.assertEqual(balances["pending"], [{"account_id": "chk", "date": "2026-12-03", "amount_cents": -500, "description": "Coffee"}])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) AS n FROM transactions WHERE description LIKE '%Coffee%'").fetchone()["n"], 0)

    def test_the_right_last_four_digits_beat_a_look_alike_listed_first(self):
        mine = [{"id": "broker", "name": "Fidelity", "institution": "Fidelity", "type": "brokerage", "last4": ["3333"]}]
        listed = [{"id": "F1", "org": "Fidelity Investments", "name": "BrokerageLink (5555)"},
                  {"id": "F2", "org": "Fidelity Investments", "name": "Individual - TOD (3333)"},
                  {"id": "F3", "org": "Fidelity Investments", "name": "Rollover IRA (6666)"}]
        self.assertEqual(simplefin.suggest(listed, mine), {"F1": "skip", "F2": "broker", "F3": "skip"})

    def test_card_amounts_reported_backwards_are_flipped(self):
        simplefin.set_matches(self.cfg, {"A1": "chk", "A2": "skip", "A3": "card"})
        self.run_sync(self.payload(card_flip=-1))
        new = self.conn.execute("SELECT amount_cents FROM transactions WHERE description = 'New charge'").fetchone()
        self.assertEqual(new["amount_cents"], -4250)                                        # still a purchase (money out)
        self.assertEqual(json.loads((self.cfg / "cards.json").read_text())["cards"][0]["balance"], 4200.00)

    def test_unmatched_accounts_wait_for_an_answer(self):
        out = self.run_sync(self.payload())
        self.assertEqual((out["added"], out["unmatched"]), (0, 3))
        st = simplefin.status(self.conn, self.data, self.cfg)
        self.assertEqual((st["connected"], st["needs_matching"]), (True, 3))
        self.assertEqual({a["id"]: a["suggested"] for a in st["accounts"]}, {"A1": "chk", "A2": "skip", "A3": "card"})
        self.assertNotIn("secret", json.dumps(st))

    def test_later_csv_import_skips_synced_rows(self):
        simplefin.set_matches(self.cfg, {"A1": "chk", "A2": "skip", "A3": "card"})
        self.run_sync(self.payload())
        added = importer.insert_transactions(self.conn, "chk", [RawTxn("2026-12-02", "ONLINE TRANSFER FROM FIDELITY", 100000),
                                                                RawTxn("2026-12-03", "STARBUCKS", -650)], "Checking/b.csv")
        self.assertEqual(added, 1)


if __name__ == "__main__":
    unittest.main()
