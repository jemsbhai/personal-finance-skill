"""Bank sync through SimpleFIN Bridge (https://bridge.simplefin.org): read-only balances and transactions.

How it works
  1. You link your banks on SimpleFIN's site and create a one-time "setup token".
  2. connect() trades that token for an "access URL" and protects it in data/simplefin_access.
  3. sync() asks SimpleFIN for recent transactions and balances and files them into the same database
     the CSV imports use, skipping anything a CSV already brought in.

Rules this client follows (from SimpleFIN's protocol and developer guide):
  - HTTPS only, certificates verified, and only simplefin.org hosts.
  - The access URL is a secret: it is never printed, logged or put in an error message.
  - At most a few requests a day (SimpleFIN expects 24 or fewer); each request covers 90 days at most.
  - Messages SimpleFIN returns are shown to you.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import db
from .importer import MATCH_DAYS, recategorize, remember_corrected_csv_identity, take_match
from .parsers import _fidelity_kind, mcc_category

ACCESS_FILE = "simplefin_access"            # data/: POSIX mode 0600 or Windows user-scoped DPAPI encryption
SNAPSHOT_FILE = "simplefin_accounts.json"   # data/: accounts and messages from the last fetch (no secrets)
MAP_FILE = "simplefin_map.json"             # config/: which SimpleFIN account is which of yours
SYNC_DAYS = 40                               # SimpleFIN recommends 45 days or fewer per request
MAX_SYNC_DAYS = 86                           # and refuses more than 90; used only to catch up after a long gap
MIN_GAP = timedelta(minutes=30)             # between two automatic syncs
FORCED_GAP = timedelta(minutes=10)          # between two "Sync now" clicks
DAILY_CAP = 12                              # requests a day; SimpleFIN expects 24 or fewer
AUTO_AFTER = timedelta(hours=6)             # the dashboard syncs by itself when the last sync is older than this
BRIDGE_URL = "https://bridge.simplefin.org/"
USER_AGENT = "simplefin-client/1.0"


class SimpleFinError(Exception):
    """A problem worth showing to the person. The message never contains the access URL."""


# ------------------------------------------------------------------ HTTP

def _checked(url: str) -> urllib.parse.SplitResult:
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (host == "simplefin.org" or host.endswith(".simplefin.org")):
        raise SimpleFinError("That doesn't look like a SimpleFIN address (it must be an https://…simplefin.org link).")
    return parts


class _SameSiteRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https simplefin.org hosts, so the login header never goes anywhere else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _checked(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req: urllib.request.Request, timeout: int = 90) -> bytes:
    req.add_header("User-Agent", USER_AGENT)   # SimpleFIN's front door turns away Python's default one
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ssl.create_default_context()), _SameSiteRedirects())
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(20_000_000)
    except urllib.error.HTTPError as e:
        raise SimpleFinError(_http_message(e.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SimpleFinError("Couldn't reach SimpleFIN. Check your internet connection and try again.") from None


def _http_message(code: int) -> str:
    if code == 402:
        return "SimpleFIN says payment is required. Check your subscription at bridge.simplefin.org."
    if code == 403:
        return ("SimpleFIN refused the connection. Access may have been turned off. "
                "Create a new setup token at bridge.simplefin.org and connect again.")
    return f"SimpleFIN returned an error (code {code}). Try again later."


def claim(setup_token: str) -> str:
    """Trade a one-time setup token for the access URL."""
    token = "".join((setup_token or "").split())
    if not token:
        raise SimpleFinError("Paste the setup token from SimpleFIN first.")
    try:
        claim_url = base64.b64decode(token + "=" * (-len(token) % 4)).decode("ascii")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise SimpleFinError("That isn't a SimpleFIN setup token. Copy the whole token from SimpleFIN and try again.") from None
    _checked(claim_url)
    req = urllib.request.Request(claim_url, data=b"", method="POST", headers={"Content-Length": "0"})
    try:
        body = _open(req, timeout=60).decode("utf-8", "replace").strip()
    except SimpleFinError as e:
        if "refused" in str(e):
            raise SimpleFinError("SimpleFIN says this setup token was already used or doesn't exist. If you didn't use it yourself, "
                                 "turn it off in SimpleFIN. Then create a new token and try again.") from None
        raise
    parts = _checked(body)
    if not parts.username or not parts.password:
        raise SimpleFinError("SimpleFIN didn't return a usable connection. Create a new setup token and try again.")
    return body


def fetch(access_url: str, start: date | None = None, end: date | None = None, balances_only: bool = False) -> dict:
    """GET /accounts. `end` is exclusive. Raises SimpleFinError with a message safe to show."""
    parts = _checked(access_url)
    query = [("version", "2")]
    if start:
        query.append(("start-date", str(int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp()))))
    if end:
        query.append(("end-date", str(int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp()))))
    if balances_only:
        query.append(("balances-only", "1"))
    else:
        query.append(("pending", "1"))   # not imported: they tell the forecast what the available balance already counts
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    url = urllib.parse.urlunsplit(("https", host, parts.path.rstrip("/") + "/accounts", urllib.parse.urlencode(query), ""))
    login = f"{urllib.parse.unquote(parts.username or '')}:{urllib.parse.unquote(parts.password or '')}".encode()
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + base64.b64encode(login).decode(), "Accept": "application/json"})
    try:
        return json.loads(_open(req))
    except json.JSONDecodeError:
        raise SimpleFinError("SimpleFIN sent something unexpected. Try again later.") from None


# ------------------------------------------------------------------ local files

def access_path(data_dir: Path) -> Path:
    return Path(data_dir) / ACCESS_FILE


def is_connected(data_dir: Path) -> bool:
    return access_path(data_dir).is_file()


def save_access(data_dir: Path, access_url: str) -> None:
    from .credentials import save_secret
    try:
        save_secret(access_path(data_dir), access_url)
    except OSError:
        raise SimpleFinError("The connection could not be stored securely. Check this account's file permissions and try again.") from None


def load_access(data_dir: Path) -> str | None:
    from .credentials import load_secret
    try:
        return load_secret(access_path(data_dir))
    except OSError:
        raise SimpleFinError("The stored connection could not be unlocked. Connect again using this computer account.") from None


def disconnect(data_dir: Path) -> None:
    for name in (ACCESS_FILE, SNAPSHOT_FILE):
        p = Path(data_dir) / name
        if p.exists():
            p.unlink()


def _read_json(path: Path, default):
    from .config import load_json
    return load_json(path, default)


def _write_json(path: Path, obj) -> None:
    path = Path(path)
    if path.name in ("balances.json", "cards.json", "simplefin_map.json"):
        from .config import with_saved_notes
        obj = with_saved_notes(path, obj)
    os.makedirs(path.parent, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    tmp.replace(path)


def load_map(config_dir: Path) -> dict:
    return _read_json(Path(config_dir) / MAP_FILE, {}).get("accounts", {})


def save_map(config_dir: Path, mapping: dict) -> None:
    _write_json(Path(config_dir) / MAP_FILE, {
        "_help": "Which SimpleFIN account is which of yours. 'account' is an id from accounts.json, or 'skip'. "
                 "The dashboard edits this file; the *_sign values are worked out during sync.",
        "accounts": mapping})


# ------------------------------------------------------------------ reading SimpleFIN's answer

def _clean(text, limit: int = 300) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()[:limit]


def _cents(text) -> int | None:
    try:
        value = Decimal(str(text))
        return int((value * 100).to_integral_value()) if value.is_finite() else None
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def _utc_date(ts) -> date | None:
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).date() if ts > 0 else None


def _local_time(ts) -> str | None:
    """A timestamp as local time, never later than now (a balance can't be from the future)."""
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    return min(datetime.fromtimestamp(ts), datetime.now()).replace(microsecond=0).isoformat()


def normalize(payload: dict) -> tuple[list[dict], list[dict]]:
    """Flatten protocol v1 and v2 answers into (accounts, messages)."""
    conns = {c.get("conn_id"): c for c in payload.get("connections") or [] if isinstance(c, dict)}
    accounts = []
    for a in payload.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        conn = conns.get(a.get("conn_id"), {})
        org = a.get("org") if isinstance(a.get("org"), dict) else {}
        txns, pending = [], []
        for t in a.get("transactions") or []:
            d = _utc_date(t.get("transacted_at")) or _utc_date(t.get("posted"))
            cents = _cents(t.get("amount"))
            if t.get("pending"):
                if cents:   # never imported (they come back later as posted rows), only kept to explain the available balance
                    pending.append({"date": d.isoformat() if d else None, "amount_cents": cents,
                                    "description": _clean(t.get("description") or t.get("payee") or t.get("memo"), 120)})
                continue
            if not d or cents is None or not t.get("id"):
                continue
            desc = _clean(t.get("description") or t.get("payee") or t.get("memo") or "(no description)", 200)
            payee = _clean(t.get("payee"), 120)
            txns.append({"id": str(t["id"]), "date": d.isoformat(), "amount_cents": cents, "description": desc,
                         "payee": payee if payee and payee.lower() != desc.lower() else None,
                         "category": mcc_category(t.get("mcc"))})
        accounts.append({
            "id": str(a["id"]),
            "source_identity": "sf:" + json.dumps(
                ["v2", str(a["conn_id"]), str(a["id"])] if a.get("conn_id") else
                ["v1", str(org.get("domain") or org.get("sfin-url") or org.get("id") or org.get("name") or "legacy"), str(a["id"])],
                separators=(",", ":")),
            "org": _clean(org.get("name") or conn.get("org_name") or conn.get("name") or org.get("domain") or conn.get("org_url"), 80),
            "name": _clean(a.get("name"), 120),
            "currency": _clean(a.get("currency"), 12),
            "balance_cents": _cents(a.get("balance")),
            "available_cents": _cents(a.get("available-balance")),
            "balance_date": _local_time(a.get("balance-date")),
            "transactions": txns,
            "pending": pending,
        })
    counts = Counter(a["id"] for a in accounts)
    for a in accounts:
        a["id_is_unique"] = counts[a["id"]] == 1
    messages = [{"code": _clean(e.get("code"), 40), "msg": _clean(e.get("msg"))}
                for e in payload.get("errlist") or [] if isinstance(e, dict) and e.get("msg")]
    if not messages:
        messages = [{"code": "", "msg": _clean(e)} for e in payload.get("errors") or [] if e]
    seen, unique = set(), []
    for m in messages:
        if m["msg"] and m["msg"] not in seen:
            seen.add(m["msg"])
            unique.append(m)
    return accounts, unique


def _identity(account: dict) -> str:
    return account.get("source_identity") or account["id"]


def _choice_id(account: dict) -> str:
    # Keep old, human-facing ids where unambiguous; collisions need scoped ids.
    return account["id"] if account.get("id_is_unique", True) else _identity(account)


def _prepare_mapping(mapping: dict, accounts: list[dict], guesses: dict) -> None:
    """Upgrade old account-id keys only when the provider scope is unambiguous."""
    for account in accounts:
        identity, old_id = _identity(account), account["id"]
        if identity != old_id and old_id in mapping:
            old = mapping.pop(old_id)
            if account.get("id_is_unique", True):
                mapping.setdefault(identity, old)
            # With an old ambiguous id, both connections must be matched afresh.
        entry = mapping.setdefault(identity, {"account": None, "suggested": guesses.get(_choice_id(account), "skip")})
        entry.update(source_id=old_id, source_identity=identity)


def _check_currency(account: dict) -> None:
    currency = account.get("currency", "USD")
    if currency != "USD":
        raise SimpleFinError(f"{account.get('name') or 'An account'} uses {currency or 'an unspecified currency'}. "
                             "Only USD accounts are supported; choose Don't import for this account.")


# ------------------------------------------------------------------ matching SimpleFIN accounts to yours

_ORG_WORDS = {"wells": "wells fargo", "capital": "capital one", "bank of america": "bank of america", "bofa": "bank of america",
              "pnc": "pnc", "apple": "apple", "goldman": "apple", "fidelity": "fidelity", "netbenefits": "fidelity",
              "synchrony": "synchrony", "amazon": "synchrony"}
_TYPE_WORDS = {"bank": ("checking", "savings", "way2save"), "credit": ("card", "credit", "visa", "mastercard", "platinum", "cash rewards",
                                                                        "quicksilver", "venture", "spark"),
               "brokerage": ("brokerage", "individual", "tod")}


def _org_key(text: str) -> str | None:
    low = text.lower()
    return next((v for k, v in _ORG_WORDS.items() if k in low), None)


def suggest(sf_accounts: list[dict], my_accounts: list[dict], skip_last4: tuple[str, ...] = ()) -> dict[str, str]:
    """Best guess for each SimpleFIN account: one of your account ids, or 'skip'. A guess needs the last 4 digits,
    or the same institution when that institution has just one candidate on each side."""
    out: dict[str, str] = {}
    by_org_sf: dict[str, list[dict]] = defaultdict(list)
    for a in sf_accounts:
        by_org_sf[_org_key(a["org"] + " " + a["name"]) or ""].append(a)
    scored = []
    for order, a in enumerate(sf_accounts):
        choice_id = _choice_id(a)
        out[choice_id] = "skip"
        text = f"{a['name']} {a['id']}"
        digits = set(re.findall(r"(?<!\d)\d{4}(?!\d)", text)) | {m[-4:] for m in re.findall(r"\d{5,}", text)}
        if digits & set(skip_last4):
            continue
        org = _org_key(a["org"] + " " + a["name"])
        for mine in my_accounts:
            score = 0
            if digits & set(mine.get("last4") or []):
                score += 3
            mine_org = _org_key(f"{mine.get('institution', '')} {mine.get('name', '')}")
            if org and mine_org == org:
                score += 2
                same_org_mine = [m for m in my_accounts if _org_key(f"{m.get('institution', '')} {m.get('name', '')}") == org]
                if len(same_org_mine) == 1 and len(by_org_sf.get(org, [])) == 1:
                    score += 1  # the only account at that institution on both sides
            if any(w in a["name"].lower() for w in _TYPE_WORDS.get(mine.get("type", ""), ())):
                score += 1
            if score >= 3:
                scored.append((-score, order, choice_id, mine["id"]))
    used: set[str] = set()
    for _, _, sf_id, mine_id in sorted(scored):   # best match first, so the right last 4 digits beat a look-alike listed earlier
        if out[sf_id] == "skip" and mine_id not in used:
            out[sf_id] = mine_id
            used.add(mine_id)
    return out


# ------------------------------------------------------------------ sync

def _csv_rows(conn, account_id: str, start: str, end: str, *, unclaimed: bool = False) -> dict[int, list[dict]]:
    """Dates of transactions that did not come from SimpleFIN, by amount."""
    rows: dict[int, list[dict]] = defaultdict(list)
    sql = ("SELECT id, date, amount_cents, description, merchant_hint FROM transactions t "
           "WHERE account_id = ? AND date BETWEEN ? AND ? "
           "AND (source_file IS NULL OR source_file NOT LIKE 'simplefin:%')")
    if unclaimed:
        sql += " AND NOT EXISTS (SELECT 1 FROM transaction_sources s WHERE s.transaction_id = t.id AND s.source_type = 'simplefin')"
    for r in conn.execute(sql, (account_id, start, end)):
        rows[r["amount_cents"]].append(dict(r))
    return rows


def split_new(txns: list[dict], existing: dict[int, list[dict]], sign: int = 1) -> tuple[list[dict], int]:
    """Pair each SimpleFIN row with at most one existing row (same amount, within MATCH_DAYS).
    Returns (rows with no partner, how many were paired)."""
    pool = {amt: list(ds) for amt, ds in existing.items()}
    fresh, paired = [], 0
    for t in sorted(txns, key=lambda t: t["date"]):
        if take_match(pool, t["amount_cents"] * sign, date.fromisoformat(t["date"]), t["description"], t.get("payee")):
            paired += 1
        else:
            fresh.append(t)
    return fresh, paired


def _amount_sign(txns: list[dict], existing: dict[int, list[dict]]) -> int | None:
    """SimpleFIN says deposits are positive. Check against rows already here; None when there is too little overlap."""
    as_is = split_new(txns, existing, 1)[1]
    flipped = split_new(txns, existing, -1)[1]
    if max(as_is, flipped) < 3 or as_is == flipped:
        return None
    return 1 if as_is > flipped else -1


def _remap_history(conn, identity: str, target: str) -> None:
    """Move all bank-source history, including rows outside the current fetch window.

    A row shared with a CSV is split instead: correcting a bank match must not
    steal an independently imported transaction from the old account.
    """
    rows = conn.execute("SELECT s.source_uid, t.id FROM transaction_sources s JOIN transactions t ON t.id = s.transaction_id "
                        "WHERE s.source_type = 'simplefin' AND s.account_identity = ? AND t.account_id != ?",
                        (identity, target)).fetchall()
    for row in rows:
        linked = conn.execute("SELECT DISTINCT t.id FROM source_matches m "
                              "JOIN transaction_sources csv ON csv.source_uid = m.csv_source_uid "
                              "JOIN transactions t ON t.id = csv.transaction_id "
                              "WHERE m.bank_source_uid = ? AND t.account_id = ?",
                              (row["source_uid"], target)).fetchall()
        if len(linked) == 1:
            original_id = linked[0]["id"]
            conn.execute("UPDATE transaction_sources SET transaction_id = ? WHERE source_uid = ?", (original_id, row["source_uid"]))
            # The latest bank amount/date are authoritative even if the bank's
            # current fetch no longer includes this older transaction.
            conn.execute("UPDATE transactions SET (date, amount_cents) = "
                         "(SELECT date, amount_cents FROM transactions WHERE id = ?) WHERE id = ?",
                         (row["id"], original_id))
            remember_corrected_csv_identity(conn, original_id)
            conn.execute("DELETE FROM transactions WHERE id = ? AND NOT EXISTS "
                         "(SELECT 1 FROM transaction_sources WHERE transaction_id = ?)", (row["id"], row["id"]))
            continue
        shared = conn.execute("SELECT 1 FROM transaction_sources WHERE transaction_id = ? AND source_type = 'csv'",
                              (row["id"],)).fetchone()
        if shared:
            fields = "date, description, merchant, merchant_key, amount_cents, bank_category, bank_type, merchant_hint, hint_kind, category, kind"
            uid = hashlib.sha256(f"remap|{row['source_uid']}|{target}".encode()).hexdigest()
            cur = conn.execute(f"INSERT INTO transactions(uid, account_id, {fields}, source_file) "
                               f"SELECT ?, ?, {fields}, ? FROM transactions WHERE id = ?",
                               (uid, target, "simplefin:remapped account", row["id"]))
            conn.execute("UPDATE transaction_sources SET transaction_id = ? WHERE source_uid = ?", (cur.lastrowid, row["source_uid"]))
            conn.execute("UPDATE transactions SET source_file = 'csv:retained after account remap' WHERE id = ?", (row["id"],))
        else:
            conn.execute("UPDATE transactions SET account_id = ? WHERE id = ?", (target, row["id"]))


def import_account(conn, my_id: str, acct: dict, entry: dict, today: date | None = None, account_type: str = "bank") -> dict:
    _check_currency(acct)
    identity = _identity(acct)
    _remap_history(conn, identity, my_id)
    latest = ((today or date.today()) + timedelta(days=1)).isoformat()
    txns = [t for t in acct["transactions"] if t["date"] <= latest]   # nothing dated in the future
    if not txns:
        return {"added": 0, "already_here": 0}
    lo = (date.fromisoformat(min(t["date"] for t in txns)) - timedelta(days=MATCH_DAYS)).isoformat()
    hi = (date.fromisoformat(max(t["date"] for t in txns)) + timedelta(days=MATCH_DAYS)).isoformat()
    existing = _csv_rows(conn, my_id, lo, hi)
    if entry.get("amount_sign") not in (1, -1):
        found = _amount_sign(txns, existing)
        if found:
            entry["amount_sign"] = found
    sign = entry.get("amount_sign") or 1
    pool = _csv_rows(conn, my_id, lo, hi, unclaimed=True)
    paired = 0
    added = 0
    source = f"simplefin:{acct['org']} {acct['name']}".strip()[:120]
    for t in sorted(txns, key=lambda row: row["date"]):
        uid = hashlib.sha256(json.dumps(["simplefin", identity, t["id"]], separators=(",", ":")).encode()).hexdigest()
        source_uid = "sfin:" + uid
        stored = conn.execute("SELECT t.id, t.source_file FROM transaction_sources s JOIN transactions t ON t.id = s.transaction_id "
                              "WHERE s.source_uid = ?", (source_uid,)).fetchone()
        if not stored and acct.get("id_is_unique", True):
            legacy_uid = hashlib.sha1(f"sfin|{acct['id']}|{t['id']}".encode()).hexdigest()
            stored = conn.execute("SELECT t.id, t.source_file FROM transactions t WHERE t.uid = ? "
                                  "AND NOT EXISTS (SELECT 1 FROM transaction_sources s WHERE s.transaction_id = t.id AND s.source_type = 'simplefin')",
                                  (legacy_uid,)).fetchone()
            if stored:
                conn.execute("INSERT INTO transaction_sources VALUES(?, ?, 'simplefin', ?)", (source_uid, stored["id"], identity))
                conn.execute("UPDATE transactions SET account_id = ? WHERE id = ?", (my_id, stored["id"]))
        if stored:
            # Keep a CSV's useful description, but never ignore the provider's
            # corrected date or amount merely because the row began in a CSV.
            conn.execute("UPDATE transactions SET date = ?, amount_cents = ? WHERE id = ?",
                         (t["date"], t["amount_cents"] * sign, stored["id"]))
            if (stored["source_file"] or "").startswith("simplefin:"):
                conn.execute("UPDATE transactions SET date = ?, description = ?, amount_cents = ?, merchant_hint = ?, bank_category = ? WHERE id = ?",
                             (t["date"], t["description"], t["amount_cents"] * sign, t.get("payee"), t.get("category"), stored["id"]))
            remember_corrected_csv_identity(conn, stored["id"])
            paired += 1
            continue
        matched = take_match(pool, t["amount_cents"] * sign, date.fromisoformat(t["date"]), t["description"], t.get("payee"), account_type)
        if matched:
            conn.execute("INSERT INTO transaction_sources VALUES(?, ?, 'simplefin', ?)", (source_uid, matched["id"], identity))
            conn.execute("INSERT OR IGNORE INTO source_matches(bank_source_uid, csv_source_uid) "
                         "SELECT ?, source_uid FROM transaction_sources WHERE transaction_id = ? AND source_type = 'csv'",
                         (source_uid, matched["id"]))
            paired += 1
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO transactions(uid, account_id, date, description, merchant, merchant_key, amount_cents, "
            "bank_category, bank_type, merchant_hint, hint_kind, category, kind, source_file) "
            "VALUES(?, ?, ?, ?, '', '', ?, ?, NULL, ?, ?, 'Other', 'spend', ?)",
            (uid, my_id, t["date"], t["description"], t["amount_cents"] * sign, t.get("category"), t.get("payee"),
             # money moving inside an investment account is never everyday spending
             (_fidelity_kind(t["description"], t["amount_cents"] * sign) or "transfer") if account_type == "brokerage" else None,
             source))
        added += cur.rowcount
        conn.execute("INSERT INTO transaction_sources VALUES(?, ?, 'simplefin', ?)", (source_uid, cur.lastrowid, identity))
    return {"added": added, "already_here": paired}


def _invalidate_previous_balances(balances: dict, cards: dict, pairs: list[tuple[dict, dict, dict]]) -> None:
    """A remap invalidates only balances known to belong to that provider account."""
    sources = balances.setdefault("source_by_account", {})
    warnings = balances.setdefault("remap_warnings", {})
    by_card = {card.get("account_id"): card for card in cards.get("cards", [])}
    for sf, mine, entry in pairs:
        previous = entry.pop("previous_account", None)
        if not previous or previous == mine["id"]:
            continue
        identity = _identity(sf)
        origin = sources.get(previous) or {}
        message = (f"{previous}: the saved balance may belong to the bank account that was rematched. "
                   "Confirm a current balance in Settings before relying on account totals.")
        if previous in balances.get("accounts", {}):
            if origin.get("source") == "SimpleFIN" and origin.get("identity") == identity:
                for key in ("accounts", "posted", "invested", "as_of_by_account", "source_by_account"):
                    (balances.get(key) or {}).pop(previous, None)
                balances["pending"] = [row for row in balances.get("pending") or [] if row.get("account_id") != previous]
                warnings.pop(previous, None)
            elif not origin:
                # Legacy balances have no trustworthy account-level provenance.
                # Preserve them, but retain a warning until explicitly confirmed.
                warnings[previous] = message
        card = by_card.get(previous)
        if card and card.get("balance") is not None:
            if card.get("balance_source") == "SimpleFIN" and card.get("balance_identity") == identity:
                card.update(balance=None, as_of=None, balance_as_of_time=None, balance_reconfirmation_required=True)
                card.pop("balance_identity", None)
                warnings[previous] = (f"{previous}: the previous synced card balance belonged to the rematched account and was cleared. "
                                      "This card's balance is unknown; reconnect it correctly or verify its balance before relying on debt totals.")
            elif not card.get("balance_identity") and card.get("balance_source") != "you":
                warnings[previous] = message


def _remap_messages(config_dir: Path) -> list[dict]:
    balances = _read_json(Path(config_dir) / "balances.json", {})
    return [{"code": "account.remap", "msg": message} for message in (balances.get("remap_warnings") or {}).values()]


def _apply_balances(config_dir: Path, pairs: list[tuple[dict, dict, dict]], today: date) -> None:
    """pairs: (SimpleFIN account, your account, map entry). Updates balances.json and cards.json."""
    balances = _read_json(Path(config_dir) / "balances.json", {})
    balances.setdefault("accounts", {})
    cards = _read_json(Path(config_dir) / "cards.json", {"cards": []})
    _invalidate_previous_balances(balances, cards, pairs)
    by_card = {c.get("account_id"): c for c in cards.get("cards", [])}
    previous_time = balances.get("as_of_time") or balances.get("as_of")
    times = balances.setdefault("as_of_by_account", {})
    for account_id in balances.get("accounts", {}):
        times.setdefault(account_id, previous_time)
    posted = dict(balances.get("posted") or {})
    pending = list(balances.get("pending") or [])
    invested = dict(balances.get("invested") or {})
    for sf, mine, entry in pairs:
        raw = sf["balance_cents"]
        if raw is None:
            continue
        identity = _identity(sf) if sf.get("source_identity") or sf.get("id") else entry.get("source_identity")
        balances["remap_warnings"].pop(mine["id"], None)
        if mine.get("type") == "credit":
            card = by_card.get(mine["id"])
            if entry.get("balance_sign") not in (1, -1) and abs(raw) > 5000 and card and (card.get("balance") or 0) > 50:
                entry["balance_sign"] = 1 if raw > 0 else -1   # whichever way makes "owed" positive, as the bank site showed
            owed = raw * entry["balance_sign"] if entry.get("balance_sign") in (1, -1) else abs(raw)
            if card is not None:
                card.update(balance=round(owed / 100, 2),
                            as_of=sf["balance_date"][:10] if sf["balance_date"] else None,
                            balance_as_of_time=sf["balance_date"], balance_source="SimpleFIN")
                card["balance_identity"] = identity
                card.pop("balance_reconfirmation_required", None)
        else:
            use = sf["available_cents"] if mine.get("type") == "bank" and sf["available_cents"] is not None else raw
            balances.setdefault("accounts", {})[mine["id"]] = round(use / 100, 2)
            times[mine["id"]] = sf["balance_date"]
            balances["source_by_account"][mine["id"]] = {"source": "SimpleFIN", "identity": identity}
            if mine.get("type") != "bank":
                # an investment account: the total is what it's worth, "available" is the cash part that isn't invested
                invested[mine["id"]] = {"name": sf["name"], "as_of_time": sf["balance_date"],
                                        "cash": round(sf["available_cents"] / 100, 2) if sf["available_cents"] is not None else None}
            if mine.get("type") == "bank":
                # the available balance already counts money the bank shows as pending (a paycheck a day early,
                # a card purchase not yet posted); the forecast needs to know, so it doesn't count those twice
                posted[mine["id"]] = round(raw / 100, 2)
                sign = entry.get("amount_sign") or 1
                pending = [row for row in pending if row.get("account_id") != mine["id"]]
                pending += [{"account_id": mine["id"], "date": row["date"], "amount_cents": row["amount_cents"] * sign,
                             "description": row["description"]} for row in sf.get("pending") or []]
    bank_ids = {a["id"] for a in my_accounts(config_dir) if a.get("type") == "bank"}
    bank_ids.update(mine["id"] for _, mine, _ in pairs if mine.get("type") == "bank")
    observed = [times.get(k) for k in bank_ids if k in balances.get("accounts", {})]
    oldest = min(observed) if observed and all(observed) else None
    balances["as_of_time"] = oldest if oldest and "T" in oldest else None
    balances["as_of"] = oldest[:10] if oldest else None
    balances["posted"] = posted
    balances["pending"] = pending
    balances["invested"] = invested
    balances["source"] = "SimpleFIN"
    balances.pop("note", None)
    _write_json(Path(config_dir) / "balances.json", balances)
    _write_json(Path(config_dir) / "cards.json", cards)


def my_accounts(config_dir: Path) -> list[dict]:
    return _read_json(Path(config_dir) / "accounts.json", {}).get("accounts", [])


def refresh_accounts(data_dir: Path, config_dir: Path, fetcher=fetch) -> dict:
    """Ask SimpleFIN which accounts exist (no transactions) and remember them for the matching screen."""
    access = load_access(data_dir)
    if not access:
        raise SimpleFinError("Not connected to SimpleFIN yet.")
    accounts, messages = normalize(fetcher(access, None, None, True))
    _save_snapshot(data_dir, accounts, messages)
    mapping = load_map(config_dir)
    guesses = suggest(accounts, my_accounts(config_dir), _skip_digits(config_dir))
    _prepare_mapping(mapping, accounts, guesses)
    save_map(config_dir, mapping)
    return {"accounts": len(accounts), "messages": messages}


def _skip_digits(config_dir: Path) -> tuple[str, ...]:
    return tuple(_read_json(Path(config_dir) / "profile.json", {}).get("never_import_last4", []))


def _save_snapshot(data_dir: Path, accounts: list[dict], messages: list[str]) -> None:
    _write_json(Path(data_dir) / SNAPSHOT_FILE, {
        "fetched_at": db.now_iso(), "messages": messages,
        "accounts": [{k: v for k, v in a.items() if k != "transactions"} | {"transactions": len(a["transactions"])} for a in accounts]})


def sync(conn, data_dir: Path, config_dir: Path, rules_path: Path, *, force: bool = False, auto: bool = False,
         today: date | None = None, fetcher=fetch) -> dict:
    """Pull recent transactions and balances. Safe to call often: it refuses to hit SimpleFIN more than every 30 minutes."""
    access = load_access(data_dir)
    if not access:
        raise SimpleFinError("Not connected to SimpleFIN yet.")
    today = today or date.today()
    now = datetime.now().replace(microsecond=0)
    last = db.get_meta(conn, "simplefin_last_sync")
    rematched = db.get_meta(conn, "simplefin_matches_changed") == "1"
    if last and not rematched:
        age = now - datetime.fromisoformat(last)
        if auto and age < AUTO_AFTER:
            return {"skipped": True, "reason": "Already up to date."}
        if age < MIN_GAP and not (force and age > FORCED_GAP):
            wait = (FORCED_GAP if force else MIN_GAP) - age
            mins = max(1, int(wait.total_seconds() // 60) + 1)
            return {"skipped": True, "reason": f"Synced a few minutes ago. Your banks update about once a day, so try again in {mins} minutes."}
    used_key = f"simplefin_requests_{today.isoformat()}"
    used = int(db.get_meta(conn, used_key) or 0)
    if used >= DAILY_CAP:
        return {"skipped": True, "reason": "That's enough checks for today. SimpleFIN allows about 24 a day, and your banks update about once a day."}
    db.set_meta(conn, used_key, str(used + 1))
    db.set_meta(conn, "simplefin_matches_changed", "0")
    conn.commit()
    days = SYNC_DAYS
    if last and db.get_meta(conn, "simplefin_synced_once"):   # catch up if the last good sync was long ago
        days = min(MAX_SYNC_DAYS, max(SYNC_DAYS, (today - datetime.fromisoformat(last).date()).days + 7))
    start = today - timedelta(days=days)
    accounts, messages = normalize(fetcher(access, start, today + timedelta(days=2), False))
    _save_snapshot(data_dir, accounts, messages)

    mapping = load_map(config_dir)
    mine = {a["id"]: a for a in my_accounts(config_dir)}
    guesses = suggest(accounts, list(mine.values()), _skip_digits(config_dir))
    _prepare_mapping(mapping, accounts, guesses)
    # Validate the whole mapped batch before any ledger or balance changes.
    for a in accounts:
        if mapping[_identity(a)].get("account") in mine:
            _check_currency(a)
    results, pairs, unmatched = [], [], 0
    for a in accounts:
        entry = mapping[_identity(a)]
        target = entry.get("account")
        if target is None:
            unmatched += 1
            continue
        if target == "skip" or target not in mine:
            continue
        conn.execute("INSERT OR IGNORE INTO accounts(id, name, institution, type, folder) VALUES(?, ?, ?, ?, ?)",
                     (target, mine[target]["name"], mine[target].get("institution", ""), mine[target]["type"], mine[target].get("folder")))
        res = import_account(conn, target, a, entry, today, mine[target].get("type", "bank"))
        results.append({"account_id": target, **res})
        pairs.append((a, mine[target], entry))
    save_map(config_dir, mapping)
    if pairs:
        _apply_balances(config_dir, pairs, today)
        save_map(config_dir, mapping)
    recategorize(conn, rules_path)
    db.set_meta(conn, "simplefin_last_sync", now.isoformat())
    if pairs:
        db.set_meta(conn, "simplefin_synced_once", "1")
    messages += _remap_messages(config_dir)
    summary = {"skipped": False, "added": sum(r["added"] for r in results), "already_here": sum(r["already_here"] for r in results),
               "accounts": len(pairs), "unmatched": unmatched, "messages": messages, "at": now.isoformat()}
    db.set_meta(conn, "simplefin_last_result", json.dumps(summary))
    conn.commit()
    return summary


def status(conn, data_dir: Path, config_dir: Path) -> dict:
    """Everything the dashboard needs to draw the bank-connection card. No secrets."""
    connected = is_connected(data_dir)
    snap = _read_json(Path(data_dir) / SNAPSHOT_FILE, {}) if connected else {}
    mapping = load_map(config_dir) if connected else {}
    last = db.get_meta(conn, "simplefin_last_sync")
    result = json.loads(db.get_meta(conn, "simplefin_last_result") or "null")
    accounts = []
    for a in snap.get("accounts", []):
        entry = mapping.get(_identity(a), mapping.get(a["id"], {}))
        accounts.append({"id": _choice_id(a), "org": a["org"], "name": a["name"], "balance_cents": a["balance_cents"],
                         "available_cents": a["available_cents"], "balance_date": a["balance_date"],
                         "account": entry.get("account"), "suggested": entry.get("suggested") or "skip"})
    stale = bool(connected and (not last or datetime.now() - datetime.fromisoformat(last) > AUTO_AFTER))
    return {"connected": connected, "last_sync": last, "stale": stale, "accounts": accounts,
            "needs_matching": sum(1 for a in accounts if a["account"] is None),
            "messages": [m if isinstance(m, dict) else {"code": "", "msg": str(m)} for m in snap.get("messages", [])] + _remap_messages(config_dir),
            "last_result": result, "bridge_url": BRIDGE_URL,
            "choices": [{"id": m["id"], "name": m["name"]} for m in my_accounts(config_dir)]}


def set_matches(config_dir: Path, choices: dict[str, str]) -> None:
    """Save the person's answers from the matching screen: {SimpleFIN account id: your account id or 'skip'}."""
    mapping = load_map(config_dir)
    valid = {m["id"] for m in my_accounts(config_dir)} | {"skip"}
    for sf_id, target in choices.items():
        if target not in valid:
            raise SimpleFinError("That account choice isn't one of yours.")
        key = str(sf_id)
        if key not in mapping:
            matches = [k for k, value in mapping.items() if value.get("source_id") == key]
            if len(matches) > 1:
                raise SimpleFinError("That bank account id belongs to more than one connection. Reload the matching screen.")
            if matches:
                key = matches[0]
        entry = mapping.setdefault(key, {})
        if entry.get("account") != target:
            if entry.get("account") not in (None, "skip") and target != "skip":
                entry.setdefault("previous_account", entry["account"])
            entry.pop("amount_sign", None)
            entry.pop("balance_sign", None)
        entry["account"] = target
    taken = [e["account"] for e in mapping.values() if e.get("account") not in (None, "skip")]
    if len(taken) != len(set(taken)):
        raise SimpleFinError("Two bank accounts are matched to the same account here. Pick a different one for each.")
    save_map(config_dir, mapping)


def connect(data_dir: Path, config_dir: Path, setup_token: str, claimer=claim, fetcher=fetch) -> dict:
    """Claim the setup token, store the access URL and list the accounts."""
    save_access(data_dir, claimer(setup_token))
    return refresh_accounts(data_dir, config_dir, fetcher)
