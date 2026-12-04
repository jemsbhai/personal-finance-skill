"""A worksheet to bring to a free session with a nonprofit credit counselor.

It collects what the counselor asks for (every card, your income, your average monthly spending)
from the same numbers as the dashboard, and shows the arithmetic for a debt management plan.
The agency and the card companies set the real rates, fees and payment; nothing here is advice.
"""
from __future__ import annotations

import os
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .actions import loan
from .health import _add_months

FILE = "credit-counseling-prep.md"
PLAN_RATE = 8.0  # the usual "about 8%" average for nonprofit plans; every card company sets its own


def _money(cents: int, exact: bool = False) -> str:
    return f"${cents / 100:,.2f}" if exact else f"${cents / 100:,.0f}"


def budget(txns: list[dict], today: date, months: int = 3) -> dict:
    """Average monthly spending by category over the last full months. Card interest and fees are
    kept apart, because a plan replaces them."""
    end = today.replace(day=1)
    start = _add_months(end, -months)
    lo, hi = start.isoformat(), end.isoformat()
    spend: dict[str, int] = defaultdict(int)
    for t in txns:
        if t["kind"] == "spend" and lo <= t["date"] < hi:
            spend[t["category"]] -= t["amount_cents"]
    avg = {c: round(v / months) for c, v in spend.items()}
    interest = avg.pop("Fees & Interest", 0)
    rows = sorted(((c, v) for c, v in avg.items() if v > 0), key=lambda r: -r[1])
    return {"from": start, "to": end - timedelta(days=1), "months": months, "rows": rows,
            "interest_cents": interest, "refunds_cents": -sum(v for v in avg.values() if v < 0),
            "living_cents": sum(avg.values())}


def other_income(txns: list[dict], today: date, payroll: str | None, months: int = 3) -> int:
    """Average monthly income that isn't the paycheck, over the same months as the budget."""
    end = today.replace(day=1)
    lo, hi = _add_months(end, -months).isoformat(), end.isoformat()
    return round(sum(t["amount_cents"] for t in txns if t["kind"] == "income" and lo <= t["date"] < hi
                     and t["merchant"] != payroll) / months)


def plan_cost(cards: list[dict], rate: float = PLAN_RATE, years: tuple[int, ...] = (3, 4, 5)) -> list[dict]:
    """Payment and total interest if these cards were paid off at one rate. Cards with a rate of
    their own in 'plan_rate' (a card company that gives no cut) keep that rate."""
    out = []
    for y in years:
        pay = interest = 0
        for c in cards:
            p, i = loan(c["balance_cents"], c.get("plan_rate", rate), y * 12)
            pay, interest = pay + p, interest + i
        out.append({"years": y, "payment_cents": pay, "interest_cents": interest})
    return out


# ---------------------------------------------------------------- what agencies and card companies publish
# General notes from agency, NFCC, card-company and state pages (see SOURCES; checked Dec 2026). They describe
# what usually happens; the counselor's written proposal is what counts. Card-company notes are keyed by the
# start of an account id from config/accounts.json ("capone-...", "apple-..."), like the "Open <bank>" buttons.

FIXED = ("Rent", "Insurance", "Internet", "Electricity", "Phone", "Utilities", "Loans & Buy Now Pay Later")

# Rates are averages an agency published for accounts it enrolled, not offers.
NO_CUT = ("apple-",)                       # Goldman Sachs: no rate cut in a plan, per Money Fit
PLAN_RATES = (("capone-", 10.96), ("amazon-", 13.88), ("bofa-", 7.01))   # DebtWave's averages, 2010-2024
CREDITOR_NOTES: tuple[tuple[str, str], ...] = (
    ("capone-", "Capital One accounts averaged about 11% at one agency."),
    ("wf-", "Wells Fargo works with these plans; no rate published. Ask."),
    ("amazon-", "Synchrony accounts averaged about 14% at one agency."),
    ("apple-", "No rate cut, one agency says. Ask Apple for its own payment assistance plan."),
    ("bofa-", "Bank of America personal cards averaged about 7% at one agency."),
    ("pnc-", "No rate published. Ask."),
)
BUSINESS_NOTE = "Business card: ask if it can go in."
WHO = (
    "You only need one agency. Look for a nonprofit member of the NFCC (National Foundation for Credit Counseling). "
    "NFCC hands you to a member agency: the \"Get Connected\" form on nfcc.org asks for your name, ZIP, email and phone, "
    "and for consent to calls and texts from NFCC and its agencies.",
    "",
    "- Use the phone number on the agency's own website, not one from an ad, an email or a call you received.",
    "- Ask for the setup fee and the monthly fee before you agree to anything (section 5).",
    "- If you use an agency's online form, type it in yourself. An agency's terms may say the information must come from you, "
    "and may bar automated tools and AI assistants from its site.",
    "",
    "Have this page open, plus a recent pay stub. The counselor pulls your credit report with your permission; NFCC says that's a soft pull that doesn't affect your score. "
    "You give your own Social Security number and bank details; never give them to someone who called you.",
)
# Each state sets its own fee limit. One state's rule is shown as an example, not as the rule where you live.
FEE_NOTE = ("**Agency fees come on top.** State law often limits them, and the limit differs from state to state. "
            "Example: Florida caps them at $50 to set up and, each month, the lesser of 15% of your payment or $75 "
            "(Florida Statutes 817.802). Ask the agency what the limit is where you live, and get its fees in writing.")
