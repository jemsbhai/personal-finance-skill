"""Income sorted the Cashflow Quadrant way (the E-S-B-I square from Robert Kiyosaki's book).

    E  Employee        a paycheck for your time
    S  Self-employed   money you earn by doing the work yourself: freelance, consulting, your own practice
    B  Business owner  money from a business or system that earns without you doing each job
    I  Investor        money your money earns: dividends, interest, gains, rent

E and S are the left side of the square (you work for the money); B and I are the right side (a business or
your money does the work). Which box a source belongs in is a judgment about how that money is made, so it is
the owner's to make. The app only fills in the obvious ones (payroll is E, dividends and interest are I) and
asks about the rest. Answers live in config/income.json. A deposit that isn't income at all, like a friend
paying you back, can be marked "X" so it stops being asked about.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

FILE = "income.json"
QUADRANTS = (
    ("E", "Employee", "A paycheck for your time.", "left"),
    ("S", "Self-employed", "You do the work yourself: freelance, consulting, your own practice.", "left"),
    ("B", "Business owner", "A business or system that earns without you doing each job.", "right"),
    ("I", "Investor", "Your money earns it: dividends, interest, gains, rent.", "right"),
)
CODES = tuple(q[0] for q in QUADRANTS)
NOT_INCOME = "X"
_PAYROLL = re.compile(r"\bPAYROLL\b|\bSALARY\b|DIRECT DEP", re.I)
_INVEST = re.compile(r"DIVIDEND|INTEREST (EARNED|PAYMENT|PAID)|CAPITAL GAIN|\bINT EARNED\b", re.I)


def suggest(description: str) -> str | None:
    """The box nobody would argue with, or None when it's a judgment call."""
    if _PAYROLL.search(description or ""):
        return "E"
    if _INVEST.search(description or ""):
        return "I"
    return None


def load(config_dir: Path | None, warnings: list[str] | None = None) -> dict[str, str]:
    from .config import load_json
    if not config_dir:
        return {}
    raw = load_json(Path(config_dir) / FILE, {}, warnings=warnings).get("sources") or {}
    return {str(k): v for k, v in raw.items() if v in CODES or v == NOT_INCOME}


def save(config_dir: Path, key: str, quadrant: str | None, known: set[str]) -> dict[str, str]:
    """Put one income source in a box ("E", "S", "B", "I"), mark it not income ("X"), or clear it (None)."""
    from .config import with_saved_notes
    if key not in known:
        raise ValueError("unknown income source")
    if quadrant is not None and quadrant not in CODES and quadrant != NOT_INCOME:
        raise ValueError("pick E, S, B, I or X")
    path = Path(config_dir) / FILE
    current = load(config_dir)
    if quadrant is None:
        current.pop(key, None)
    else:
        current[key] = quadrant
    out = {"_help": "Which Cashflow Quadrant box each income source belongs in: E employee, S self-employed, B business owner, "
                    "I investor, X not income. The Budget tab edits this file. Keys are the payer and the account it lands in.",
           "sources": dict(sorted(current.items()))}
    tmp = path.with_name(FILE + ".tmp")
    tmp.write_text(json.dumps(with_saved_notes(path, out), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return out["sources"]


def source_key(t: dict) -> str:
    return f"{t['merchant_key']}|{t['account_id']}"


def build(txns: list[dict], assigned: dict[str, str], today: date, months: int = 12) -> dict:
    """Every income source of the last `months` months, in its box. Sources nobody has sorted yet are listed apart
    and counted in no box, so the shares only ever describe money that has been placed."""
    since = (today - timedelta(days=round(months * 30.44))).isoformat()
    groups: dict[str, dict] = {}
    for t in txns:
        if t["kind"] != "income" or t["amount_cents"] <= 0 or t["date"] < since:
            continue
        key = source_key(t)
        g = groups.setdefault(key, {"key": key, "name": t["merchant"] or t["description"][:40], "account_id": t["account_id"],
                                    "total_cents": 0, "count": 0, "first": t["date"], "last": t["date"], "hint": None})
        g["total_cents"] += t["amount_cents"]
        g["count"] += 1
        g["first"], g["last"] = min(g["first"], t["date"]), max(g["last"], t["date"])
        g["hint"] = g["hint"] or suggest(t["description"])
    boxes: dict[str, list[dict]] = defaultdict(list)
    for g in groups.values():
        chosen = assigned.get(g["key"])
        g["quadrant"] = chosen or g.pop("hint")
        g["suggested"] = not chosen and g["quadrant"] is not None       # filled in by the app, not by the owner
        g.pop("hint", None)
        boxes[g["quadrant"] or "?"].append(g)
    for rows in boxes.values():
        rows.sort(key=lambda g: -g["total_cents"])
    placed = sum(g["total_cents"] for c in CODES for g in boxes[c])
    quadrants = []
    for code, name, blurb, side in QUADRANTS:
        total = sum(g["total_cents"] for g in boxes[code])
        quadrants.append({"code": code, "name": name, "blurb": blurb, "side": side, "total_cents": total,
                          "per_month_cents": round(total / months), "share": round(total / placed, 4) if placed else 0,
                          "sources": boxes[code]})
    left = sum(q["total_cents"] for q in quadrants if q["side"] == "left")
    return {"months": months, "from": since, "to": today.isoformat(), "quadrants": quadrants,
            "unsorted": boxes["?"], "not_income": boxes[NOT_INCOME],
            "placed_cents": placed, "unsorted_cents": sum(g["total_cents"] for g in boxes["?"]),
            "left_cents": left, "right_cents": placed - left,
            "left_share": round(left / placed, 4) if placed else 0, "right_share": round((placed - left) / placed, 4) if placed else 0,
            "keys": sorted(groups)}
