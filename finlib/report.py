"""Everything the dashboard shows, as one JSON-ready dict."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import json

from . import actions, budget, cancel_guide, config, db, forecast, health, quadrants, recurring
from .categorize import BILL_CATEGORIES, CATEGORY_GROUPS

STATUSES = ("review", "keep", "cancel", "canceled", "ignore")


CARD_PAYMENT_DAYS = 5   # a payment made on a card's site reaches the bank within about this many days


def still_coming(row: dict, since: str, txns: list[dict], accounts: dict[str, dict], today: date) -> bool:
    """Has money you recorded as moved still to show in the bank balances?

    A move between your own bank accounts is instant, so it counts only until newer balances arrive (they
    include it). A payment made on a card company's site is pulled from the bank a day or more later: it
    counts until the bank account shows that amount going out, or a few days have passed."""
    info = row["info"]
    amount, day = info["amount_cents"], info["date"]
    if accounts.get(info["to"], {}).get("type") == "credit":
        taken = any(t["account_id"] == info["from"] and t["amount_cents"] == -amount and t["date"] >= day for t in txns)
        return not taken and (today - date.fromisoformat(day)).days <= CARD_PAYMENT_DAYS
    return row["updated_at"] >= since and not any(
        t["account_id"] == info["to"] and t["amount_cents"] == amount and t["date"] >= day for t in txns)


def build(conn, demo: bool = False, config_dir: Path | None = None) -> dict:
    accounts = [dict(r) for r in conn.execute("SELECT id, name, institution, type FROM accounts ORDER BY rowid")]
    txns = [dict(r) for r in conn.execute(
        "SELECT id, account_id, date, description, merchant, merchant_key, amount_cents, category, kind "
        "FROM transactions ORDER BY date DESC, id DESC")]
    statuses = {r["stream_key"]: {"status": r["status"], "note": r["note"] or ""}
                for r in conn.execute("SELECT stream_key, status, note FROM recurring_status")}

    streams = recurring.detect(txns)
    legacy_counts = {}
    for s in streams:
        for key in s.get("legacy_keys", []):
            legacy_counts[key] = legacy_counts.get(key, 0) + 1
    for s in streams:
        saved = statuses.get(s["key"])
        if saved is None:
            # An old merchant-wide choice is safe only when it maps to exactly one account stream.
            saved = next((statuses[key] for key in s.get("legacy_keys", [])
                          if legacy_counts[key] == 1 and key in statuses), {})
        s["status"] = saved.get("status", "review")
        s["note"] = saved.get("note", "")
        statuses[s["key"]] = saved
    desc = {(t["merchant_key"], t["date"], -t["amount_cents"], t["account_id"]): t["description"].upper() for t in txns}
    for s in streams:
        texts = [desc.get((s["merchant_key"], c["date"], c["amount_cents"], c["account_id"]), "") for c in s["charges"][:6]]
        s["via_paypal"] = any("PAYPAL" in t or t.startswith("PP*") for t in texts)
        s["cancel"] = cancel_guide.lookup(s["key"], s["via_paypal"])
    waste = recurring.waste_flags(streams, txns, statuses)

    bills = []
    for cat in BILL_CATEGORIES:
        matches = [s for s in streams if s["category"] == cat and not s["stopped"]]
        paid = [t for t in txns if t["category"] == cat and t["kind"] == "spend"]
        bills.append({
            "category": cat,
            "streams": [s["key"] for s in matches],
            "per_month_cents": sum(s["per_month_cents"] for s in matches if not s["possible"]),
            "payments": len(paid),
            "last_date": paid[0]["date"] if paid else None,
            "last_cents": -paid[0]["amount_cents"] if paid else None,
        })

    cfg = Path(config_dir) if config_dir else None
    money_health = None
    if cfg and not demo:
        today = date.today()
        acct_rows = [dict(r) for r in conn.execute("SELECT id, name, type FROM accounts")]
        accounts_by_id = {a["id"]: a for a in acct_rows}
        nick = {a["id"]: a["nickname"] for a in health.load_json(cfg / "accounts.json", {}).get("accounts", []) if a.get("nickname")}
        done = {r["id"]: dict(r) for r in conn.execute("SELECT id, status, until, data, updated_at FROM action_status")}
        for r in done.values():
            r["info"] = json.loads(r["data"]) if r["data"] else {}
        balances = health.load_json(cfg / "balances.json", {})
        profile = health.load_json(cfg / "profile.json", {})
        cards_cfg = health.load_json(cfg / "cards.json", {}).get("cards", [])
        for card in cards_cfg:
            card.setdefault("name", accounts_by_id.get(card["account_id"], {}).get("name", card["account_id"]))
        since = balances.get("as_of_time") or ((balances.get("as_of") or today.isoformat()) + "T00:00:00")
        transfers = [{**r["info"], "from_name": nick.get(r["info"]["from"], r["info"]["from"]),
                      "to_name": nick.get(r["info"]["to"], r["info"]["to"])}
                     for r in done.values()
                     if r["status"] == "done" and r["info"].get("type") == "transfer"
                     and still_coming(r, since, txns, accounts_by_id, today)]
        money_health = health.compute(
            txns, streams, acct_rows, cards_cfg, balances,
            profile, today, transfers=transfers)
        own_last4 = {l4: a["id"] for a in health.load_json(cfg / "accounts.json", {}).get("accounts", []) for l4 in a.get("last4", [])}
        money_health["projection"] = forecast.build(txns, streams, accounts_by_id, own_last4, money_health["bills"], balances,
                                                    (money_health["income"].get("pay") or {}).get("source"), today)
        money_health["bank"] = health.account_outlook(money_health["bills"], balances, accounts_by_id, money_health["projection"],
                                                      money_health["income"].get("pay"), today)
        money_health["spend"] = budget.pay_periods(money_health["bills"], balances, accounts_by_id, money_health["projection"], today)
        money_health["budget"] = budget.monthly(txns, streams, money_health["cards"], accounts_by_id,
                                                (money_health["income"].get("pay") or {}).get("per_month_cents", 0),
                                                budget.load_limits(cfg), today)
        money_health["quadrants"] = quadrants.build(txns, quadrants.load(cfg), today)
        first_name = str(profile.get("first_name") or "").strip()     # optional: without it nothing is addressed by name
        todo = actions.build(money_health, accounts_by_id, nick, balances, streams,
                             health.load_json(cfg / "subscriptions_seen.json", {}), today,
                             name=first_name, plan=profile.get("debt_plan"))
        todo = actions.apply_changes(todo, health.load_json(cfg / "today.json", {}), first_name)
        todo = actions.drop_missing_links(todo, cfg.parent / "reports")   # reports/ sits beside config/

        def hidden_now(st):
            return st["status"] == "done" or (st["until"] or "") > today.isoformat()

        saved_actions = {x["id"]: actions.saved_value(x, done) for x in todo}
        money_health["actions"] = [x for x in todo if not (saved_actions[x["id"]] and hidden_now(saved_actions[x["id"]]))]
        # A newer per-account choice supersedes old merchant-wide marks. Do not
        # show the superseded mark as a second hidden action or Undo target.
        superseded = {key for x in todo for key in x.get("legacy_ids", [])
                      if key in done and done[key] is not saved_actions[x["id"]]}
        recent = sorted((r for key, r in done.items() if key not in superseded and hidden_now(r)),
                        key=lambda r: r["updated_at"], reverse=True)[:12]
        money_health["actions_hidden"] = [{"id": r["id"], "status": r["status"], "title": r["info"].get("title") or r["id"]}
                                          for r in recent]
        money_health["nicknames"] = nick
        money_health["first_name"] = first_name
        warnings = config.balance_warnings(balances, acct_rows, datetime.now())
        warnings += list(balances.get("remap_warnings", {}).values())
        configured_cards = {c["account_id"] for c in cards_cfg}
        warnings += [f"{a['name']}: card settings are missing; debt and payment estimates are incomplete."
                     for a in acct_rows if a["type"] == "credit" and a["id"] not in configured_cards]
        warnings += [f"{c['name']}: card balance is unknown; debt totals are incomplete."
                     for c in cards_cfg if c.get("balance") is None]
        warnings += money_health.get("warnings", [])
        warnings += (money_health.get("projection") or {}).get("warnings", [])
        warnings = list(dict.fromkeys(warnings))
        money_health["data_quality"] = {"status": "unknown" if warnings else "ok", "warnings": warnings}
        if warnings and money_health["level"] == "ok":
            money_health["level"], money_health["headline"] = "warning", "Needs updated information"
        posted = balances.get("posted") or {}
        money_health["balances"] = {"as_of": balances.get("as_of"), "as_of_time": balances.get("as_of_time"),
                                    "as_of_by_account": balances.get("as_of_by_account", {}),
                                    "source": balances.get("source"), "accounts": balances.get("accounts", {}),
                                    # available minus posted: what the bank shows as pending, already inside "accounts"
                                    "pending_cents": {k: round((balances.get("accounts", {}).get(k, v) - v) * 100) for k, v in posted.items()}}

    imports = [dict(r) for r in conn.execute(
        "SELECT path, account_id, format, rows, added, imported_at FROM imports ORDER BY imported_at DESC")]
    dates = [t["date"] for t in txns]
    return {
        "demo": demo,
        "last_import": db.get_meta(conn, "last_import"),
        "range": {"from": min(dates) if dates else None, "to": max(dates) if dates else None},
        "accounts": accounts,
        "categories": [{"name": c, "group": g} for c, g in CATEGORY_GROUPS.items()],
        "bill_categories": BILL_CATEGORIES,
        "transactions": txns,
        "recurring": streams,
        "waste": waste,
        "bills": bills,
        "imports": imports,
        "health": money_health,
    }