# What an agency's agreement box usually covers. These are things to look for in the agency's own terms, not its answers.
AGREEMENT = (
    "How a dispute is settled: in court, or only by arbitration.",
    "Whether it pulls your credit report, and whether that shows as a hard inquiry.",
    "How it may contact you (email, texts, automated calls) at the contact details you give.",
    "When a fee is charged, and whether you can cancel a plan at any time.",
    "Who your information is shared with.",
)
AFTER = (
    "**The session.** The counselor goes through your income, your spending and each debt, and pulls your credit report with your permission.",
    "**A written plan.** If a debt management plan fits, it shows the payment, the length and the fees. You can say no.",
    "**Proposals go out.** If you agree, the agency sends a proposal to each card company. Ask how long that takes, and keep paying every card yourself until the agency tells you the plan has started.",
    "**Cards in the plan close.** Move anything that bills them first (section 7).",
    "**One payment a month** to the agency, which pays the card companies. Check each statement for the new rate.",
)
# (who it is for, the source): None is for everyone; "no_cut" and "business" are listed only when such a card is on the sheet.
SOURCES: tuple[tuple[str | None, str], ...] = (
    (None, "NFCC, home page and \"Get Connected\" form: https://www.nfcc.org/"),
    (None, "NFCC, counseling and your credit score: https://www.nfcc.org/faqs/will-financial-counseling-hurt-your-credit-score/"),
    (None, "Florida Statutes 817.802 (2026), the fee limits used as the example: https://www.flsenate.gov/Laws/Statutes/2026/817.802"),
    ("no_cut", "Money Fit (nonprofit agency) on Apple Card and Goldman Sachs, reviewed Jan 2026: https://www.moneyfit.org/goldman-sachs/"),
    ("no_cut", "Apple, Apple Card payment assistance, Feb 23, 2026: https://support.apple.com/en-us/109300"),
    (None, "DebtWave (nonprofit agency), average plan rates by card company, 2010-2024: https://debtwave.org/credit-card-hardship-programs/"),
    ("business", "Consolidated Credit, which debts can go in a plan (business cards): https://www.consolidatedcredit.org/debt-management-program/what-debts-can-be-included/"),
    (None, "myFICO, debt management plans and scores: https://www.myfico.com/credit-education/blog/debt-management-score"),
)


def note_for(account_id: str, business: bool = False) -> str:
    """What is published about this card's company. A business card says so first."""
    issuer = next((text for prefix, text in CREDITOR_NOTES if account_id.startswith(prefix)), None)
    if business:
        return BUSINESS_NOTE + (" " + issuer if issuer else "")
    return issuer or "Ask the counselor."


def guess_rate(card: dict) -> dict:
    """The rate to use for one card in the "closer guess": today's rate where the card company
    gives no cut, the average an agency published for that company, else nothing (the usual 8%)."""
    acct = card["account_id"]
    if acct.startswith(NO_CUT):
        return {"plan_rate": card["apr"], "no_cut": True} if card["apr"] else {}
    rate = next((r for prefix, r in PLAN_RATES if acct.startswith(prefix)), None)
    return {"plan_rate": min(rate, card["apr"] or rate)} if rate else {}


