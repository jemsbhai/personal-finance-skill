"""The day's briefing as plain text: bank balances, what is scheduled to come out, what to do, what's new.

`python3 fin.py brief` prints it. The daily money check (AGENTS.md, skills/money-check) reads this and nothing
else, so every number an answer needs is here already worked out: nobody should have to redo the sums.
It only reads. It never contacts a bank; `python3 fin.py sync` does that, before this runs.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from .config import balance_warnings

STALE_HOURS = 36      # banks report about once a day; older than this and the balances may be off
NEW_LIMIT = 25        # most new transactions to list
SOON_DAYS = 7
ALARM = re.compile(r"OVERDRAFT|RETURNED|NSF|INSUFFICIENT|LATE FEE|REVERSAL", re.I)
LEVEL = {"critical": "Urgent", "serious": "Important", "warning": "Soon"}
GROUPS = (("interest", "Lower your interest"), ("spending", "Cut subscriptions and spending"))


def money(cents: int, sign: bool = False) -> str:
    return ("-" if cents < 0 else "+" if sign else "") + f"${abs(cents) / 100:,.2f}"


def _d(s: str) -> date:
    return date.fromisoformat(s[:10])


def day(iso: str, today: date) -> str:
    d = _d(iso)
    if d == today:
        return "Today"
    if d == today + timedelta(days=1):
        return "Tomorrow"
    return f"{d:%a}, {d:%b} {d.day}"


def when(iso: str | None) -> str:
    if not iso:
        return "unknown"
    t = datetime.fromisoformat(iso)
    return f"{t:%a}, {t:%b} {t.day}, {t.hour % 12 or 12}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


def item_name(e: dict) -> str:
    """'Example Rewards Card ...1111 payment' -> 'Example Rewards Card autopay'; a paycheck is just 'Paycheck'."""
    name = re.sub(r"\s*·\s*\$[\d,.]+", "", re.sub(r"\s*\.\.\.\d{4}", "", e["name"])).replace(" (estimated)", "")
    if e["kind"] == "card_payment":
        return re.sub(r" payment$", "", name) + " autopay"
    return "Paycheck" if e["kind"] == "pay" else name


def new_transactions(conn, seen_id: int | None, today: date) -> list[dict]:
    """Rows added since the last briefing; the first time, whatever is dated in the last three days."""
    if seen_id is None:
        where, arg = "date >= ?", (today - timedelta(days=3)).isoformat()
    else:
        where, arg = "id > ?", seen_id
    return [dict(r) for r in conn.execute(
        f"SELECT id, account_id, date, description, merchant, amount_cents, category, kind FROM transactions WHERE {where} "
        "ORDER BY date DESC, id DESC", (arg,))]


def render(data: dict, sync: dict, new: list[dict], seen_at: str | None, today: date, now: datetime) -> str:
    h = data["health"]
    accounts = {a["id"]: a for a in data["accounts"]}
    nick = h.get("nicknames") or {}

    def label(acct: str, full: bool = False) -> str:
        a = accounts.get(acct, {})
        name = nick.get(acct) or a.get("name", acct)
        name = name[:1].upper() + name[1:]
        last4 = re.search(r"\b\d{4}\b", a.get("name", ""))
        return f"{name} ({a.get('institution', '')} ...{last4.group(0)})" if full and last4 else name

    out: list[str] = [f"MONEY CHECK for {today:%A}, {today:%b} {today.day}, {today.year}", ""]
    shown_warnings = set()

    def append_warnings(warnings):
        for warning in warnings:
            if warning not in shown_warnings:
                out.append(f"WARNING: {warning}")
                shown_warnings.add(warning)

    quality = h.get("data_quality") or {}
    append_warnings([*(quality.get("warnings") or []), *(h.get("warnings") or []),
                     *((h.get("projection") or {}).get("warnings") or [])])

    # ---- how fresh the numbers are
    bal = h["balances"]
    stamp = bal.get("as_of_time") or bal.get("as_of")
    if stamp:
        src = "your banks, through SimpleFIN" if bal.get("source") == "SimpleFIN" else "numbers typed in by hand"
        out.append(f"Oldest bank balance is from {when(stamp)} ({src}); individual accounts may have different dates.")
        observed = datetime.fromisoformat(stamp)
        current = now.astimezone(observed.tzinfo) if observed.tzinfo else now.replace(tzinfo=None)
        if (current - observed).total_seconds() / 3600 > STALE_HOURS:
            out.append("WARNING: that is older than a day and a half. Say so before anything else: balances may have moved.")
    warnings = list((h.get("data_quality") or {}).get("warnings", []))
    warnings += balance_warnings(bal, data["accounts"], now)
    for warning in dict.fromkeys(warnings):
        out.append(f"WARNING: {warning}")
    if warnings:
        out.append("Assessment incomplete: do not conclude that nothing needs attention from these estimates.")
    if not sync.get("connected"):
        out.append("Bank sync is not connected, so nothing updates by itself.")
    else:
        out.append(f"Last sync with the banks: {when(sync.get('last_sync'))}.")
        for m in sync.get("messages") or []:
            out.append(f"WARNING, SimpleFIN says: {m.get('msg') if isinstance(m, dict) else m}")
        if sync.get("needs_matching"):
            out.append(f"WARNING: {sync['needs_matching']} bank accounts are waiting to be matched (dashboard, Settings, Bank connection).")

    # ---- bank accounts
    b = h.get("bank") or {"accounts": []}
    payday = b.get("next_payday")
    out += ["", "== BANK ACCOUNTS ==", f"Together: {money(b.get('total_cents', 0))}"]
    if payday:
        left = b["left_before_payday_cents"]
        out.append(f"Before the next paycheck ({day(payday, today)}, {money(b.get('payday_cents') or 0, True)}): "
                   f"{money(b['out_before_payday_cents'])} is scheduled to come out, which "
                   + (f"leaves {money(left)}." if left >= 0 else f"is {money(-left)} MORE than the accounts hold."))
        if b.get("everyday_per_day_cents") and b.get("expected_before_payday_cents") is not None:
            out.append(f"Everyday spending (debit card, Cash App, ATM) is not in the lists below. It usually runs about "
                       f"{money(b['everyday_per_day_cents'])} a day; with it, the accounts together would be at about "
                       f"{money(b['expected_before_payday_cents'])} the day before payday.")
    for a in b["accounts"]:
        out += ["", f"{label(a['id'], True)}: {money(a['balance_cents'])}"]
        if a.get("pending_cents"):
            out.append(f"  (an available balance: it already counts {money(a['pending_cents'], True)} still pending at the bank)")
        if payday and a["items"]:
            out.append(f"  Before the next paycheck: {money(a['out_before_payday_cents'])} is scheduled to come out of this account, "
                       f"leaving {money(a['left_before_payday_cents'])}.")
        if a["low"]:
            out.append(f"  SHORT: this account would be at {money(a['low']['balance_after_cents'])} on {day(a['low']['date'], today)}, "
                       f"after {item_name(a['low'])}.")
        if not a["items"]:
            out.append("  Nothing is scheduled to come out in the next 30 days.")
        marked = False
        for i in a["items"]:
            if payday and not i["before_payday"] and not marked:
                out.append(f"  ---- next paycheck: {day(payday, today)} ----")
                marked = True
            after = "already in the balance" if i["in_balance"] else f"leaves {money(i['balance_after_cents'])}"
            out.append(f"  {day(i['date'], today):<12} {money(i['amount_cents'], True):>11}  {item_name(i):<38} {after}")

    for v in b.get("invested") or []:
        cash = f", of which {money(v['cash_cents'])} is cash" if v.get("cash_cents") is not None else ""
        out += ["", f"{label(v['id'])}{' (' + v['name'] + ')' if v.get('name') else ''}: {money(v['balance_cents'])}{cash}",
                "  Investments, not a bank account: NOT part of the totals above or of Available to spend. Nothing is scheduled from it."]

    # ---- available to spend, by pay period
    spend = h.get("spend") or {"periods": []}
    if spend["periods"]:
        out += ["", "== AVAILABLE TO SPEND (after scheduled withdrawals and payment reserves) =="]
        for p in spend["periods"]:
            span = f"{'Now' if p['current'] else day(p['from'], today)} to {day(p['last_day'], today)} ({p['days']} days)"
            start = f"{money(p['starts_with_cents'])} in the accounts" if p["current"] else f"{money(p['in_cents'])} coming in"
            if p["current"] and p["in_cents"]:
                start += f" plus {money(p['in_cents'])} coming in"
            reserve = f", {money(p['reserved_cents'])} reserved for minimum payments not yet reflected in bank balances" if p.get("reserved_cents") else ""
            line = f"{span}: {start}, {money(p['out_cents'])} scheduled out{reserve}, so {money(p['available_cents'])} available"
            line += f" (about {money(p['per_day_cents'])} a day)." if p["available_cents"] > 0 else " (nothing left for everyday spending)."
            if p.get("usual_cents"):
                line += f" Usual everyday spending over those days: about {money(p['usual_cents'])}."
            out.append(line)

    # ---- everyday spending as a habit
    hab = (h.get("projection") or {}).get("habits") or {}
    if hab:
        out += ["", "== EVERYDAY SPENDING (debit card, Cash App, ATM; no bills or card payments) ==",
                f"Usual: about {money(hab['usual_cents'])} a day, from " +
                (f"{hab['observed_days']} observed days." if hab.get("observed_days") is not None else f"the last {hab['weeks_learned']} weeks.")]
        if hab.get("before_cents") is not None:
            diff = hab["recent_cents"] - hab["before_cents"]
            trend = "about the same as" if abs(diff) * 10 < max(hab["before_cents"], 1) else f"{money(abs(diff))} a day {'LESS' if diff < 0 else 'MORE'} than"
            out.append(f"Last {hab['recent_days']} days: {money(hab['recent_cents'])} a day, {trend} the {hab['recent_days']} days before ({money(hab['before_cents'])} a day).")
        out.append(f"Days with no everyday spending in the last {hab['quiet_of']}: {hab['quiet_days']}. "
                   "Biggest pieces: " + ", ".join(f"{t['name']} {money(t['cents'])}" for t in hab["top"]) + ".")

    # ---- this month against the limits set on the Budget tab
    bud = h.get("budget") or {}
    if bud.get("limits_set"):
        out += ["", f"== BUDGET, {bud['month']} (day {bud['day']} of {bud['days_in_month']}) ==",
                f"Limits set on {bud['limits_set']} categories, {money(bud['limit_total_cents'])} a month in all. "
                f"After bills and card payments a month's pay leaves {money(bud['room_cents'])}."]
        for r in bud["rows"]:
            if r["limit_cents"] is not None:
                state = f"OVER by {money(-r['left_cents'])}" if r["left_cents"] < 0 else f"{money(r['left_cents'])} left"
                out.append(f"  {r['category']:<22} spent {money(r['spent_cents']):>10} of {money(r['limit_cents']):>10}  {state}")

    # ---- cards in trouble
    cards = h.get("cards") or []
    flagged = lambda text: [c["name"] for c in cards if any(f["text"] == text for f in c.get("flags", []))]  # noqa: E731
    out += ["", "== CARDS ==", "Past due: " + (", ".join(flagged("Past due")) or "none") + ".",
            "Over the limit: " + (", ".join(flagged("Over the limit")) or "none") + "."]

    # ---- what to do
    acts = h.get("actions") or []
    urgent = [a for a in acts if a["group"] == "now"]
    out += ["", "== TO DO (the dashboard's Today list) ==", f"Urgent ({len(urgent)}):" if urgent else "Urgent: nothing."]
    for n, a in enumerate(urgent, 1):
        due = f", by {day(a['due'], today)}" if a.get("due") else ""
        out.append(f"{n}. [{LEVEL.get(a['level'], a['level'])}{due}] {a['title']}")
        out.append(f"   Why: {a['why']}")
        if a.get("detail"):
            out.append(f"   More: {a['detail']}")
        for link in ([a["link"]] if a.get("link") else []) + (a.get("links") or []):
            out.append(f"   Button: {link['label']} -> {link['url']}")
    for key, title in GROUPS:
        items = [a for a in acts if a["group"] == key]
        if items:
            out.append(f"{title} ({len(items)} steps, not urgent):")
            out += [f"   - {a['title']}" + (f" (by {day(a['due'], today)})" if a.get("due") else "") for a in items]
    soon = (today + timedelta(days=1)).isoformat()
    dated = [a for a in acts if a.get("due") and a["due"] <= soon]
    out.append("Dated today or tomorrow: " + ("; ".join(f"{a['title']} (by {day(a['due'], today)})" for a in dated) if dated else "nothing."))
    hidden = h.get("actions_hidden") or []
    if hidden:
        out.append("Already done or put off: " + "; ".join(f"{a['title']} ({'later' if a['status'] == 'later' else 'done'})" for a in hidden))

    # ---- the next week, cards included
    week = (today + timedelta(days=SOON_DAYS)).isoformat()
    card = [e for e in h["bills"]["events"] if e["date"] <= week and e["kind"] in ("charge", "due")]
    if card:
        out += ["", f"== ON YOUR CARDS, NEXT {SOON_DAYS} DAYS (no cash leaves a bank account) =="]
        for e in card:
            if e["kind"] == "due":
                state = "PENDING" if e.get("payment_status") == "confirmed_pending_clear" else "PROBLEM"
                out.append(f"  {day(e['date'], today):<12} {state}: {e['name']}. {e.get('note') or ''}".rstrip())
            else:
                state = {"cancel": " (marked to cancel)", "review": " (not decided yet)"}.get(e.get("status"), "")
                out.append(f"  {day(e['date'], today):<12} {money(e['amount_cents'], True):>11}  {item_name(e)} on {label(e['account_id'])}{state}")

    # ---- what changed
    out += ["", "== NEW SINCE THE LAST CHECK ==" + (f" ({when(seen_at)})" if seen_at else " (first check: the last three days)")]
    alarm = lambda t: t["category"] == "Fees & Interest" and bool(ALARM.search(t["description"] or ""))  # noqa: E731
    bad = [t for t in new if alarm(t)]
    out.append("Late fees, overdraft fees or returned payments among them: " +
               ("; ".join(f"{t['merchant'] or t['description'][:40]} {money(t['amount_cents'], True)} on {label(t['account_id'])}" for t in bad) if bad else "none") + ".")
    if not new:
        out.append("  No new transactions.")
    new = bad + [t for t in new if not alarm(t)]          # the ones that matter first, in case the list is cut short
    for t in new[:NEW_LIMIT]:
        flag = "  <-- FEE OR RETURNED PAYMENT, mention it" if alarm(t) else \
            "  (routine interest or fee)" if t["category"] == "Fees & Interest" else ""
        out.append(f"  {day(t['date'], today):<12} {money(t['amount_cents'], True):>11}  {label(t['account_id']):<22} {t['merchant'] or t['description'][:40]}{flag}")
    if len(new) > NEW_LIMIT:
        out.append(f"  ...and {len(new) - NEW_LIMIT} more.")
    return "\n".join(out) + "\n"
