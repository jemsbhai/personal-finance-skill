"""Quick actions: the few things to do now, each written as one plain sentence.

Built from the money-health results. Every action has a stable id so "Done" and "Later"
are remembered. Nothing here moves money or cancels anything: the person does that.

Groups: now (urgent), interest (ways to lower what the debt costs), spending (subscriptions
and habits). The interest items are steps to get real numbers, not recommendations.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

LINKS = (
    ("wf-", "Open Wells Fargo", "https://connect.secure.wellsfargo.com/accounts/start"),
    ("capone-", "Open Capital One", "https://myaccounts.capitalone.com/"),
    ("bofa-", "Open Bank of America", "https://secure.bankofamerica.com/myaccounts/brain/redirect.go?target=accountsoverview"),
    ("pnc-", "Open PNC", "https://www.pnc.com/"),
    ("apple-", "Open Apple Card", "https://card.apple.com/"),
    ("amazon-", "Open Amazon card", "https://www.amazon.com/cpe/yourpayments/wallet"),
    ("fidelity", "Open Fidelity", "https://digital.fidelity.com/"),
)
LEVEL_RANK = {"critical": 0, "serious": 1, "warning": 2, "ok": 3}
GROUP_RANK = {"now": 0, "interest": 1, "spending": 2}
# Files in reports/ that a to-do item can open. reports/ is private (it is not in git), so none of them
# may exist: a button that points under /reports/ is shown only while its file is there (drop_missing_links).
CALL_SCRIPTS = "/reports/call-scripts.md"                  # notes of your own on what to say to each card company
RESEARCH = "/reports/debt-consolidation-research.md"       # notes of your own comparing ways to refinance
PREP = "/reports/credit-counseling-prep.md"                # written by: python3 fin.py counseling-prep
# The chosen path: a nonprofit debt management plan. The prep sheet (finlib/counseling.py) carries the
# detail and the sources.
DMP_LINK = {"label": "Open NFCC", "url": "https://www.nfcc.org/"}
DMP_WHY = ("You picked the nonprofit plan for your {debt} on {cards} cards. The first session is free and you can still say no "
           "afterwards. Run python3 fin.py counseling-prep to put your cards, income and budget on one page to read from.")
DMP_DETAIL = ("\"About 8%\" is an average. Ask what rate each card company will give (some give no cut, and business cards may "
              "not qualify), and get each card's rate, the payment and the fee in writing before you agree.")


def link_for(acct: str) -> dict | None:
    for prefix, label, url in LINKS:
        if acct.startswith(prefix):
            return {"label": label, "url": url}
    return None


def _d(s: str) -> date:
    return date.fromisoformat(s)


def nice(d: date) -> str:
    return f"{d:%a}, {d:%b} {d.day}"


def money(cents: int, exact: bool = False) -> str:
    return f"${cents / 100:,.2f}" if exact else f"${cents / 100:,.0f}"


def short_bill(name: str) -> str:
    """'Example Rewards Card ...1111 payment' -> 'Example Rewards Card'."""
    name = re.sub(r"\s*·\s*\$[\d,.]+", "", name)
    return re.sub(r"\s*\.\.\.\d{4}", "", name).replace(" payment", "")


def loan(principal_cents: int, apr: float, months: int) -> tuple[int, int]:
    """Monthly payment and total interest for a fixed-rate loan."""
    r = apr / 1200
    pay = principal_cents * r / (1 - (1 + r) ** -months) if r else principal_cents / months
    return round(pay), round(pay * months - principal_cents)


def addressed(text: str, name: str = "", keep_case: bool = False) -> str:
    """A title said to the person: 'Alex, pay $40 more ...' with a first name, 'Pay $40 more ...' without one.
    keep_case leaves the first letter alone, for a title that starts with somebody else's name."""
    if name:
        return f"{name}, {text}"
    return text if keep_case else text[:1].upper() + text[1:]


