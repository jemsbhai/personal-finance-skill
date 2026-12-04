"""Day-by-day projected bank balance: what is scheduled, plus the everyday spending that isn't.

The calendar already knows paydays, bills and card payments. This adds the money that leaves a
bank account without a schedule (debit purchases, Cash App, ATM, Zelle), learned from the last
13 weeks: a typical amount for each day of the week, and a cautious line taken from how heavy
real stretches of days have been. Money you moved in yourself, from a brokerage for example, is
never assumed: the point is to see when you would need to.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, timedelta

WEEKS = 13
HORIZON = 62          # days ahead that get a projected balance
ALL = "all"           # every bank account together; moves between them cancel out
CAUTIOUS = 0.8        # the cautious line: 4 stretches in 5 were lighter than this
LOW_CENTS = 20000     # below this a day is flagged as running low
_MASKED = re.compile(r"X{4,}(\d{4})")


def _d(s: str) -> date:
    return date.fromisoformat(s)


def _pct(values: list[int], p: float) -> int:
    """Percentile by linear interpolation; 0 for an empty list."""
    if not values:
        return 0
    v = sorted(values)
    k = (len(v) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return round(v[lo] + (v[hi] - v[lo]) * (k - lo))


def classify(txns: list[dict], accounts: dict[str, dict], streams: list[dict], own_last4: dict[str, str],
             payroll: str | None) -> list[tuple[dict, str]]:
    """Sort bank-account transactions into: 'out' and 'in' (everyday money with no schedule),
    'topup' (money you moved in from outside), or nothing (already on the calendar, or a move
    between your own accounts). Returns (transaction, kind) for the ones that count."""
    bank = {a for a, row in accounts.items() if row.get("type") == "bank"}
    scheduled = {(c["account_id"], c["date"], -c["amount_cents"]) for s in streams for c in s["charges"]}
    moves = [t for t in txns if t["account_id"] in bank and t["kind"] in ("transfer", "investing")]
    by_amount: dict[int, list[dict]] = defaultdict(list)
    for t in moves:
        by_amount[t["amount_cents"]].append(t)

    def internal(t: dict) -> bool:
        m = _MASKED.search(t.get("description") or "")
        if m:                                           # the bank names the other account: yours, or not
            return accounts.get(own_last4.get(m.group(1), ""), {}).get("type") in ("bank", "credit")
        # no account number in the text: the same amount going the other way in another of your bank accounts within two days
        return any(o["account_id"] != t["account_id"] and abs((_d(o["date"]) - _d(t["date"])).days) <= 2
                   for o in by_amount.get(-t["amount_cents"], ()))

    out = []
    for t in txns:
        acct, cents = t["account_id"], t["amount_cents"]
        if acct not in bank or not cents or (acct, t["date"], cents) in scheduled:
            continue
        if t["category"] == "Card Payment" or (t["kind"] == "income" and t["merchant"] == payroll):
            continue
        if t["kind"] in ("transfer", "investing"):
            if internal(t):
                continue
            out.append((t, "topup" if cents > 0 else "out"))
        else:
            out.append((t, "in" if cents > 0 else "out"))
    return out


def learn(txns: list[dict], accounts: dict[str, dict], streams: list[dict], own_last4: dict[str, str],
          payroll: str | None, today: date, weeks: int = WEEKS) -> dict:
    """What everyday money did over the last weeks, per bank account and for all of them together."""
    bank = [a for a, row in accounts.items() if row.get("type") == "bank"]
    dates = [t["date"] for t in txns if t["account_id"] in bank]
    end = min(today - timedelta(days=1), _d(max(dates))) if dates else today - timedelta(days=1)
    start = end - timedelta(days=weeks * 7 - 1)
    observed = {a: min((_d(t["date"]) for t in txns if t["account_id"] == a and _d(t["date"]) <= end), default=None)
                for a in bank}
    known = [d for d in observed.values() if d is not None]
    if known:
        start = max(start, min(known))
    n = (end - start).days + 1 if known else 0
    out = {a: [0] * n for a in bank + [ALL]}
    inn = {a: [0] * n for a in bank + [ALL]}
    names: dict[str, dict[str, int]] = {a: defaultdict(int) for a in bank + [ALL]}
    topups = {a: [] for a in bank + [ALL]}
    for t, kind in classify(txns, accounts, streams, own_last4, payroll):
        i = (_d(t["date"]) - start).days
        if not 0 <= i < n:
            continue
        for a in (t["account_id"], ALL):
            if kind == "topup":
                topups[a].append(t["amount_cents"])
            elif kind == "in":
                inn[a][i] += t["amount_cents"]
            else:
                out[a][i] -= t["amount_cents"]
                names[a][t["merchant"]] -= t["amount_cents"]
    stats = {}
    warnings = []
    for a in bank:
        first = max(start, observed[a]) if observed[a] is not None else end + timedelta(days=1)
        offset = (first - start).days
        stats[a] = _stats(out[a][offset:], inn[a][offset:], names[a], topups[a], first)
        active = any(t["account_id"] == a and today - timedelta(weeks=weeks) <= _d(t["date"]) <= today for t in txns)
        if active and 0 < stats[a]["observed_days"] < weeks * 7:
            label = accounts[a].get("nickname") or accounts[a].get("name") or a
            warnings.append(f"{label}: only {stats[a]['observed_days']} days of observed history; missing earlier days are not treated as zero spending.")
    stats[ALL] = _stats(out[ALL], inn[ALL], names[ALL], topups[ALL], start)
    # Accounts can have different start dates. Add their learned rates, not zeros for an account
    # before its first observed transaction. Import coverage may be narrower than transaction history.
    stats[ALL]["by_weekday"] = [sum(stats[a]["by_weekday"][d] for a in bank) for d in range(7)]
    for field in ("per_day_cents", "inflow_per_day_cents"):
        stats[ALL][field] = sum(stats[a][field] for a in bank)
    return {"from": start, "to": end, "days": n, "warnings": warnings,
            "coverage_basis": "observed transactions; gaps in imports cannot be verified", "accounts": stats}


def _stats(out: list[int], inn: list[int], names: dict[str, int], topups: list[int], start: date) -> dict:
    n = len(out)
    cap = _pct([v for v in out if v], 0.95)             # one-off days don't set the typical day
    capped = [min(v, cap) for v in out]
    by_weekday = []
    for wd in range(7):                                 # Monday = 0, like date.weekday()
        days = [capped[i] for i in range(n) if (start + timedelta(days=i)).weekday() == wd]
        by_weekday.append(round(sum(days) / len(days)) if days else round(sum(capped) / n) if n else 0)
    weeks_in = sorted(sum(inn[i:i + 7]) for i in range(0, n - 6, 7))
    over = [abs(sum(out[i:i + 14]) - sum(by_weekday[(start + timedelta(days=j)).weekday()] for j in range(i, i + 14)))
            for i in range(max(0, n - 13))]
    return {"daily": out, "from": start, "observed_days": n, "by_weekday": by_weekday,
            "per_day_cents": round(sum(capped) / n) if n else 0,
            # other deposits (Zelle, cash, refunds) count only as much as a middling week brings: nothing, if most weeks bring none
            "inflow_per_day_cents": round(_pct(weeks_in, 0.5) / 7),
            "in_weeks": sum(1 for w in weeks_in if w > 0), "weeks": len(weeks_in),
            "miss_14_cents": _pct(over, 0.5),
            "out_total_cents": sum(out), "in_total_cents": sum(inn),
            "topups_cents": sum(topups), "topups": len(topups),
            "top": sorted(names.items(), key=lambda kv: -kv[1])[:6]}


def _cautious_extra(daily: list[int], by_weekday: list[int], start: date, horizon: int) -> list[int]:
    """How much more than typical a stretch of k days has cost in 4 cases out of 5, for k = 1..horizon.
    Measured on real runs of days up to four weeks; longer stretches grow with the square root of time."""
    n = len(daily)
    typical = [by_weekday[(start + timedelta(days=i)).weekday()] for i in range(n)]
    extra = [0] * (horizon + 1)
    measured = min(28, horizon, n // 3)
    for k in range(1, measured + 1):
        over = [sum(daily[i:i + k]) - sum(typical[i:i + k]) for i in range(n - k + 1)]
        extra[k] = max(extra[k - 1], _pct(over, CAUTIOUS), 0)
    for k in range(measured + 1, horizon + 1):
        extra[k] = round(extra[measured] * (k / measured) ** 0.5) if measured else 0
    return extra


def project(model: dict, events: list[dict], balances: dict, accounts: dict[str, dict], today: date,
            horizon: int = HORIZON) -> dict:
    """Projected end-of-day balance for each bank account and for all of them together.
    'expected' takes typical everyday spending off the scheduled balance and adds the small,
    regular part of other deposits; 'low' is the cautious line with heavier spending and none."""
    start_bal = {k: round(v * 100) for k, v in (balances.get("accounts") or {}).items() if accounts.get(k, {}).get("type") == "bank"}
    if not start_bal:
        return {"available": False, "warnings": model.get("warnings", [])}
    warnings = list(model.get("warnings", []))
    account_dates = balances.get("as_of_by_account") or {}
    fallback_date = balances.get("as_of_time") or balances.get("as_of")
    views = {}
    for acct in start_bal:
        m = model["accounts"].get(acct)
        if not m:
            continue
        stamp = account_dates.get(acct, fallback_date)
        as_of = min(_d(str(stamp)[:10]), today) if stamp else today
        if not stamp:
            warnings.append(f"{acct}: balance timestamp is unknown; the projection cannot account for activity since that balance.")
        stale = (today - as_of).days
        mine = [e for e in events if e.get("affects_cash") and not e.get("in_balance")   # in_balance: the bank already counts it
                and e["account_id"] == acct]
        sched: dict[str, int] = defaultdict(int)
        for e in mine:
            sched[e["date"]] += e["amount_cents"]
        reserves: dict[str, int] = defaultdict(int)
        for e in events:
            if e.get("reserve_cents") and e.get("pay_from") == acct:
                reserves[e["date"]] += e["reserve_cents"]
        extra = _cautious_extra(m["daily"], m["by_weekday"], m.get("from", model["from"]), horizon + stale)
        balance = start_bal[acct]
        scheduled = spent = 0
        days = []
        for k in range(min(0, 1 - stale), horizon + 1):  # k = 0 is today; days since the balances were read count too
            d = today + timedelta(days=k)
            if d > as_of:                                # the balance was read on as_of, after that day's spending
                spent += m["by_weekday"][d.weekday()] - m["inflow_per_day_cents"]
            if k < 0:
                continue
            scheduled += sched.get(d.isoformat(), 0) - reserves.get(d.isoformat(), 0)
            elapsed = (d - as_of).days
            expected = balance + scheduled - spent
            low = balance + scheduled - (spent + m["inflow_per_day_cents"] * elapsed) - extra[elapsed]
            days.append({"date": d.isoformat(), "scheduled_cents": sched.get(d.isoformat(), 0),
                         "reserved_cents": reserves.get(d.isoformat(), 0),
                         "everyday_cents": m["by_weekday"][d.weekday()] if d > as_of else 0,
                         "expected_cents": expected, "low_cents": low})
        views[acct] = {"start_cents": balance, "as_of": as_of.isoformat() if stamp else None,
                       "days": days, "summary": _summary(days, mine, today),
                       "per_day_cents": m["per_day_cents"], "inflow_per_day_cents": m["inflow_per_day_cents"],
                       "by_weekday": m["by_weekday"], "topups_cents": m["topups_cents"], "topups": m["topups"],
                       "other_in_cents": m["in_total_cents"], "other_in_weeks": m["in_weeks"], "miss_14_cents": m["miss_14_cents"],
                       "top": [{"name": k, "cents": v} for k, v in m["top"]]}
    if not views:
        return {"available": False, "warnings": warnings}
    # Project each starting balance from its own observation date. Applying the oldest
    # account's date to all balances would subtract past spending from fresh accounts too.
    bank_views = list(views.values())
    days = []
    unallocated = defaultdict(int)
    for e in events:
        if e.get("reserve_cents") and e.get("pay_from") not in views:
            unallocated[e["date"]] += e["reserve_cents"]
    held_reserve = 0
    for k in range(horizon + 1):
        day = (today + timedelta(days=k)).isoformat()
        held_reserve += unallocated[day]
        rows = [v["days"][k] for v in bank_views]
        combined = {key: sum(r.get(key, 0) for r in rows)
                    for key in ("scheduled_cents", "reserved_cents", "everyday_cents", "expected_cents", "low_cents")}
        combined["reserved_cents"] += unallocated[day]
        combined["expected_cents"] -= held_reserve
        combined["low_cents"] -= held_reserve
        days.append({"date": day, **combined})
    cash = [e for e in events if e.get("affects_cash") and not e.get("in_balance") and e["account_id"] in views]
    m = model["accounts"][ALL]
    views[ALL] = {"start_cents": sum(v["start_cents"] for v in bank_views), "days": days,
                  "summary": _summary(days, cash, today),
                  "per_day_cents": sum(v["per_day_cents"] for v in bank_views),
                  "inflow_per_day_cents": sum(v["inflow_per_day_cents"] for v in bank_views),
                  "by_weekday": [sum(v["by_weekday"][d] for v in bank_views) for d in range(7)],
                  "topups_cents": m["topups_cents"], "topups": m["topups"], "other_in_cents": m["in_total_cents"],
                  "other_in_weeks": m["in_weeks"], "miss_14_cents": m["miss_14_cents"],
                  "top": [{"name": key, "cents": value} for key, value in m["top"]]}
    stamps = [v["as_of"] for v in bank_views if v.get("as_of")]
    return {"available": True, "as_of": min(stamps) if stamps else None, "learned_from": model["from"].isoformat(),
            "learned_to": model["to"].isoformat(), "weeks": model["days"] // 7, "horizon": horizon,
            "observed_days": model["days"], "warnings": warnings,
            "low_cents": LOW_CENTS, "views": views, "order": [ALL] + list(start_bal)}


def _summary(days: list[dict], events: list[dict], today: date) -> dict:
    """The few facts worth saying out loud: the lowest point in each stretch between paydays, and
    the first day each line goes below zero."""
    paydays = sorted({e["date"] for e in events if e["kind"] == "pay" and e["date"] > today.isoformat()})
    edges = [days[0]["date"]] + [p for p in paydays if p <= days[-1]["date"]] + ["9999-12-31"]
    lows = []
    for a, b in zip(edges, edges[1:]):
        stretch = [d for d in days if a <= d["date"] < b]
        if stretch:
            low = min(stretch, key=lambda d: d["expected_cents"])
            lows.append({"from": a, "until": b if b < "9999" else None, "date": low["date"],
                         "expected_cents": low["expected_cents"], "low_cents": low["low_cents"]})
    overall = min(days, key=lambda d: d["expected_cents"])
    first = lambda key: next((d["date"] for d in days if d[key] < 0), None)  # noqa: E731
    return {"next_payday": paydays[0] if paydays else None, "lows": lows,
            "lowest": {"date": overall["date"], "expected_cents": overall["expected_cents"], "low_cents": overall["low_cents"]},
            "below_zero": first("expected_cents"), "low_below_zero": first("low_cents"),
            "end": {"date": days[-1]["date"], "expected_cents": days[-1]["expected_cents"], "low_cents": days[-1]["low_cents"]}}


RECENT_DAYS = 14      # the stretch that shows whether the habit is changing


def habits(model: dict) -> dict:
    """Everyday spending as a habit to watch, all bank accounts together: the usual day (what the forecast uses),
    the last two weeks against the two before them, and each week's total. It is read straight from the
    transactions, so spending less shows up here by itself: in the last-two-weeks figure within days, and in the
    13-week usual as the heavier weeks drop off the far end."""
    m = (model.get("accounts") or {}).get(ALL)
    if not m or not m["daily"]:
        return {}
    daily, start, n = m["daily"], model["from"], model["days"]
    recent, before = daily[-RECENT_DAYS:], daily[-2 * RECENT_DAYS:-RECENT_DAYS]
    weeks = [{"from": (start + timedelta(days=i)).isoformat(), "to": (start + timedelta(days=min(i + 6, n - 1))).isoformat(),
              "cents": sum(daily[i:i + 7])} for i in range(0, n, 7)]
    return {"from": start.isoformat(), "to": model["to"].isoformat(), "weeks_learned": n // 7,
            "observed_days": n,
            "usual_cents": m["per_day_cents"],
            "recent_days": len(recent), "recent_cents": round(sum(recent) / len(recent)),
            "before_cents": round(sum(before) / len(before)) if before else None,
            "weeks": weeks, "usual_week_cents": m["per_day_cents"] * 7,
            "quiet_days": sum(1 for v in daily[-30:] if v == 0), "quiet_of": min(30, n),
            "top": [{"name": k, "cents": v} for k, v in m["top"][:3]]}


def build(txns: list[dict], streams: list[dict], accounts: dict[str, dict], own_last4: dict[str, str], bills: dict,
          balances: dict, payroll: str | None, today: date) -> dict:
    model = learn(txns, accounts, streams, own_last4, payroll, today)
    out = project(model, bills["events"], balances, accounts, today)
    out["habits"] = habits(model)
    return out
