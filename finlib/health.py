"""Money health: paydays, debt pressure ("drowning" signals) and wasteful-spending signals.

Every number here comes from your own transactions or from the card terms and balances you
copied into config/. The thresholds are common rules of thumb, shown so you can see why a
signal is flagged; they are not advice.
"""
from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

from . import config, recurring

LEVELS = ("ok", "warning", "serious", "critical")


def load_json(path: Path, default):
    return config.load_json(path, default)


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _grade(value: float, warn: float, serious: float, critical: float, higher_is_worse: bool = True) -> str:
    if not higher_is_worse:
        value, warn, serious, critical = -value, -warn, -serious, -critical
    if value >= critical:
        return "critical"
    if value >= serious:
        return "serious"
    if value >= warn:
        return "warning"
    return "ok"


def _add_months(d: date, n: int) -> date:
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    return date(y, m, 28)


# ---------------------------------------------------------------- income

def paychecks(txns: list[dict], today: date) -> dict | None:
    """Find a recent, repeating salary stream; never extrapolate a stopped or single deposit."""
    pay = [t for t in txns if t["kind"] == "income" and t["amount_cents"] > 0
           and "PAYROLL" in t["description"].upper() and t["date"] <= today.isoformat()]
    if not pay:
        return None
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in pay:
        groups[t["merchant_key"]].append(t)
    candidates = []
    for group in groups.values():
        items = sorted(group, key=lambda t: t["date"])
        dates = [_d(t["date"]) for t in items[-8:]]
        semi = _semimonthly_days(dates, today)
        cad = ("Twice a month", 16, 2) if semi else recurring.cadence_of(dates)
        if not cad or cad[0] not in ("Weekly", "Every 2 weeks", "Monthly", "Twice a month"):
            continue
        if (today - dates[-1]).days > cad[1] * 1.5 + 3:
            continue
        candidates.append((items, cad, semi))
    if not candidates:
        return None
    items, (label, gap, per_month), semi = max(candidates, key=lambda g: (
        g[0][-1]["date"], sum(t["amount_cents"] for t in g[0][-3:])))
    dates = [_d(t["date"]) for t in items]
    typical = int(median([t["amount_cents"] for t in items[-3:]]))
    last = dates[-1]
    upcoming = [d.isoformat() for d in _pay_dates(last, label, semi, today, today + timedelta(days=130))][:4]
    year_ago = today - timedelta(days=365)
    return {
        "source": items[-1]["merchant"],
        "account_id": items[-1]["account_id"],
        "cadence": label,
        "schedule_days": semi,
        "typical_cents": typical,
        "last_date": last.isoformat(),
        "next_dates": upcoming,
        "per_month_cents": round(typical * per_month),
        "per_year_cents": round(typical * per_month * 12),
        "received_12m_cents": sum(t["amount_cents"] for t in items if _d(t["date"]) > year_ago),
        "count_12m": sum(1 for t in items if _d(t["date"]) > year_ago),
    }


def _semimonthly_days(dates: list[date], today: date) -> list[int]:
    """Recognize two calendar dates a month; 31 represents the last day of short months."""
    if not dates:
        return []
    # The rolling sample can start halfway through a month, and the current month
    # has not finished yet. Neither boundary can tell us how many paydays a full
    # month contains. Keep incomplete *interior* months in the denominator.
    first_month = min(dates).replace(day=1)
    current_month = today.replace(day=1)
    by_month: dict[tuple[int, int], list[int]] = defaultdict(list)
    month = _add_months(first_month, 1)
    while month < current_month:
        by_month[month.year, month.month] = []
        month = _add_months(month, 1)
    for d in sorted(set(dates)):
        if not first_month < d.replace(day=1) < current_month:
            continue
        by_month[d.year, d.month].append(31 if d.day == calendar.monthrange(d.year, d.month)[1] else d.day)
    pairs = [tuple(days) for days in by_month.values() if len(days) == 2]
    if len(pairs) < 2:
        return []
    pair = max(set(pairs), key=pairs.count)
    return list(pair) if pairs.count(pair) / len(by_month) >= 0.75 else []


def _pay_dates(last: date, cadence: str, schedule_days: list[int], today: date, horizon: date):
    if cadence != "Twice a month":
        if cadence not in ("Weekly", "Every 2 weeks", "Monthly"):
            return
        yield from _occurrences(last, cadence, today, horizon)
        return
    month = last.replace(day=1)
    while month <= horizon:
        for day in schedule_days:
            d = month.replace(day=min(day, calendar.monthrange(month.year, month.month)[1]))
            if d > last and today <= d <= horizon:
                yield d
        month = _add_months(month, 1)


