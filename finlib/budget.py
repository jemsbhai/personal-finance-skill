"""Budgeting: what each stretch between paychecks leaves to spend, and this month's spending against limits you set.

Two views of the same question, "how much can I spend?":
  - pay_periods(): from now to the next paycheck, then paycheck to paycheck. The money a stretch starts with,
    minus everything scheduled to come out of the bank accounts in it, is what is available to spend.
  - monthly(): by category for the calendar month, against the limits in config/budget.json.
Nothing here moves money or changes anything at a bank. These are sums, not advice.
"""
from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from .categorize import CATEGORY_GROUPS
from .health import net_cash_events

PERIODS = 3
FILE = "budget.json"
CASH_APP = "Cash App"                      # money sent to Cash App leaves like spending, though the bank calls it a transfer
FLEXIBLE_GROUPS = ("Everyday", "Subscriptions")
MAX_LIMIT = 100_000                        # dollars a month; a typo guard


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + n, 12)
    return date(y, m + 1, 1)


# ---------------------------------------------------------------- available to spend, by pay period

def pay_periods(bills: dict, balances: dict, accounts: dict[str, dict], projection: dict | None, today: date,
                count: int = PERIODS) -> dict:
    """The next `count` stretches between paychecks. The first starts today with the money in the bank accounts;
    each later one starts with its paycheck. 'available' is that money minus everything scheduled to come out of a
    bank account before the next paycheck. Everyday spending has no schedule, so it is what 'available' is for;
    'usual_cents' is what it usually adds up to over the same days.

    A paycheck the bank already counts in the balance is part of the first stretch's starting money, and money
    moved between your own accounts cancels when both legs are still pending. A lone pending leg must
    adjust the combined balance until that account's snapshot also includes the move."""
    held = sum(round(v * 100) for k, v in (balances.get("accounts") or {}).items() if accounts.get(k, {}).get("type") == "bank")
    cash = net_cash_events(bills["events"])
    obligations = [e for e in bills["events"] if e.get("reserve_cents")]
    start = today.isoformat()
    paydays = sorted({e["date"] for e in cash if e["kind"] == "pay" and e["date"] > start})
    edges = [start] + paydays if paydays else [start, (today + timedelta(days=30)).isoformat()]
    view = ((projection or {}).get("views") or {}).get("all") or {}
    usual = {d["date"]: d["everyday_cents"] for d in view.get("days", [])}
    periods = []
    for n, (a, b) in enumerate(list(zip(edges, edges[1:]))[:count]):
        mine = [e for e in cash if a <= e["date"] < b]
        coming = [e for e in mine if e["amount_cents"] > 0]
        going = [e for e in mine if e["amount_cents"] < 0]
        days = (_d(b) - _d(a)).days
        starts_with = held if n == 0 else 0
        money_in = sum(e["amount_cents"] for e in coming)
        money_out = -sum(e["amount_cents"] for e in going)
        reserved = sum(e["reserve_cents"] for e in obligations if a <= e["date"] < b)
        available = starts_with + money_in - money_out - reserved
        span = [(_d(a) + timedelta(days=k)).isoformat() for k in range(days)]
        periods.append({
            "from": a, "until": b, "last_day": (_d(b) - timedelta(days=1)).isoformat(), "days": days, "current": n == 0,
            "starts_with_cents": starts_with, "in_cents": money_in, "out_cents": money_out,
            "reserved_cents": reserved,
            "available_cents": available, "per_day_cents": round(available / days) if days else available,
            "usual_cents": sum(usual.get(d, 0) for d in span) if usual else None,
            "items": [{"date": e["date"], "name": e["name"], "kind": e["kind"], "amount_cents": e["amount_cents"],
                       "account_id": e["account_id"]} for e in mine],
        })
    return {"periods": periods, "held_cents": held, "next_payday": paydays[0] if paydays else None,
            "usual_per_day_cents": view.get("per_day_cents") or 0}


# ---------------------------------------------------------------- this month against your limits

def load_limits(config_dir: Path | None, warnings: list[str] | None = None) -> dict[str, int]:
    """{category: cents a month}; a missing file means no limits, a damaged file is an error."""
    from .config import load_json
    if not config_dir:
        return {}
    raw = load_json(Path(config_dir) / FILE, {}, warnings=warnings).get("limits") or {}
    return {str(k): round(float(v) * 100) for k, v in raw.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= MAX_LIMIT}