def groups(cards: list[dict]) -> dict[str, list[dict]]:
    """Cards that owe money, split the way a plan treats them: personal cards whose companies
    usually cut the rate, cards whose company gives no cut, and business cards."""
    owing = [c for c in cards if c["balance_cents"] > 0]
    return {"cut": [c for c in owing if not c.get("business") and not c.get("no_cut")],
            "no_cut": [c for c in owing if not c.get("business") and c.get("no_cut")],
            "business": [c for c in owing if c.get("business")]}


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _flagged(cards: list[dict], text: str) -> int:
    return sum(1 for c in cards if any(f["text"] == text for f in c.get("flags") or []))


def _no_cut(cards: list[dict]) -> bool:
    return any(c["account_id"].startswith(NO_CUT) for c in cards)


def sources(cards: list[dict]) -> list[str]:
    """The sources behind what the sheet says, for the cards this person has."""
    have = {"no_cut": _no_cut(cards), "business": bool(groups(cards)["business"])}
    return [text for need, text in SOURCES if need is None or have[need]]


def short_notes(cards: list[dict]) -> list[str]:
    """The cautions for the short version, written for the cards this person has (biggest balance first)."""
    notes = ["\"About 8%\" is an average, not a promise: every card company sets its own rate."]
    if _no_cut(cards):
        biggest = cards[0]["account_id"].startswith(NO_CUT)
        notes.append("**One agency says the bank behind Apple Card (Goldman Sachs) gives no rate cut in these plans"
                     + (", and Apple Card is your biggest balance" if biggest else "") + ".** "
                     "Apple runs its own payment assistance plans instead; its support page says they may lower the interest or let you pay "
                     "the balance off over time with no interest. You ask in the Wallet app (section 8).")
    business = len(groups(cards)["business"])
    if business:
        notes.append(f"**{_count(business, 'of your cards is a business card', 'of your cards are business cards')}.** "
                     "One agency says a business card can qualify when you're personally liable for it, "
                     f"but cards used only for the business usually don't. Ask about {'it' if business == 1 else 'them'} first.")
    return notes


def questions(cards: list[dict]) -> list[str]:
    """What to ask before saying yes, written for the cards this person has."""
    business = len(groups(cards)["business"])
    over, late = _flagged(cards, "Over the limit"), _flagged(cards, "Past due")
    out = ["\"Which of my cards can go in the plan?"
           + (f" {_count(business, 'is a business card', 'are business cards')} in my name.\"" if business else "\""),
           "\"What rate will each card company give? Please go card by card.\""]
    if _no_cut(cards):
        out.append("\"Does Goldman Sachs give any rate cut on an Apple Card in your plans? If not, should it go in the plan at all?\" "
                   "Separately, ask Apple: Wallet → Apple Card → More → Account Details → Message, and type \"payment assistance plan options\". "
                   "Ask Apple whether the plan lowers the rate, whether the card stays usable, and what it puts on your credit report.")
    out += ["\"What is my monthly payment, for how many months, and what are your setup and monthly fees?\"",
            "\"Which cards get closed, and when? Can one stay open for emergencies" + (" or for business expenses" if business else "") + "?\""]
    if over or late:
        trouble = [_count(over, "card is over its limit", "cards are over their limits")] if over else []
        trouble += [_count(late, "card is past due", "cards are past due")] if late else []
        out.append(f"\"{' and '.join(trouble)}. Will the card companies stop those fees and mark the accounts current?\"")
    out += ["\"Until the plan starts, do I keep paying each card myself? When is my first payment to you, and what happens to my autopays?\"",
            "\"What will show on my credit report?\" (FICO says it doesn't score the plan itself. Closed accounts and on-time or late payments still count.)",
            "\"What happens if I miss a payment, or want to leave the plan?\"",
            "\"Can I see the whole proposal in writing before I agree?\""]
    return out


# ---------------------------------------------------------------- the worksheet

def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(r) + " |" for r in rows]


def _rate(c: dict) -> str:
    if not c["apr"]:
        return "not confirmed"
    return f"{c['apr']:.2f}%" + (" (estimated)" if c["apr_estimated"] else "")