def other_income(txns: list[dict], today: date, payroll_key: str | None) -> dict:
    year_ago = today - timedelta(days=365)
    by: dict[str, int] = defaultdict(int)
    for t in txns:
        if t["kind"] == "income" and t["merchant_key"] != payroll_key and _d(t["date"]) > year_ago:
            by[t["merchant"]] += t["amount_cents"]
    top = sorted(by.items(), key=lambda kv: -kv[1])
    total = sum(v for _, v in top)
    return {"total_12m_cents": total, "per_month_cents": round(total / 12),
            "top": [{"name": k, "total_cents": v} for k, v in top[:6]]}


# ---------------------------------------------------------------- cards

def card_table(cards: list[dict], txns: list[dict], today: date) -> list[dict]:
    """Card terms from config plus what the transactions say about interest."""
    out = []
    since = today - timedelta(days=95)
    for c in cards:
        acct = c["account_id"]
        interest = [t for t in txns if t["account_id"] == acct and t["category"] == "Fees & Interest"
                    and t["amount_cents"] < 0 and "interest" in t["merchant"].lower()]
        # the last three statements' interest; a fourth statement can fall inside the same 95 days
        by_day: dict[str, int] = defaultdict(int)
        for t in interest:
            if _d(t["date"]) >= since:
                by_day[t["date"]] -= t["amount_cents"]
        recent = [by_day[d] for d in sorted(by_day, reverse=True)[:3]]
        monthly_interest = round(sum(recent) / len(recent)) if recent else 0
        balance = round((c.get("balance") or 0) * 100)
        limit = round((c.get("credit_line") or 0) * 100)
        apr = c.get("purchase_apr")
        apr_estimated = False
        if apr is None and balance > 0 and monthly_interest and len(recent) >= 3:
            apr = round(monthly_interest * 12 / balance * 100, 1)
            apr_estimated = True
        flags = []
        if limit and balance > limit:
            flags.append(("critical", "Over the limit"))
        if c.get("past_due"):
            flags.append(("critical", "Past due"))
        minimum = round((c.get("minimum_due") or 0) * 100)
        minimum_confirmed = bool(c.get("due_date") and c.get("minimum_paid_for") == c["due_date"])
        auto = c.get("autopay_amount")
        if auto is not None and minimum and round(auto * 100) < minimum:
            flags.append(("critical", "Autopay is less than the minimum"))
        if auto is None and balance > 0 and not c.get("past_due"):
            flags.append(("warning", "No autopay"))
        if limit and balance / limit >= 0.9 and not (limit and balance > limit):
            flags.append(("serious", "Nearly maxed out"))
        late = sum(1 for t in txns if t["account_id"] == acct and t["merchant"] == "Late fee"
                   and _d(t["date"]) > today - timedelta(days=365))
        if late:
            flags.append(("serious" if late < 3 else "critical", f"{late} late fee{'s' if late > 1 else ''} this year"))
        out.append({
            "account_id": acct, "name": c.get("name", acct), "business": bool(c.get("business")),
            "balance_cents": balance, "limit_cents": limit,
            "utilization": round(balance / limit, 3) if limit else None,
            "apr": apr, "apr_estimated": apr_estimated, "monthly_interest_cents": monthly_interest,
            "interest_observations": len(recent), "interest_history_limited": len(recent) < 3,
            "interest_12m_cents": sum(-t["amount_cents"] for t in interest if _d(t["date"]) > today - timedelta(days=365)),
            "due_date": c.get("due_date"), "minimum_cents": minimum,
            "minimum_paid": False, "minimum_confirmed": minimum_confirmed,
            "minimum_payment_cleared_at": c.get("minimum_payment_cleared_at"),
            "minimum_payment_cleared_for": c.get("minimum_payment_cleared_for"),
            "autopay_cents": None if auto is None else round(auto * 100), "autopay_date": c.get("autopay_date"),
            "pay_from": c.get("pay_from"), "autopay_note": c.get("autopay_note"), "as_of": c.get("as_of"),
            "flags": [{"level": l, "text": t} for l, t in flags],
        })
        pay_cents = (round(auto * 100) if auto else 0) or minimum
        out[-1]["payment_used_cents"] = pay_cents
        out[-1]["payoff"] = payoff(balance, apr, pay_cents)
    out.sort(key=lambda r: -(r["apr"] or 0) * (r["balance_cents"] or 0))
    return out


# ---------------------------------------------------------------- calendar of what's coming

STEP_DAYS = {"Weekly": 7, "Every 2 weeks": 14}
STEP_MONTHS = {"Monthly": 1, "Every 2 months": 2, "Quarterly": 3, "Twice a year": 6, "Yearly": 12}


def _step(d: date, cadence: str) -> date:
    if cadence in STEP_DAYS:
        return d + timedelta(days=STEP_DAYS[cadence])
    return _add_months(d, STEP_MONTHS.get(cadence, 1))


def _occurrences(last: date, cadence: str, today: date, horizon: date):
    """Dates after `last` that fall between today and the horizon."""
    for n in range(1, 241):
        d = last + timedelta(days=STEP_DAYS[cadence] * n) if cadence in STEP_DAYS else \
            _add_months(last, STEP_MONTHS.get(cadence, 1) * n)
        if d > horizon:
            break
        if d >= today:
            yield d