def save_limits(config_dir: Path, changes: dict, known: set[str]) -> dict[str, float]:
    """Merge {category: dollars, or None to clear} into config/budget.json. Raises ValueError on anything odd."""
    if not isinstance(changes, dict) or not changes:
        raise ValueError("no limits given")
    path = Path(config_dir) / FILE
    from .config import load_json, with_saved_notes
    current = load_json(path, {})
    limits = {k: v for k, v in (current.get("limits") or {}).items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    for cat, value in changes.items():
        if cat not in known:
            raise ValueError(f"unknown category: {cat}")
        if value is None or value == "":
            limits.pop(cat, None)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_LIMIT:
            raise ValueError(f"bad amount for {cat}")
        limits[cat] = round(float(value), 2)
    out = {"_help": "Monthly spending limits by category, in dollars. The Budget tab edits this file. "
                    "Remove a line to stop tracking that category against a limit.",
           "limits": dict(sorted(limits.items()))}
    tmp = path.with_name(FILE + ".tmp")
    tmp.write_text(json.dumps(with_saved_notes(path, out), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return out["limits"]


def flexible_categories() -> list[str]:
    return [c for c, g in CATEGORY_GROUPS.items() if g in FLEXIBLE_GROUPS] + [CASH_APP]


def _category(t: dict, bank: set[str]) -> str | None:
    """The budget line a transaction belongs to, or None when it isn't flexible spending."""
    if t["kind"] == "spend":
        return t["category"] if CATEGORY_GROUPS.get(t["category"], "Everyday") in FLEXIBLE_GROUPS else None
    if t["kind"] == "transfer" and t["account_id"] in bank and "CASH APP" in (t.get("description") or "").upper():
        return CASH_APP
    return None


def monthly(txns: list[dict], streams: list[dict], cards: list[dict], accounts: dict[str, dict], take_home_cents: int,
            limits: dict[str, int], today: date, months: int = 3) -> dict:
    """This calendar month's flexible spending by category (cards and bank accounts together) against your limits,
    beside what you usually spend (the average of the last `months` full months).

    'room' is what a month's pay leaves for flexible spending after the bills that recur and the card payments
    that are set up. Spending put on a card counts as spending here, so keeping to the room adds no new debt."""
    bank = {a for a, row in accounts.items() if row.get("type") == "bank"}
    first = today.replace(day=1)
    lo = _add_months(first, -months).isoformat()
    observed_start = max(lo, min((t["date"] for t in txns), default=first.isoformat()))
    observed_days = max(0, (first - _d(observed_start)).days)
    full_days = (first - _d(lo)).days
    divisor = months if observed_days >= full_days else observed_days / (365.25 / 12)
    this_month, usual, last = defaultdict(int), defaultdict(int), defaultdict(int)
    last_lo = _add_months(first, -1).isoformat()
    for t in txns:
        if t["date"] < lo:
            continue
        cat = _category(t, bank)
        if not cat:
            continue
        if t["date"] >= first.isoformat():
            this_month[cat] -= t["amount_cents"]
        else:
            usual[cat] -= t["amount_cents"]
            if t["date"] >= last_lo:
                last[cat] -= t["amount_cents"]
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    rows = []
    for cat in flexible_categories():
        avg = max(0, round(usual[cat] / divisor)) if divisor else 0
        spent, limit = this_month[cat], limits.get(cat)
        if not avg and not spent and limit is None:
            continue
        rows.append({"category": cat, "group": CATEGORY_GROUPS.get(cat, "Everyday"), "usual_cents": avg,
                     "last_month_cents": last[cat], "spent_cents": spent, "limit_cents": limit,
                     "left_cents": limit - spent if limit is not None else None})
    rows.sort(key=lambda r: (-(r["limit_cents"] if r["limit_cents"] is not None else r["usual_cents"]), r["category"]))

    live = [s for s in streams if not s["stopped"] and not s["possible"] and s.get("status") not in ("canceled", "ignore")]
    bills = sum(s["per_month_cents"] for s in live if CATEGORY_GROUPS.get(s["category"]) == "Bills")
    payments = sum(max(c.get("autopay_cents") or 0, c.get("minimum_cents") or 0)
                   for c in cards if c.get("balance_cents", 0) > 0)
    room = take_home_cents - bills - payments
    limited = [r for r in rows if r["limit_cents"] is not None]
    return {
        "month": first.isoformat()[:7], "day": today.day, "days_in_month": days_in_month, "months": months,
        "history_days": observed_days, "history_limited": observed_days < full_days,
        "rows": rows,
        "income_cents": take_home_cents, "bills_cents": bills, "card_payments_cents": payments, "room_cents": room,
        "usual_total_cents": sum(r["usual_cents"] for r in rows),
        "spent_total_cents": sum(r["spent_cents"] for r in rows),
        "limit_total_cents": sum(r["limit_cents"] for r in limited), "limits_set": len(limited),
        "over": [r["category"] for r in limited if r["left_cents"] < 0],
        "categories": flexible_categories(),
    }
