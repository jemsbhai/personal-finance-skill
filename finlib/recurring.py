"""Find recurring charges (subscriptions and bills) and flag likely waste."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from statistics import median, pstdev
from urllib.parse import quote

from .categorize import BILL_CATEGORIES, CATEGORY_GROUPS, SUBSCRIPTION_CATEGORIES

# label, shortest gap, longest gap, typical gap (days), charges per month
CADENCES = (
    ("Weekly", 5, 9, 7, 52 / 12),
    ("Every 2 weeks", 12, 17, 14, 26 / 12),
    ("Monthly", 25, 36, 30.44, 1.0),
    ("Every 2 months", 55, 68, 61, 0.5),
    ("Quarterly", 82, 100, 91, 1 / 3),
    ("Twice a year", 165, 200, 182, 1 / 6),
    ("Yearly", 345, 385, 365, 1 / 12),
)
FLEXIBLE = {"Monthly", "Every 2 months", "Quarterly", "Twice a year", "Yearly"}
RECURRING_FRIENDLY = set(BILL_CATEGORIES) | set(SUBSCRIPTION_CATEGORIES) | {"Utilities", "Loans & Buy Now Pay Later"}


def _d(s: str) -> date:
    return date.fromisoformat(s)


def cadence_of(dates: list[date]):
    """Return (label, typical gap, per-month factor) when the dates repeat on a schedule."""
    days = sorted(set(dates))
    if len(days) < 2:
        return None
    gaps = [(b - a).days for a, b in zip(days, days[1:])]
    mid = median(gaps)
    for label, lo, hi, typical, per_month in CADENCES:
        if lo <= mid <= hi:
            # a gap of about two periods (one missed or late charge) still counts
            fits = sum(1 for g in gaps if lo <= g <= hi or 2 * lo <= g <= 2 * hi)
            return (label, typical, per_month) if fits / len(gaps) >= 0.75 else None
    return None


def _variation(amounts: list[int]) -> float:
    m = sum(amounts) / len(amounts)
    return pstdev(amounts) / m if m else 0.0


def _steady_day(dates: list[date]) -> bool:
    """Bills land on about the same day each month; restaurant visits do not."""
    mid = median(d.day for d in dates)
    return all(min(abs(d.day - mid), 31 - abs(d.day - mid)) <= 5 for d in dates)


def _split_by_amount(items: list[dict]) -> list[list[dict]]:
    """One merchant can bill several subscriptions (Apple: iCloud $2.99, Music $10.99).
    Subscription prices repeat to the cent, so the match is tight."""
    clusters: list[list[dict]] = []
    for t in sorted(items, key=lambda t: -t["amount_cents"]):
        a = -t["amount_cents"]
        if clusters:
            ref = -clusters[-1][0]["amount_cents"]
            if abs(a - ref) <= max(5, 0.005 * ref):
                clusters[-1].append(t)
                continue
        clusters.append([t])
    return clusters


def _stream(key: str, name: str, items: list[dict], cad, variable: bool, last_seen: dict[str, date]) -> dict:
    items = sorted(items, key=lambda t: t["date"])
    label, typical_gap, per_month = cad
    amounts = [-t["amount_cents"] for t in items]
    # two price levels is a price change, not a variable bill
    variable = variable and len(set(amounts)) > 2
    typical = int(median(amounts[-3:])) if variable else amounts[-1]
    last, first = _d(items[-1]["date"]), _d(items[0]["date"])
    next_date = last + timedelta(days=round(typical_gap))
    account_counts: dict[str, int] = defaultdict(int)
    for t in items:
        account_counts[t["account_id"]] += 1
    # stopped = no charge for 1.5 periods before the newest data we have for that account
    data_end = max((last_seen.get(a, last) for a in account_counts), default=last)
    stopped = (data_end - last).days > 1.5 * typical_gap + 3
    price_change = None
    if not variable:
        for i in range(len(amounts) - 1, 0, -1):
            if amounts[i] != amounts[i - 1]:
                price_change = {"from_cents": amounts[i - 1], "to_cents": amounts[i], "date": items[i]["date"]}
                break
    # the same charge on two accounts within one period
    window_start = last - timedelta(days=max(5, round(typical_gap * 0.8)))
    recent_accounts = {t["account_id"] for t in items if _d(t["date"]) >= window_start}
    category = items[-1]["category"]
    return {
        "key": key,
        "name": name,
        "merchant_key": items[-1]["merchant_key"],
        "category": category,
        "group": CATEGORY_GROUPS.get(category, "Everyday"),
        "cadence": label,
        "variable": variable,
        "typical_cents": typical,
        "per_month_cents": round(typical * per_month),
        "per_year_cents": round(typical * per_month * 12),
        "last_cents": amounts[-1],
        "first_date": first.isoformat(),
        "last_date": last.isoformat(),
        "next_date": None if stopped else next_date.isoformat(),
        "count": len(items),
        "accounts": sorted(account_counts, key=lambda a: -account_counts[a]),
        "on_two_accounts": len(recent_accounts) > 1 and not variable,
        "stopped": stopped,
        "price_change": price_change,
        "possible": False,
        "charges": [{"date": t["date"], "amount_cents": -t["amount_cents"], "account_id": t["account_id"]}
                    for t in reversed(items)],
    }


def detect(txns: list[dict]) -> list[dict]:
    """txns: dicts with date, amount_cents, merchant, merchant_key, category, kind, account_id."""
    spend = [t for t in txns if t["kind"] == "spend" and t["amount_cents"] < 0]
    last_seen: dict[str, date] = {}
    for t in txns:
        d = _d(t["date"])
        if d > last_seen.get(t["account_id"], date.min):
            last_seen[t["account_id"]] = d
    by_key: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for t in spend:
        by_key[t["merchant_key"], t["account_id"]].append(t)

    streams = []
    for (merchant_key, account_id), items in by_key.items():
        key = f"{merchant_key}|account:{quote(account_id, safe='')}"
        items.sort(key=lambda t: t["date"])
        name = items[-1]["merchant"]
        category = items[-1]["category"]
        if category in ("Fees & Interest", "Cash & ATM"):
            continue
        dates = [_d(t["date"]) for t in items]
        amounts = [-t["amount_cents"] for t in items]
        found = []
        # Bills and subscriptions repeat by design; a store or restaurant needs more proof.
        friendly = category in RECURRING_FRIENDLY

        # 1. the merchant as one stream: one charge per period, the amount may vary or change price
        cad = cadence_of(dates)
        if cad and len(set(dates)) == len(dates) and (friendly or len(items) >= 3):
            varies = _variation(amounts) > 0.08
            if not varies or (cad[0] in FLEXIBLE and len(items) >= 3
                              and (category in RECURRING_FRIENDLY or _steady_day(dates))):
                if not varies or category in RECURRING_FRIENDLY or _variation(amounts) < 0.6:
                    stream = _stream(key, name, items, cad, varies, last_seen)
                    stream["legacy_keys"] = [merchant_key, f"{merchant_key}|{stream['typical_cents']}"]
                    found.append(stream)

        # 2. several fixed charges from one merchant
        if not found:
            clusters = [c for c in _split_by_amount(items) if len(c) >= (2 if friendly else 4)]
            for cluster in clusters:
                cd = cadence_of([_d(t["date"]) for t in cluster])
                if cd and (friendly or cd[0] in ("Weekly", "Every 2 weeks", "Monthly")):
                    label = name if len(clusters) == 1 else f"{name} · ${-cluster[-1]['amount_cents'] / 100:,.2f}"
                    amount = -cluster[-1]["amount_cents"]
                    stream = _stream(f"{key}|{amount}", label, cluster, cd, False, last_seen)
                    stream["legacy_keys"] = [f"{merchant_key}|{amount}"]
                    found.append(stream)

        # 3. a subscription-type merchant seen once or twice: maybe yearly, maybe new
        if not found and category in RECURRING_FRIENDLY and category not in ("Rent",) and len(items) <= 2:
            s = _stream(key, name, items, ("Not sure yet", 365, 1 / 12), False, last_seen)
            s.update(possible=True, next_date=None, stopped=False)
            s["legacy_keys"] = [merchant_key]
            found.append(s)
        streams.extend(found)

    for s in streams:
        s["on_two_accounts"] = not s["stopped"] and not s["possible"] and any(
            other["merchant_key"] == s["merchant_key"] and other["accounts"] != s["accounts"]
            and not other["stopped"] and not other["possible"] for other in streams)
    streams.sort(key=lambda s: (s["possible"], s["stopped"], -s["per_year_cents"]))
    return streams


def waste_flags(streams: list[dict], txns: list[dict], statuses: dict[str, dict]) -> dict:
    """Things worth a second look. Nothing here is cancelled automatically."""
    def active(s):
        return not s["stopped"] and not s["possible"] and statuses.get(s["key"], {}).get("status") not in ("canceled", "ignore")

    live = [s for s in streams if active(s)]
    fees = [t for t in txns if t["category"] == "Fees & Interest" and t["amount_cents"] < 0]
    fee_by_type: dict[str, dict] = defaultdict(lambda: {"total_cents": 0, "count": 0, "accounts": set()})
    for t in fees:
        f = fee_by_type[t["merchant"]]
        f["total_cents"] += -t["amount_cents"]
        f["count"] += 1
        f["accounts"].add(t["account_id"])
    fee_list = sorted(({"name": k, "total_cents": v["total_cents"], "count": v["count"], "accounts": sorted(v["accounts"])}
                       for k, v in fee_by_type.items()), key=lambda f: -f["total_cents"])

    overlap = []
    for cat in ("Streaming & Media", "AI Tools"):
        group = [s for s in live if s["category"] == cat]
        if len(group) >= 2:
            overlap.append({"category": cat, "count": len(group), "per_month_cents": sum(s["per_month_cents"] for s in group),
                            "names": [s["name"] for s in sorted(group, key=lambda s: -s["per_month_cents"])]})

    # the same amount from the same merchant twice on one day
    seen: dict[tuple, list[dict]] = defaultdict(list)
    for t in txns:
        if t["kind"] == "spend" and t["amount_cents"] < -500 and t["category"] not in ("Dining", "Groceries", "Gas & Auto", "Rideshare & Transit"):
            seen[(t["merchant_key"], t["date"], t["amount_cents"])].append(t)
    doubles = [{"name": v[0]["merchant"], "merchant_key": k[0], "date": k[1], "amount_cents": -k[2], "times": len(v),
                "accounts": sorted({t["account_id"] for t in v})} for k, v in seen.items() if len(v) > 1]

    small = [s for s in live if s["group"] == "Subscriptions" and s["per_month_cents"] < 1500]
    return {
        "fees": fee_list,
        "fees_total_cents": sum(f["total_cents"] for f in fee_list),
        "price_increases": [s["key"] for s in live if s["price_change"] and s["price_change"]["to_cents"] > s["price_change"]["from_cents"]],
        "two_accounts": [s["key"] for s in live if s["on_two_accounts"]],
        "overlap": overlap,
        "double_charges": sorted(doubles, key=lambda d: d["date"], reverse=True),
        "small": {"keys": [s["key"] for s in small], "per_year_cents": sum(s["per_year_cents"] for s in small)},
        "possible": [s["key"] for s in streams if s["possible"]],
        "stopped": [s["key"] for s in streams if s["stopped"]],
    }