PAY_SHARE = 0.6   # available minus posted has to be this much of a paycheck to say "it's already in there"
PENDING_DAYS = 3  # how far past the bank's own date a scheduled item can be and still be the pending one


def mark_in_balance(events: list[dict], balances: dict) -> None:
    """Flag scheduled items the bank already counts in the available balance, so they aren't counted twice.

    An available balance includes what the bank shows as pending: a paycheck released a day or two early,
    a payment that has been presented but hasn't posted. Two ways to tell, in this order:
      - the bank listed the pending item: same account, same direction, about the same amount;
      - it listed nothing that explains it, but the available balance is above the posted one by most of a
        paycheck that is due within two days.
    Needs balances["posted"] (bank sync writes it); balances typed in by hand say nothing about pending money."""
    posted = balances.get("posted") or {}
    if not posted:
        return
    dates = balances.get("as_of_by_account") or {}
    available = balances.get("accounts") or {}
    rows: dict[str, list[dict]] = defaultdict(list)
    for r in balances.get("pending") or []:
        rows[r["account_id"]].append(dict(r))
    unexplained = {a: round((available.get(a, v) - v) * 100) - sum(r["amount_cents"] for r in rows[a]) for a, v in posted.items()}
    for e in events:
        acct, amount = e["account_id"], e["amount_cents"]
        stamp = dates.get(acct, balances.get("as_of_time") or balances.get("as_of"))
        if not stamp:
            continue
        as_of = _d(str(stamp)[:10])
        ahead = (_d(e["date"]) - as_of).days
        if not e.get("affects_cash") or acct not in posted or not amount or not 0 <= ahead <= PENDING_DAYS:
            continue
        slack = max(100, round(abs(amount) * (0.25 if e.get("varies") or e["kind"] == "pay" else 0.02)))
        hit = next((r for r in rows[acct] if not r.get("used") and (r["amount_cents"] > 0) == (amount > 0)
                    and abs(r["amount_cents"] - amount) <= slack), None)
        if hit:
            hit["used"] = True
            e["in_balance"], e["note"] = True, "Pending at your bank, so it's already in your available balance"
        elif e["kind"] == "pay" and ahead <= 2 and unexplained[acct] >= PAY_SHARE * amount:
            unexplained[acct] -= amount
            e["in_balance"], e["note"] = True, "Your bank already counts this deposit in your available balance"


def _minimum_reflected_in_balance(card: dict, balances: dict) -> bool:
    """A recorded payment does not free cash until its funding balance includes the clearing."""
    if (not card.get("minimum_confirmed") or not card.get("pay_from") or not card.get("minimum_payment_cleared_at")
            or card.get("minimum_payment_cleared_for") != card.get("due_date")):
        return False
    account = card["pay_from"]
    if account not in (balances.get("accounts") or {}):
        return False
    stamp = (balances.get("as_of_by_account") or {}).get(account, balances.get("as_of_time") or balances.get("as_of"))
    if not stamp:
        return False
    cleared = str(card["minimum_payment_cleared_at"])
    stamp = str(stamp)
    # A date-only snapshot could precede a payment later that day. Wait for the next
    # day's balance unless both timestamps give an unambiguous ordering.
    if len(stamp) <= 10 or len(cleared) <= 10:
        return _d(stamp[:10]) > _d(cleared[:10])
    observed, paid = datetime.fromisoformat(stamp), datetime.fromisoformat(cleared)
    if (observed.tzinfo is None) != (paid.tzinfo is None):
        return observed.date() > paid.date()
    return observed >= paid