def build(h: dict, accounts: dict[str, dict], nick: dict[str, str], balances: dict, streams: list[dict],
          subs_seen: dict, today: date, name: str = "", plan: str | None = None) -> list[dict]:
    """name is the first name from config/profile.json ("first_name"); leave it out and the titles simply
    start with a capital letter. plan is the way of paying the debt down that the person has chosen
    (config/profile.json, "debt_plan"); "nonprofit_dmp" puts the call to a credit counselor with the urgent things."""
    acts: list[dict] = []
    name = (name or "").strip()

    def to(text: str, keep_case: bool = False) -> str:
        return addressed(text, name, keep_case)

    events = h["bills"]["events"]
    bal_now = {k: round(v * 100) for k, v in (balances.get("accounts") or {}).items()}

    def label(acct: str) -> str:
        return nick.get(acct) or accounts.get(acct, {}).get("name", acct)

    def add(aid, group, level, title, why, *, kind="task", due=None, link=None, detail=None, order=50, **extra):
        acts.append({"id": aid, "group": group, "level": level, "kind": kind, "due": due.isoformat() if due else None,
                     "title": title, "why": why, "detail": detail, "link": link, "order": order, **extra})

    # ------------------------------------------------------------------ now
    # A bank account is about to go below zero: how much to move, from where, by when.
    reserved_sources: dict[str, int] = defaultdict(int)
    for sf in h["bills"]["shortfalls"]:
        acct = sf["account_id"]
        mine = [e for e in events if e["account_id"] == acct and e.get("balance_after_cents") is not None and not e.get("in_balance")]
        first_neg = next((e for e in mine if e["balance_after_cents"] < 0), None)
        if not first_neg:
            continue
        first_bad = _d(first_neg["date"])
        sources = [k for k in bal_now if k != acct and accounts.get(k, {}).get("type") == "bank"]
        refill = next((_d(e["date"]) for e in events if e["account_id"] in [acct] + sources and e["kind"] == "pay"
                       and not e.get("in_balance") and _d(e["date"]) > first_bad), first_bad + timedelta(days=14))
        window = [e for e in mine if _d(e["date"]) < refill]
        need = max(-e["balance_after_cents"] for e in window)
        amount = int(math.ceil(need / 1000.0)) * 1000  # round up to the next $10
        before = first_neg["balance_after_cents"] - first_neg["amount_cents"]
        covered = [e for e in window if e["amount_cents"] < 0 and e["kind"] != "transfer" and _d(e["date"]) >= first_bad]
        due = max(today, first_bad - timedelta(days=1))

        def spare(k: str) -> int:
            """The least the other account will hold from the day of the move until its own next paycheck:
            what it can give without going short on its own scheduled items."""
            evs = [e for e in events if e["account_id"] == k and e.get("balance_after_cents") is not None]
            earlier = [e for e in evs if _d(e["date"]) < due]
            level = earlier[-1]["balance_after_cents"] if earlier else bal_now[k]
            payday = next((_d(e["date"]) for e in evs if e["kind"] == "pay" and not e.get("in_balance") and _d(e["date"]) > due), None)
            scheduled_low = min([level] + [e["balance_after_cents"] for e in evs if _d(e["date"]) >= due
                                           and (payday is None or _d(e["date"]) < payday)])
            projected = (((h.get("projection") or {}).get("views") or {}).get(k) or {}).get("days", [])
            projected_lows = [d["expected_cents"] for d in projected if _d(d["date"]) >= due
                              and (payday is None or _d(d["date"]) < payday)]
            low = min([scheduled_low] + projected_lows)
            unallocated = sum(e.get("reserve_cents", 0) for e in events if not e.get("pay_from")
                              and (payday is None or _d(e["date"]) < payday))
            if not projected_lows:
                unallocated += sum(e.get("reserve_cents", 0) for e in events if e.get("pay_from") == k
                                   and (payday is None or _d(e["date"]) < payday))
            return low - reserved_sources[k] - unallocated

        source = max(sources, key=spare) if sources else None
        if source and spare(source) < amount:
            source = None                     # nobody can spare it: say so instead of pointing at an account that would then go short
        if source:
            reserved_sources[source] += amount
        add(f"transfer:{acct}:{first_bad.isoformat()}", "now", "critical",
            to(f"transfer {money(amount)} to your {label(acct)} account" + (" today" if due <= today else f" by {nice(due)}")),
            f"Your {short_bill(first_neg['name'])} payment of {money(-first_neg['amount_cents'], True)} comes out {nice(first_bad)}, "
            f"but the account will only have {money(before, True)}. That means an overdraft fee or a bounced payment.",
            kind="transfer", due=due, link=link_for(acct), order=10,
            detail="Covers " + ", ".join(f"{short_bill(e['name'])} {money(-e['amount_cents'])} ({_d(e['date']):%b} {_d(e['date']).day})"
                                         for e in covered) + f" until {nice(refill)}." +
                   (f" Move it from your {label(source)} account." if source
                    else " None of your other bank accounts can spare that much, so it has to come from somewhere else." if sources else ""),
            transfer={"from": source, "to": acct, "amount_cents": amount})

    for c in h["cards"]:
        acct = c["account_id"]
        flags = {f["text"] for f in c["flags"]}
        if "Past due" in flags:
            fees = next((t for t in flags if "late fee" in t), "")
            # the due date (or the month) is part of the id, so "Done" this time doesn't hide the next time it's late
            add(f"pastdue:{acct}:{c.get('due_date') or today.isoformat()[:7]}", "now", "critical", to(f"bring your {label(acct)} current"),
                "It's past due" + (f" and has had {fees.replace(' this year', '')} this year" if fees else "") +
                ". Pay the past-due amount, then turn on autopay for at least the minimum.",
                kind="payment", due=today, link=link_for(acct), order=20)
            continue
        auto, minimum = c.get("autopay_cents") or 0, c.get("minimum_cents") or 0
        if c.get("due_date") and minimum and auto < minimum and not c.get("minimum_confirmed"):
            due = _d(c["due_date"])
            if due < today:
                add(f"minimum:{acct}:{due.isoformat()}", "now", "critical",
                    to(f"confirm your {label(acct)} minimum payment from {nice(due)}"),
                    f"The {money(minimum, True)} minimum deadline has passed, and payment is unconfirmed. "
                    "Check the card's payment history. The uncovered amount stays reserved until the funding balance reflects payment; this is not proof that it is unpaid.",
                    kind="payment", due=today, link=link_for(acct), order=25)
            elif due <= today + timedelta(days=14):
                add(f"minimum:{acct}:{due.isoformat()}", "now", "critical",
                    to(f"pay {money(minimum - auto, True)} more on your {label(acct)} by {nice(due)}"),
                    f"Autopay sends {money(auto, True)}, but the minimum due is {money(minimum, True)}. "
                    "An insufficient payment may cause a late fee. Credit reporting generally follows a longer delinquency, often 30 days.",
                    kind="payment", due=due, link=link_for(acct), order=30)
        if "No autopay" in flags:   # nothing pays this card unless you remember to
            fees = next((t for t in flags if "late fee" in t), "")
            add(f"autopay:{acct}", "now", "serious" if fees else "warning", to(f"turn on autopay for your {label(acct)}"),
                "Nothing pays it automatically" + (f", and it has had {fees}" if fees else "") +
                ". With autopay for at least the minimum on the due date, a forgotten payment can't make it late.",
                link=link_for(acct), detail=c.get("autopay_note"), order=35)

    # Everyday spending included: all bank accounts together are on track to go below zero soon.
    view = ((h.get("projection") or {}).get("views") or {}).get("all")
    out_day = view and view["summary"]["below_zero"]
    if out_day and _d(out_day) <= today + timedelta(days=21):
        day = _d(out_day)
        month = [d for d in view["days"] if _d(d["date"]) <= today + timedelta(days=30)]
        worst = min(month, key=lambda d: d["expected_cents"])
        heavy = view["summary"]["low_below_zero"]
        next_pay = view["summary"]["next_payday"]
        payday = next_pay and _d(next_pay) == day + timedelta(days=1)
        # the scheduled item that takes the most on the way there, and the gap on the last day before payday
        coming = [e for e in events if e.get("affects_cash") and not e.get("in_balance") and e["amount_cents"] < 0
                  and e["kind"] != "transfer" and today <= _d(e["date"]) <= day]
        big = min(coming, key=lambda e: e["amount_cents"]) if coming else None
        before_pay = next((lo for lo in view["summary"]["lows"] if next_pay and lo["until"] == next_pay and lo["expected_cents"] < 0), None)
        add(f"forecast:runout:{out_day}", "now", "critical" if day <= today + timedelta(days=7) else "serious",
            to("your bank accounts are on track to run out " + ("today" if day <= today else f"on {nice(day)}")),
            f"With every scheduled bill and card payment, plus your usual everyday spending (about {money(view['per_day_cents'])} a day), "
            f"your bank accounts together drop below zero on {nice(day)}" + (", the day before payday" if payday else "") + "."
            + (f" {short_bill(big['name'])} takes {money(-big['amount_cents'])} on {nice(_d(big['date']))}." if big and -big["amount_cents"] >= 50000 else "")
            + (f" By {nice(_d(before_pay['date']))}, the last day before your paycheck, you'd be about {money(-before_pay['expected_cents'])} short."
               if before_pay and not payday else "")
            + (f" By {nice(_d(worst['date']))} it's about {money(-worst['expected_cents'])}."
               if worst["date"] != out_day and (not before_pay or worst["date"] != before_pay["date"]) else "")
            + (f" In a heavy-spending stretch it happens as early as {nice(_d(heavy))}." if heavy and heavy < out_day else ""),
            kind="habit", due=max(today, day - timedelta(days=1)), link={"label": "Open the calendar", "url": "#calendar"}, order=5,
            detail=(f"In the last 13 weeks you moved in {money(view['topups_cents'])} from outside ({view['topups']} transfers) to cover gaps like this. "
                    if view.get("topups") else "") + "The Calendar shows the balance day by day.")

    # ------------------------------------------------------------------ interest: options to check
    owing = [c for c in h["cards"] if c["balance_cents"] > 0]
    debt = sum(c["balance_cents"] for c in owing)
    rated = [c for c in owing if c["apr"]]
    wapr = sum(c["balance_cents"] * c["apr"] for c in rated) / sum(c["balance_cents"] for c in rated) if rated else 0
    interest_now = h["debt"]["monthly_interest_cents"]
    pricey = [c for c in owing if (c["apr"] or 0) >= 20]
    if pricey:
        add("calls:rates", "interest", "serious", to("ask your card companies for a lower rate or a hardship plan"),
            f"Asking has no effect on your credit. {len(pricey)} cards charge 20% or more, about "
            f"{money(sum(c['monthly_interest_cents'] for c in pricey))} a month in interest.",
            kind="call", link={"label": "Open call scripts", "url": CALL_SCRIPTS}, order=10)
    if debt and plan == "nonprofit_dmp":
        add("plan:dmp:call", "now", "serious", to("call a nonprofit credit counselor to start your debt plan"),
            DMP_WHY.format(debt=money(debt), cards=len(owing), interest=money(interest_now)),
            detail=DMP_DETAIL, links=[{"label": "Open your prep sheet", "url": PREP}, DMP_LINK], order=40)
    if debt and wapr >= 15:
        pay8, int8 = loan(debt, 8.0, 60)
        if plan != "nonprofit_dmp":
            add("refi:nfcc", "interest", "serious", to("book a free call with a nonprofit credit counselor"),
                f"A certified NFCC counselor reviews your whole picture for free and can set up one payment at lower rates, often single digits. "
                f"At 8%, {money(debt)} over 5 years is about {money(pay8)} a month and {money(int8)} in total interest; today interest alone is about {money(interest_now)} a month. "
                "Ask whether any credit check is a soft inquiry. Cards in the plan are usually closed while you pay it off.",
                link={"label": "Open NFCC", "url": "https://www.nfcc.org/"}, order=20)
        pay_lo, int_lo = loan(debt, 10.0, 36)
        pay_hi, int_hi = loan(debt, 25.0, 36)
        add("refi:prequal", "interest", "serious", to("check your real consolidation-loan rate with a soft pull"),
            f"Confirm the lender uses a soft inquiry before prequalifying. An estimate is not a final offer; compare the final rate and fees with your {wapr:.0f}% average. "
            f"Illustrations, not market quotes: {money(debt)} over 3 years costs about {money(pay_lo)} a month and {money(int_lo)} interest at 10%, "
            f"or {money(pay_hi)} a month and {money(int_hi)} interest at 25%, before fees. Applying for a loan can cause a hard inquiry before you accept an offer.",
            detail="CFPB: https://www.consumerfinance.gov/ask-cfpb/when-will-a-lender-run-a-credit-check-or-obtain-a-copy-of-my-credit-report-en-322/",
            link={"label": "Open the comparison", "url": RESEARCH}, order=30)
        top = sorted((c for c in owing if (c["apr"] or 0) >= 28), key=lambda c: -c["apr"])[:2]
        if top:
            total = sum(c["balance_cents"] for c in top)
            add("refi:transfer:" + ",".join(sorted(c["account_id"] for c in top)), "interest", "warning",
                to(f"price a 0% balance transfer for your {'two ' if len(top) == 2 else ''}highest-rate card{'s' if len(top) > 1 else ''}"),
                f"Your {' and '.join(label(c['account_id']) for c in top)} owe {money(total)} at {min(c['apr'] for c in top):.2f}% to {max(c['apr'] for c in top):.2f}% "
                f"and cost about {money(sum(c['monthly_interest_cents'] for c in top))} a month in interest. Cards with 0% for up to 21 months charge a 3-5% fee "
                f"({money(round(total * 0.03))} to {money(round(total * 0.05))}). Applying is a hard credit check, and with your cards at "
                f"{h['debt']['total_cents'] / max(1, h['debt']['limits_cents']):.0%} of their limits, approval or a big enough limit isn't certain.",
                link={"label": "Open the comparison", "url": RESEARCH}, order=40)
        k401 = (balances.get("retirement") or {}).get("401k")      # optional, typed into config/balances.json by hand
        if isinstance(k401, (int, float)) and not isinstance(k401, bool) and k401 > 0:
            cap = min(round(k401 * 100) // 2, 5_000_000)
            add("refi:401k", "interest", "warning", to("look up your 401(k) loan terms"),
                f"A 401(k) loan has no credit check and isn't reported to the credit bureaus. Your plan holds about {money(round(k401 * 100))}, "
                f"and the usual cap is half the vested balance (at most $50,000), so up to about {money(cap)}. If you leave your employer, the balance "
                "comes due quickly or it's taxed as income. Your plan's website shows whether it allows loans, the rate and your limit.",
                order=50)

    # ------------------------------------------------------------------ spending and subscriptions
    legacy_counts = defaultdict(int)
    for stream in streams:
        for key in set(stream.get("legacy_keys", [])):
            legacy_counts[key] += 1
    live = [s for s in streams if not s["stopped"] and not s["possible"] and s.get("status") not in ("canceled", "ignore")]
    for s in live:
        if s.get("status") != "cancel":
            continue
        nd = _d(s["next_date"]) if s.get("next_date") else None
        while nd and nd < today:
            nd += timedelta(days=30)
        guide = s.get("cancel") or {}
        add(f"cancel:{s['key']}", "spending", "serious" if nd and nd <= today + timedelta(days=7) else "warning",
            to(f"cancel {short_bill(s['name'])}" + (f" before {nice(nd)}" if nd else "")),
            f"You marked it to cancel. It charges {money(s['typical_cents'], True)} {s['cadence'].lower()}. {guide.get('how', '')}",
            kind="cancel", due=(nd - timedelta(days=1)) if nd else None,
            legacy_ids=[f"cancel:{key}" for key in s.get("legacy_keys", []) if legacy_counts[key] == 1],
            link={"label": "Open the cancel page", "url": guide["url"]} if guide.get("url") else link_for(s["accounts"][0]), order=10)

    undecided = [s for s in live if s.get("status") == "review" and s.get("group") != "Bills"
                 and (s.get("cancel") or {}).get("type") != "bill"]
    if undecided:
        big = sorted(undecided, key=lambda s: -s["per_month_cents"])[:4]
        add("review:subscriptions", "spending", "serious",
            to(f"decide on {len(undecided)} subscriptions ({money(sum(s['per_month_cents'] for s in undecided))} a month)"),
            "The biggest: " + ", ".join(f"{short_bill(s['name'])} {money(s['per_month_cents'], True)}" for s in big) +
            ". Mark each one Keep or Cancel. Every one lists how to cancel it.",
            kind="review", link={"label": "Review subscriptions", "url": "#subs"}, order=20)

    by_merchant: dict[str, list[dict]] = defaultdict(list)
    for s in live:
        if (s.get("cancel") or {}).get("type") == "sub" and not s["variable"]:
            by_merchant[s["merchant_key"]].append(s)
    for key, group in by_merchant.items():
        if len(group) > 1:
            group.sort(key=lambda s: -s["typical_cents"])
            add(f"double:{key}", "spending", "warning", to(f"you're paying for {short_bill(group[0]['name'])} {len(group)} times"),
                " and ".join(f"{money(s['typical_cents'], True)} {s['cadence'].lower()} on your {label(s['accounts'][0])}" for s in group) +
                ". Check whether you need both.",
                kind="decide", link={"label": "Open the cancel page", "url": group[0]["cancel"]["url"]} if group[0]["cancel"].get("url") else None, order=30)

    for sub in (subs_seen or {}).get("amazon", []):
        rd = _d(sub["renews"])
        if today < rd <= today + timedelta(days=21):
            add(f"renew:{re.sub(r'[^a-z0-9]+', '-', sub['name'].lower())}:{rd.isoformat()}", "spending", "warning",
                to(f"{sub['name']} renews {nice(rd)} for ${sub['price']:,.2f}. Keep it?", keep_case=True),
                f"It's {sub['cadence']}. If you don't use it, cancel before it renews: Amazon → Memberships & Subscriptions → Manage → Cancel.",
                kind="decide", due=rd - timedelta(days=1),
                link={"label": "Open Amazon subscriptions", "url": "https://www.amazon.com/yourmembershipsandsubscriptions"}, order=40)

    over = [c for c in h["cards"] if any(f["text"] == "Over the limit" for f in c["flags"])]
    if over:
        names = [label(c["account_id"]) for c in over]
        add("overlimit:" + ",".join(sorted(c["account_id"] for c in over)), "spending", "serious",
            to(f"stop using the {' and '.join(names)} for now"),
            f"{'Both are' if len(over) == 2 else 'They are' if len(over) > 2 else 'It is'} over the limit. "
            "New charges can mean fees, declined payments and higher interest.", kind="habit", order=50)

    cashapp = next((w for w in h.get("waste", []) if w["key"] == "cashapp"), None)
    if cashapp:
        gone = sorted((s for s in streams if s["stopped"] and (s.get("cancel") or {}).get("known")
                       and (s.get("cancel") or {}).get("type") == "sub" and _d(s["last_date"]) > today - timedelta(days=200)),
                      key=lambda s: -s["per_year_cents"])
        examples = list(dict.fromkeys(short_bill(s["name"]) for s in gone))[:3]
        add("data:cashapp", "spending", "warning", to("export your Cash App activity"),
            f"You moved {money(cashapp['total_cents'])} to Cash App in 12 months, and this dashboard can't see what it paid for."
            + (f" Subscriptions that stopped on your cards, like {', '.join(examples)}, may be billed there now." if examples else "")
            + " On cash.app: Activity → Statements → Export CSV. Put the file in a folder of its own inside inbox/ and run python3 fin.py import.",
            link={"label": "Open Cash App", "url": "https://cash.app/account/activity"}, order=60)

    return _sort(acts)


def _sort(acts: list[dict]) -> list[dict]:
    """Urgent things first, soonest due first; then the interest steps, then spending."""
    acts.sort(key=lambda a: (GROUP_RANK[a["group"]], (a["due"] or "9999") if a["group"] == "now" else "", a["order"], a["id"]))
    return acts


# ---------------------------------------------------------------------- your own wording (config/today.json)
EDITABLE = ("title", "why", "detail", "due", "group", "level", "link", "done_label")
SAFE_URL = re.compile(r"^(https://|tel:\+?[0-9-]+$|#|/reports/)")


def _valid(key: str, value) -> bool:
    if key == "group":
        return value in GROUP_RANK
    if key == "level":
        return value in LEVEL_RANK and value != "ok"
    if key == "due":
        try:
            _d(value)
            return True
        except (TypeError, ValueError):
            return False
    if key == "link":
        return (isinstance(value, dict) and isinstance(value.get("label"), str)
                and isinstance(value.get("url"), str) and bool(SAFE_URL.match(value["url"])))
    return isinstance(value, str)


def fill_name(text: str, name: str = "") -> str:
    """'{name}, call the bank' -> 'Alex, call the bank' with a first name, 'Call the bank' without one."""
    if name or "{name}" not in text:
        return text.replace("{name}", name)
    led = re.match(r"\s*\{name\}[,:]?\s*", text)
    if led:
        text = text[led.end():]
        text = text[:1].upper() + text[1:]
    return re.sub(r",?\s*\{name\}", "", text)


def saved_value(action: dict, values: dict):
    """Read a saved choice by current ID, then by an unambiguous legacy ID.

    Keep the original record ID so Undo can remove the record the user saved.
    An explicit current-ID entry always wins, including an expired snooze.
    """
    for key in [action["id"], *action.get("legacy_ids", [])]:
        if key in values:
            return values[key]
    return None


def apply_changes(acts: list[dict], changes: dict | None, name: str = "") -> list[dict]:
    """Your own wording, dates and buttons for Today items, from config/today.json ({"items": {id: {...}}}),
    for example a phone call in place of a cancel page. A change applies only while the dashboard itself
    has that item, so the item still goes away once it's done. "{name}" becomes the first name (and is
    left out cleanly when there is none); a value that doesn't fit (an unknown group, a date that isn't
    one, a link that isn't https, tel or local) is ignored."""
    name = (name or "").strip()
    items = (changes or {}).get("items") or {}
    for a in acts:
        change = saved_value(a, items)
        if not isinstance(change, dict):
            continue
        for key, value in change.items():
            if key not in EDITABLE or not _valid(key, value):
                continue
            if key == "link":
                a.pop("links", None)
                a["link"] = {"label": value["label"], "url": value["url"]}
            else:
                a[key] = fill_name(value, name) if isinstance(value, str) else value
    return _sort(acts)


def drop_missing_links(acts: list[dict], reports_dir) -> list[dict]:
    """Take away buttons that open a file under /reports/ that isn't there, so nothing leads to a "Not found" page.
    reports_dir is the reports/ folder (a Path), or None when there isn't one. Other links are left alone."""
    def there(link: dict | None) -> bool:
        url = (link or {}).get("url") or ""
        if not url.startswith("/reports/"):
            return True
        if reports_dir is None:
            return False
        root = Path(reports_dir).resolve()
        doc = (root / url[len("/reports/"):]).resolve()
        return doc.is_relative_to(root) and doc.is_file()

    for a in acts:
        if a.get("link") and not there(a["link"]):
            a["link"] = None
        if a.get("links"):
            a["links"] = [link for link in a["links"] if there(link)]
            if not a["links"]:
                a.pop("links")
    return acts