def write_prep(data: dict, path: Path, today: date | None = None) -> Path:
    """Write the worksheet as a Markdown file from what the dashboard already knows."""
    today = today or date.today()
    h = data["health"]
    cards = [dict(c, **guess_rate(c)) for c in h["cards"] if c["balance_cents"] > 0]
    cards.sort(key=lambda c: -c["balance_cents"])
    g = groups(cards)
    debt = sum(c["balance_cents"] for c in cards)
    interest = h["debt"]["monthly_interest_cents"]
    rated = [c for c in cards if c["apr"]]
    wapr = sum(c["balance_cents"] * c["apr"] for c in rated) / max(1, sum(c["balance_cents"] for c in rated))
    paying = sum(c.get("payment_used_cents") or 0 for c in cards)
    pay = h["income"].get("pay") or {}
    b = budget(data["transactions"], today)
    side = other_income(data["transactions"], today, pay.get("source"))
    span = f"{b['from']:%b} to {b['to']:%b %Y}"
    business = len(g["business"])
    in_my_name = f", {_count(business, 'of them a business card', 'of them business cards')} in my name" if business else ""

    def total(group: list[dict]) -> int:
        return sum(c["balance_cents"] for c in group)

    out = ["# Credit counseling prep sheet", "",
           f"Made {today:%b} {today.day}, {today.year} from your own accounts, for a free session with a nonprofit credit counselor. "
           "It's a worksheet, not advice: the agency and your card companies set the real rates, fees and payment.", "",
           "## The short version", "",
           f"- You owe **{_money(debt)}** on {len(cards)} cards at about {wapr:.0f}% on average. Interest is about **{_money(interest)} a month**.",
           "- A nonprofit plan (a \"debt management plan\") is not a loan. The agency asks each card company for a lower rate, "
           "you make one payment a month to the agency, and the cards in the plan are closed.",
           *[f"- {line}" for line in short_notes(cards)],
           "- The first session is free, and you can say no after you see the numbers.", "",
           "## 1. Who to call", "", *WHO, "",
           "**What to say:**", "",
           f"> \"I'd like a free credit counseling session to see whether a debt management plan fits. I owe about {_money(round(debt, -5))} "
           f"on {len(cards)} credit cards{in_my_name}, and I have my balances, income and budget in front of me.\"", "",
           "**Before you tick an agency's agreement box, read what its terms say about:**", "", *[f"- {line}" for line in AGREEMENT], "",
           "## 2. Your cards", ""]
    out += _table(["Card", "Kind", "Owed", "Rate now", "Interest a month", "You pay now", "In a plan, usually"],
                  [[c["name"], "business" if c["business"] else "personal", _money(c["balance_cents"], True), _rate(c),
                    _money(c["monthly_interest_cents"]) if c["monthly_interest_cents"] else "?",
                    _money(c["payment_used_cents"]) if c.get("payment_used_cents") else "no set payment", note_for(c["account_id"], c["business"])]
                   for c in cards])
    flagged = [f"{c['name']}: {', '.join(f['text'].lower() for f in c['flags'])}" for c in cards if c["flags"]]
    out += ["", f"**Total owed: {_money(debt, True)}.** You send about {_money(paying)} a month to these cards today (autopays and minimums)."]
    if flagged:
        out += ["", "The counselor will also want to know: " + "; ".join(flagged) + "."]
    out += ["", "## 3. Your income", ""]
    if pay:
        out.append(f"- Paycheck: **{_money(pay['typical_cents'], True)}** {pay['cadence'].lower()} from {pay['source']}, about "
                   f"**{_money(pay['per_month_cents'])} a month** after taxes.")
    out += [f"- Other deposits: about {_money(side)} a month on average ({span}). They come and go, so don't count on them.",
            f"- Salary before taxes: {_money(h['income']['gross_year_cents'])} a year.", "",
            f"## 4. Your monthly spending (average of {span})", ""]
    out += _table(["Category", "A month"], [[c, _money(v)] for c, v in b["rows"]])
    out += ["", f"**About {_money(b['living_cents'])} a month**" + (f" after {_money(b['refunds_cents'])} of refunds" if b["refunds_cents"] else "") +
            f", not counting card interest and fees (about {_money(b['interest_cents'])} a month). Purchases on cards count here on the day you made them."]

    out += ["", "## 5. What a plan could cost", "",
            "Arithmetic only. A plan pays every card off in 3 to 5 years; the agency proposes the length and the card companies set the rates.", ""]
    flat = [{k: v for k, v in c.items() if k != "plan_rate"} for c in cards]
    personal = [c for c in cards if not c["business"]]
    rows = []
    for label, group in ((f"If every card got {PLAN_RATE:.0f}%", flat),
                         ("Closer guess: each card company's published average, no cut on a card whose bank gives none", cards),
                         ("Closer guess, personal cards only (if the business cards can't go in)", personal if len(personal) < len(cards) else [])):
        if group:
            rows.append([label, _money(total(group))] +
                        [f"{_money(x['payment_cents'])} a month, {_money(x['interest_cents'])} interest" for x in plan_cost(group)])
    out += _table(["", "Owed", "3 years", "4 years", "5 years"], rows)
    for c in g["no_cut"]:
        keep, _ = loan(c["balance_cents"], c["plan_rate"], 60)
        zero, _ = loan(c["balance_cents"], 0, 60)
        out += ["", f"{c['name']} is the swing. At today's {c['plan_rate']:.2f}% it is {_money(keep)} of that 5-year payment; "
                f"on a no-interest payoff plan from the card company it would be {_money(zero)}."]
    if g["business"]:
        left = sum(c.get("payment_used_cents") or 0 for c in g["business"])
        out += ["", f"Business cards left out of a plan keep their own rates and payments ({_money(total(g['business']))} owed, "
                f"about {_money(left)} a month going to them today)."]
    out += ["", FEE_NOTE, "",
            "## 6. The hard part: living without the cards", "",
            "Cards in a plan are closed, so the plan only works if a month's spending fits inside a month's pay. "
            f"Over {span}, this is how it came out:", ""]
    plan5 = plan_cost(cards)[-1]["payment_cents"]
    income = pay.get("per_month_cents", 0)
    lo, hi = b["from"].isoformat(), (b["to"] + timedelta(days=1)).isoformat()
    gone = [s for s in data["recurring"] if s.get("status") == "canceled"]
    ended = round(sum(c["amount_cents"] for s in gone for c in s["charges"] if lo <= c["date"] < hi) / b["months"])
    short = b["living_cents"] - ended + plan5 - income
    out += _table(["", "A month"],
                  [["Pay after taxes", _money(income)],
                   ["Spending, before any card payment", "−" + _money(b["living_cents"])]] +
                  ([["Already cancelled or paid off since then", "+" + _money(ended)]] if ended > 0 else []) +
                  [["Plan payment (the closer guess, 5 years, before the agency fee)", "−" + _money(plan5)],
                   ["**Short**" if short > 0 else "**Left over**", f"**{_money(abs(short))}**"]])
    flexible = [f"{c} {_money(v)}" for c, v in b["rows"] if c not in FIXED][:5]
    out += ["", (f"Other deposits (about {_money(side)} a month lately) would cover part of that when they come in. " if side > 0 and short > 0 else "") +
            ("Today the gap lands on the cards; in a plan it can't. " if short > 0 else "") +
            "The counselor builds this budget with you, and it's the part of the session that decides whether a plan is workable."]
    if short > 0 and flexible:
        out += ["", "The biggest lines that aren't fixed bills: " + ", ".join(flexible) + "."]
    types = {a["id"]: a["type"] for a in data["accounts"]}
    names = {c["account_id"]: c["name"] for c in h["cards"]}
    on_cards = [s for s in data["recurring"] if not s["stopped"] and not s["possible"] and s.get("status") not in ("cancel", "canceled", "ignore")
                and s["charges"] and types.get(s["charges"][0]["account_id"]) == "credit"]
    if on_cards:
        out += ["", "## 7. Charges that bill a card today", "",
                "When a card closes, anything that bills it stops going through. These would need to move to your debit card or bank account first:", ""]
        out += _table(["Charge", "Amount", "Bills"],
                      [[s["name"], f"{_money(s['typical_cents'], True)} {s['cadence'].lower()}",
                        names.get(s["charges"][0]["account_id"], s["charges"][0]["account_id"])] for s in on_cards])
    out += ["", "## 8. Ask before you say yes", "", *[f"{i}. {q}" for i, q in enumerate(questions(cards), 1)], "",
            "## 9. What happens after the call", "", *[f"{i}. {s}" for i, s in enumerate(AFTER, 1)], "",
            "## 10. Notes from the call", ""]
    out += _table(["Card", "Allowed in the plan?", "New rate", "Fees waived?", "Closes when?"], [[c["name"], "", "", "", ""] for c in cards])
    out += ["", "| | |", "|---|---|", "| Agency and counselor | |", "| Monthly payment | |", "| Setup fee and monthly fee | |",
            "| Length of the plan | |", "| First payment date | |", "",
            "When you have the proposal, put each card's new rate and payment in config/cards.json so the dashboard uses the real numbers.", "",
            "## Sources", "", *[f"- {s}" for s in sources(cards)]]
    os.makedirs(path.parent, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    return path