def upcoming_bills(cards: list[dict], streams: list[dict], accounts: dict[str, dict], balances: dict,
                   pay: dict | None, today: date, days: int = 92, transfers=()) -> dict:
    """Everything expected in the next weeks: paydays, card payments, bills from bank accounts and
    subscriptions charged to cards. Bank-account events carry a running balance."""
    horizon = today + timedelta(days=days)
    events = []

    def add(d, name, cents, acct, kind, note="", **extra):
        events.append({"date": d.isoformat(), "name": name, "amount_cents": cents, "account_id": acct,
                       "kind": kind, "note": note,
                       "affects_cash": accounts.get(acct, {}).get("type") == "bank" and kind != "due", **extra})

    for c in cards:
        c["minimum_paid"] = _minimum_reflected_in_balance(c, balances)
        auto = c.get("autopay_cents")
        if auto and c.get("autopay_date") and c.get("pay_from"):
            first = _d(c["autopay_date"])
            for d in [first] + list(_occurrences(first, "Monthly", today, horizon)):
                if today <= d <= horizon:
                    add(d, f"{c['name']} payment", -auto, c["pay_from"], "card_payment")
        minimum = c.get("minimum_cents") or 0
        if c.get("due_date") and minimum and not c.get("minimum_paid") and (not auto or auto < minimum):
            d = _d(c["due_date"])
            if d <= horizon:
                short = minimum - (auto or 0)
                confirmed = c.get("minimum_confirmed")
                state = "waiting for bank balance" if confirmed else "unconfirmed" if d < today else "due"
                add(max(d, today), f"{c['name']} minimum payment {state}", 0,
                    c["account_id"], "due",
                    f"Minimum ${minimum / 100:,.2f}, autopay sends ${(auto or 0) / 100:,.2f}; reserve ${short / 100:,.2f} until the funding balance reflects the payment",
                    reserve_cents=short, pay_from=c.get("pay_from"), due_date=d.isoformat(),
                    payment_status="confirmed_pending_clear" if confirmed else "unconfirmed", overdue=d < today and not confirmed)
        if any(f["text"] == "Past due" for f in c["flags"]):
            add(today, f"{c['name']} is past due", 0, c["account_id"], "due", "No payment scheduled")

    for s in streams:
        if s["stopped"] or s["possible"] or s.get("status") in ("canceled", "ignore"):
            continue
        acct = s["accounts"][0]
        kind = "bill" if accounts.get(acct, {}).get("type") == "bank" else "charge"
        for d in _occurrences(_d(s["last_date"]), s["cadence"], today, horizon):
            add(d, s["name"], -s["typical_cents"], acct, kind, s["category"],
                stream_key=s["key"], status=s.get("status", "review"), varies=s["variable"],
                is_bill=s.get("group") == "Bills" or (s.get("cancel") or {}).get("type") == "bill")

    if pay:
        d = _d(pay["last_date"])
        for d in _pay_dates(d, pay["cadence"], pay.get("schedule_days") or [], today, horizon):
            add(d, "Paycheck (estimated)", pay["typical_cents"], pay["account_id"], "pay")

    for index, t in enumerate(transfers):  # report.py reconciles each side against that account's snapshot
        d = max(_d(t["date"]), today)
        note = f"You recorded this on {_d(t['date']):%b} {_d(t['date']).day}"
        if accounts.get(t["to"], {}).get("type") == "credit":   # a card payment you made: only the cash side counts
            add(d, f"Your payment to {t['to_name']}", -t["amount_cents"], t["from"], "transfer", note)
            continue
        transfer_id = t.get("id", f"recorded:{index}")
        if t.get("pending_to", True):
            add(d, f"Your transfer from {t['from_name']}", t["amount_cents"], t["to"], "transfer", note,
                internal_transfer_id=transfer_id)
        if t.get("pending_from", True):
            add(d, f"Your transfer to {t['to_name']}", -t["amount_cents"], t["from"], "transfer", note,
                internal_transfer_id=transfer_id)

    order = {"transfer": -1, "pay": 0, "card_payment": 1, "bill": 2, "charge": 3, "due": 4}
    events.sort(key=lambda e: (e["date"], order[e["kind"]]))
    mark_in_balance(events, balances)
    running = {k: round(v * 100) for k, v in (balances.get("accounts") or {}).items()}
    shortfalls: dict[str, dict] = {}
    for e in events:
        acct = e["account_id"]
        if not e["affects_cash"] or acct not in running:
            e["balance_after_cents"] = None
            continue
        if not e.get("in_balance"):       # already part of the balance this starts from
            running[acct] += e["amount_cents"]
        e["balance_after_cents"] = running[acct]
        if running[acct] < 0:
            sf = shortfalls.setdefault(acct, {"account_id": acct, "date": e["date"], "short_cents": 0, "bill": e["name"]})
            sf["short_cents"] = max(sf["short_cents"], -running[acct])
    return {"events": events, "shortfalls": list(shortfalls.values()), "balances_as_of": balances.get("as_of"),
            "from": today.isoformat(), "to": horizon.isoformat()}


OUTLOOK_DAYS = 30


def net_cash_events(events: list[dict]) -> list[dict]:
    """Cancel both outstanding legs of the same move in household totals, never a lone leg."""
    cash = [e for e in events if e.get("affects_cash") and not e.get("in_balance")]
    moved = defaultdict(int)
    for e in cash:
        if e.get("internal_transfer_id") is not None:
            moved[(e["internal_transfer_id"], e["date"])] += e["amount_cents"]
    return [e for e in cash if e.get("internal_transfer_id") is None
            or moved[(e["internal_transfer_id"], e["date"])]]


def account_outlook(bills: dict, balances: dict, accounts: dict[str, dict], projection: dict | None, pay: dict | None,
                    today: date, days: int = OUTLOOK_DAYS) -> dict:
    """Each bank account as a statement of what's ahead: its balance, then every scheduled item that moves it
    in the next `days` days, in date order, with what each one leaves in the account.

    "Before payday" means before the next paycheck that isn't already in the balance: those items have to be
    covered by the money that is there now. Everyday spending has no schedule, so it isn't an item; each account
    carries its usual daily amount and where the projection puts the balance the day before payday."""
    held = {k: round(v * 100) for k, v in (balances.get("accounts") or {}).items() if accounts.get(k, {}).get("type") == "bank"}
    posted = balances.get("posted") or {}
    until = (today + timedelta(days=days)).isoformat()
    cash = [e for e in bills["events"] if e.get("affects_cash")]
    payday = next((e["date"] for e in cash if e["kind"] == "pay" and not e.get("in_balance") and e["date"] > today.isoformat()), None)
    eve = (_d(payday) - timedelta(days=1)).isoformat() if payday else None
    views = (projection or {}).get("views") or {}

    def expected(view_id: str) -> int | None:
        """Where the projection (everyday spending included) puts this view the day before payday."""
        return next((d["expected_cents"] for d in (views.get(view_id) or {}).get("days", []) if d["date"] == eve), None)

    rows = []
    for acct, balance in held.items():
        items = [{"date": e["date"], "name": e["name"], "kind": e["kind"], "amount_cents": e["amount_cents"],
                  "balance_after_cents": e["balance_after_cents"], "in_balance": bool(e.get("in_balance")), "note": e.get("note") or "",
                  "before_payday": bool(payday and e["date"] < payday)}
                 for e in cash if e["account_id"] == acct and e["date"] <= until]
        going = [i for i in items if i["amount_cents"] < 0 and not i["in_balance"]]
        first = [i for i in items if i["before_payday"]] if payday else items
        low = next((i for i in items if i["balance_after_cents"] < 0), None)
        rows.append({
            "id": acct, "balance_cents": balance,
            "pending_cents": round(balance - posted[acct] * 100) if acct in posted else None,
            "items": items,
            "out_cents": -sum(i["amount_cents"] for i in going),
            "out_before_payday_cents": -sum(i["amount_cents"] for i in going if i["before_payday"]) if payday else None,
            "in_cents": sum(i["amount_cents"] for i in items if i["amount_cents"] > 0 and not i["in_balance"]),
            "left_before_payday_cents": first[-1]["balance_after_cents"] if first else balance,
            "low": {"date": low["date"], "name": low["name"], "kind": low["kind"], "balance_after_cents": low["balance_after_cents"]} if low else None,
            "everyday_per_day_cents": (views.get(acct) or {}).get("per_day_cents", 0),
            "expected_before_payday_cents": expected(acct),
        })
    pay_acct = (pay or {}).get("account_id")
    rows.sort(key=lambda r: (r["id"] != pay_acct, -len(r["items"]), -r["balance_cents"]))
    # investment accounts are shown beside the bank accounts but are not money to spend: no totals include them
    extra = balances.get("invested") or {}
    invested = [{"id": k, "balance_cents": round(v * 100), "name": (extra.get(k) or {}).get("name"),
                 "cash_cents": round(extra[k]["cash"] * 100) if (extra.get(k) or {}).get("cash") is not None else None,
                 "as_of_time": (extra.get(k) or {}).get("as_of_time")}
                for k, v in (balances.get("accounts") or {}).items() if accounts.get(k, {}).get("type") == "brokerage"]
    # A pair cancels; when one snapshot already includes the move, the remaining leg still changes the total.
    before = [e for e in net_cash_events(cash) if payday and e["date"] < payday]
    out_before = -sum(e["amount_cents"] for e in before if e["amount_cents"] < 0) if payday else None
    transfer_in = sum(e["amount_cents"] for e in before if e.get("internal_transfer_id") is not None and e["amount_cents"] > 0)
    return {"accounts": rows, "invested": invested, "next_payday": payday, "payday_cents": (pay or {}).get("typical_cents"),
            "from": today.isoformat(), "until": until, "days": days,
            "total_cents": sum(held.values()),
            "out_before_payday_cents": out_before,
            "left_before_payday_cents": sum(held.values()) + transfer_in - out_before if payday else None,
            "everyday_per_day_cents": (views.get("all") or {}).get("per_day_cents", 0),
            "expected_before_payday_cents": expected("all")}


# ---------------------------------------------------------------- trends and payoff

def monthly_series(txns: list[dict], today: date, months: int = 12) -> list[dict]:
    first = today.replace(day=1)
    out = []
    for i in range(months, 0, -1):
        start, end = _add_months(first, -i), _add_months(first, -i + 1)
        rows = [t for t in txns if start <= _d(t["date"]) < end]
        income = sum(t["amount_cents"] for t in rows if t["kind"] == "income")
        spend = -sum(t["amount_cents"] for t in rows if t["kind"] == "spend")
        fees = -sum(t["amount_cents"] for t in rows if t["category"] == "Fees & Interest")
        out.append({"month": start.isoformat()[:7], "income_cents": income, "spend_cents": spend,
                    "net_cents": income - spend, "interest_fees_cents": fees})
    return out


def payoff(balance_cents: int, apr: float | None, payment_cents: int | None) -> dict:
    """Months to pay off at a fixed monthly payment, and the interest paid on the way. None = never."""
    if balance_cents <= 0:
        return {"months": 0, "interest_cents": 0, "status": "paid"}
    if not payment_cents:
        return {"months": None, "interest_cents": None, "status": "no payment"}
    if apr is None:
        return {"months": None, "interest_cents": None, "status": "unknown rate"}
    if apr == 0:
        return {"months": (balance_cents + payment_cents - 1) // payment_cents, "interest_cents": 0, "status": "ok"}
    r = apr / 100 / 12
    bal, months, interest = float(balance_cents), 0, 0.0
    while bal > 0 and months < 600:
        i = bal * r
        if payment_cents <= i:
            return {"months": None, "interest_cents": None, "status": "never"}
        interest += i
        bal = bal + i - payment_cents
        months += 1
    return {"months": months if bal <= 0 else None, "interest_cents": round(interest) if bal <= 0 else None,
            "status": "ok" if bal <= 0 else "never"}


# ---------------------------------------------------------------- the checks

def compute(txns: list[dict], streams: list[dict], accounts_list: list[dict], cards_cfg: list[dict],
            balances: dict, profile: dict, today: date | None = None, transfers=()) -> dict:
    today = today or date.today()
    accounts = {a["id"]: a for a in accounts_list}
    pay = paychecks(txns, today)
    warnings = []
    if pay is None and any(t["kind"] == "income" and "PAYROLL" in t.get("description", "").upper() for t in txns):
        warnings.append("No active repeating payroll schedule could be verified. Past payroll deposits are not projected as future income.")
    other = other_income(txns, today, None if not pay else next(
        (t["merchant_key"] for t in txns if t["kind"] == "income" and t["merchant"] == pay["source"]), None))
    cards = card_table(cards_cfg, txns, today)
    for c in cards:
        if c["balance_cents"] > 0 and c["apr"] is None:
            if c["interest_observations"]:
                warnings.append(f"{c['name']}: only {c['interest_observations']} recent interest statements observed; enter the APR for a payoff estimate.")
            else:
                warnings.append(f"{c['name']}: purchase APR is unknown; enter it for a payoff estimate.")
    bills = upcoming_bills(cards, streams, accounts, balances, pay, today, transfers=transfers)

    gross = round((profile.get("annual_gross_income") or 0) * 100)
    take_home_month = (pay["per_month_cents"] if pay else 0) + other["per_month_cents"]
    debt = sum(c["balance_cents"] for c in cards)
    limits = sum(c["limit_cents"] for c in cards if c["limit_cents"])
    year_ago = today - timedelta(days=365)
    fees = [t for t in txns if t["category"] == "Fees & Interest" and t["amount_cents"] < 0 and _d(t["date"]) > year_ago]
    fees_total = -sum(t["amount_cents"] for t in fees)
    late_count = sum(1 for t in fees if t["merchant"] == "Late fee")
    minimums = sum(c["minimum_cents"] for c in cards)
    past_due = [c["name"] for c in cards if any(f["text"] == "Past due" for f in c["flags"])]
    over_limit = [c["name"] for c in cards if any(f["text"] == "Over the limit" for f in c["flags"])]

    # spending vs income over the last 6 full months
    first_of_month = today.replace(day=1)
    six_ago = _add_months(first_of_month, -6)
    window = [t for t in txns if six_ago <= _d(t["date"]) < first_of_month]
    observed_start = max(six_ago, min((_d(t["date"]) for t in txns), default=first_of_month))
    history_days = max(0, (first_of_month - observed_start).days)
    full_days = (first_of_month - six_ago).days
    divisor = 6 if history_days >= full_days else history_days / (365.25 / 12)
    if history_days < full_days:
        warnings.append(f"Spending history covers only {history_days} observed days before this month; missing months are not counted as zero spending.")
    spend_6 = -sum(t["amount_cents"] for t in window if t["kind"] == "spend")
    income_6 = sum(t["amount_cents"] for t in window if t["kind"] == "income")
    spend_month = round(spend_6 / divisor) if divisor else 0
    income_month = round(income_6 / divisor) if divisor else 0
    cash = sum(round(v * 100) for k, v in (balances.get("accounts") or {}).items()
               if accounts.get(k, {}).get("type") == "bank")

    checks = []

    def check(key, label, value_text, detail, level):
        checks.append({"key": key, "label": label, "value": value_text, "detail": detail, "level": level})

    if limits:
        u = debt / limits
        check("utilization", "Card limits used", f"{u:.0%}",
              f"${debt / 100:,.0f} owed on ${limits / 100:,.0f} of limits. Under 30% is the usual comfort zone.",
              _grade(u, 0.30, 0.50, 0.90))
    check("over_limit", "Cards over the limit", str(len(over_limit)),
          ", ".join(over_limit) if over_limit else "None.", "critical" if over_limit else "ok")
    check("past_due", "Late payments", f"{late_count} late fee{'s' if late_count != 1 else ''}",
          (f"Past due now: {', '.join(past_due)}. " if past_due else "") + "Late fees charged in the last 12 months.",
          "critical" if past_due or late_count >= 3 else "serious" if late_count else "ok")
    if gross:
        dti = debt / gross
        check("debt_income", "Card debt vs yearly pay", f"{dti:.0%}",
              f"${debt / 100:,.0f} of card debt against ${gross / 100:,.0f} gross pay.",
              _grade(dti, 0.15, 0.30, 0.45))
    if take_home_month:
        share = fees_total / (take_home_month * 12)
        check("interest", "Interest and fees", f"${fees_total / 100:,.0f} a year",
              f"About {share:.0%} of your take-home pay went to interest and fees in the last 12 months.",
              _grade(share, 0.02, 0.05, 0.10))
        if minimums:
            m = minimums / take_home_month
            check("minimums", "Minimum payments", f"${minimums / 100:,.0f} a month",
                  f"{m:.0%} of monthly take-home (about ${take_home_month / 100:,.0f}).", _grade(m, 0.10, 0.20, 0.35))
    if income_month:
        ratio = spend_month / income_month
        check("cashflow", "Spending vs income", f"{ratio:.0%}",
              f"Observed history ({history_days} days): spent about ${spend_month / 100:,.0f} a month against ${income_month / 100:,.0f} coming in.",
              _grade(ratio, 0.85, 0.95, 1.05))
    if spend_month:
        months = cash / spend_month
        check("cushion", "Cash cushion", f"{months:.1f} months",
              f"${cash / 100:,.0f} in bank accounts against about ${spend_month / 100:,.0f} of monthly spending. 3+ months is the usual target.",
              _grade(months, 3, 1, 0.5, higher_is_worse=False))
    if bills["shortfalls"]:
        names = {a["id"]: a["name"] for a in accounts_list}
        worst = max(bills["shortfalls"], key=lambda s: s["short_cents"])
        check("shortfall", "Bills before payday", f"${sum(s['short_cents'] for s in bills['shortfalls']) / 100:,.0f} short",
              f"{names.get(worst['account_id'], worst['account_id'])} goes below zero around {_d(worst['date']):%b} {_d(worst['date']).day} ({worst['bill']}).",
              "critical")
    else:
        check("shortfall", "Bills before payday", "Covered", "Known bills in the next 3 months fit the balances you entered.", "ok")

    counts = {lvl: sum(1 for c in checks if c["level"] == lvl) for lvl in LEVELS}
    if counts["critical"] >= 3:
        level, headline = "critical", "Drowning"
    elif counts["critical"]:
        level, headline = "serious", "Struggling"
    elif counts["serious"]:
        level, headline = "warning", "Treading water"
    else:
        level, headline = "ok", "Afloat"

    never = [c["name"] for c in cards if c["payoff"]["status"] in ("never", "no payment")]
    finite = [c["payoff"]["months"] for c in cards if c["balance_cents"] > 0 and c["payoff"]["months"]]
    drowning = {
        "gap_month_cents": spend_month - income_month,
        "spend_month_cents": spend_month, "income_month_cents": income_month,
        "debt_cents": debt, "interest_month_cents": sum(c["monthly_interest_cents"] for c in cards),
        "cash_cents": cash, "never_paid_off": never, "longest_payoff_months": max(finite) if finite else None,
        "due_14_days_cents": -sum(e["amount_cents"] for e in bills["events"]
                                  if e["amount_cents"] < 0 and e["kind"] in ("card_payment", "bill")
                                  and _d(e["date"]) <= today + timedelta(days=14)),
    }

    return {
        "level": level, "headline": headline, "checks": checks, "counts": counts, "warnings": warnings,
        "drowning": drowning, "monthly": monthly_series(txns, today),
        "income": {"gross_year_cents": gross, "pay": pay, "other": other, "take_home_month_cents": take_home_month},
        "debt": {"total_cents": debt, "limits_cents": limits, "minimums_cents": minimums,
                 "interest_fees_12m_cents": fees_total, "monthly_interest_cents": sum(c["monthly_interest_cents"] for c in cards)},
        "cards": cards, "bills": bills,
        "spending": {"per_month_cents": spend_month, "income_per_month_cents": income_month,
                     "history_days": history_days, "history_limited": history_days < full_days},
        "waste": waste_signals(txns, streams, today),
    }


# ---------------------------------------------------------------- waste

DELIVERY = ("uber-eats", "doordash", "food-delivery", "grubhub", "postmates", "instacart")


def waste_signals(txns: list[dict], streams: list[dict], today: date) -> list[dict]:
    """Patterns that usually mean money is leaking. Facts, not judgments: you decide what stays."""
    year_ago = today - timedelta(days=365)
    recent = [t for t in txns if _d(t["date"]) > year_ago]
    out = []

    def add(key, level, title, total_cents, detail, items=()):
        out.append({"key": key, "level": level, "title": title, "total_cents": total_cents, "detail": detail,
                    "items": list(items)})

    late = [t for t in recent if t["merchant"] == "Late fee"]
    if late:
        by = defaultdict(int)
        for t in late:
            by[t["account_id"]] += -t["amount_cents"]
        add("late_fees", "critical", "Late fees", sum(by.values()),
            f"{len(late)} late fees in 12 months. Each one can also raise the card's interest rate.",
            [{"account_id": k, "total_cents": v} for k, v in by.items()])

    interest = [t for t in recent if t["category"] == "Fees & Interest" and "interest" in t["merchant"].lower()]
    if interest:
        by = defaultdict(int)
        for t in interest:
            by[t["account_id"]] += -t["amount_cents"]
        add("interest", "critical", "Interest charged", sum(by.values()),
            "What carrying card balances cost over the last 12 months.",
            sorted(({"account_id": k, "total_cents": v} for k, v in by.items()), key=lambda i: -i["total_cents"]))

    bank_fees = [t for t in recent if t["merchant"] in ("Bank account fee", "Monthly Service Fee", "Overdraft fee", "ATM fee")
                 or (t["category"] == "Fees & Interest" and "fee" in t["merchant"].lower() and t["merchant"] != "Late fee")]
    if bank_fees:
        add("bank_fees", "serious", "Bank and card fees", -sum(t["amount_cents"] for t in bank_fees),
            "Monthly service, ATM, overdraft and similar fees.",
            [{"name": n, "total_cents": v} for n, v in _sum_by(bank_fees, "merchant")])

    delivery = [t for t in recent if t["kind"] == "spend" and t["merchant_key"] in DELIVERY]
    if delivery:
        total = -sum(t["amount_cents"] for t in delivery)
        add("delivery", "warning", "Food and grocery delivery", total,
            f"{len(delivery)} orders, about ${total / 1200:,.0f} a month. Delivery usually costs 20-40% more than buying direct.",
            [{"name": n, "total_cents": v} for n, v in _sum_by(delivery, "merchant")])

    dining = [t for t in recent if t["kind"] == "spend" and t["category"] == "Dining"]
    if dining:
        total = -sum(t["amount_cents"] for t in dining)
        add("dining", "warning", "Eating out (including delivery)", total, f"About ${total / 1200:,.0f} a month.",
            [{"name": n, "total_cents": v} for n, v in _sum_by(dining, "merchant")[:6]])

    claude = [t for t in recent if t["kind"] == "spend" and t["category"] == "Claude"]
    if claude:
        accts = sorted({t["account_id"] for t in claude})
        plan = [t for t in claude if "SUB" in t["description"].upper() or -t["amount_cents"] >= 10000]
        extra = [t for t in claude if t not in plan]
        add("claude", "ok", "Claude charges", -sum(t["amount_cents"] for t in claude),
            f"{len(plan)} plan charges (${-sum(t['amount_cents'] for t in plan) / 100:,.0f}) and {len(extra)} smaller Anthropic charges "
            f"(${-sum(t['amount_cents'] for t in extra) / 100:,.0f}) that look like API credits or extra usage. "
            + (f"The plan moved across {len(accts)} cards, so it's one subscription, not several." if len(accts) > 1 else ""),
            [{"account_id": a, "total_cents": -sum(t['amount_cents'] for t in claude if t['account_id'] == a)} for a in accts])

    ai = [s for s in streams if s["category"] in ("AI Tools", "Claude") and not s["stopped"] and not s["possible"]
          and s.get("status") not in ("canceled", "ignore")]
    if len(ai) > 2:
        add("ai_overlap", "warning", "AI tools", sum(s["per_year_cents"] for s in ai),
            f"{len(ai)} recurring AI charges. Check which ones you still use every week.",
            [{"name": s["name"], "total_cents": s["per_year_cents"]} for s in sorted(ai, key=lambda s: -s["per_year_cents"])])

    bnpl = [t for t in recent if t["kind"] == "spend" and t["category"] == "Loans & Buy Now Pay Later"]
    if bnpl:
        add("bnpl", "serious", "Buy now, pay later", -sum(t["amount_cents"] for t in bnpl),
            "Installment plans (Klarna, Affirm...) stack up on top of card payments.",
            [{"name": n, "total_cents": v} for n, v in _sum_by(bnpl, "merchant")])

    cashapp = [t for t in recent if t["merchant"] == "To your Cash App" and t["amount_cents"] < 0]
    if cashapp:
        add("cashapp", "warning", "Money moved to Cash App", -sum(t["amount_cents"] for t in cashapp),
            f"{len(cashapp)} transfers. What you spend from Cash App isn't in this dashboard yet.")

    return out


def _sum_by(items: list[dict], field: str) -> list[tuple[str, int]]:
    by: dict[str, int] = defaultdict(int)
    for t in items:
        by[t[field]] += -t["amount_cents"]
    return sorted(by.items(), key=lambda kv: -kv[1])
