"""Load CSV exports from inbox/<account folder>/ into the database. Safe to run again and again."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from . import db
from .categorize import classify, load_user_rules, slug
from .parsers import RawTxn, UnknownFormat, is_card_repayment, parse_file


def load_accounts(config_path: str | Path) -> list[dict]:
    return json.loads(Path(config_path).read_text())["accounts"]


def sync_accounts(conn, accounts: list[dict], inbox: Path) -> dict[str, dict]:
    """Register configured accounts, plus any extra folder found in the inbox (treated as a bank account)."""
    by_folder = {a["folder"]: a for a in accounts}
    if inbox.exists():
        for d in sorted(p for p in inbox.iterdir() if p.is_dir() and not p.name.startswith(".")):
            if d.name not in by_folder:
                by_folder[d.name] = {"folder": d.name, "id": slug(d.name), "name": d.name,
                                     "institution": "", "type": "bank"}
    for a in by_folder.values():
        conn.execute(
            "INSERT INTO accounts(id, name, institution, type, folder) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, institution = excluded.institution, "
            "type = excluded.type, folder = excluded.folder",
            (a["id"], a["name"], a.get("institution", ""), a["type"], a["folder"]),
        )
    return by_folder


MATCH_DAYS = 4  # maximum posting-date drift, only with supporting merchant evidence


def _matching_description(description: str) -> str:
    """Discard labeled reference suffixes, not merchant or peer-recipient words."""
    text = " ".join(description.upper().split())
    text = re.sub(r"\s+(?:CONFIRMATION|CONF|REFERENCE|REF|TRACE)(?:\s+(?:NUMBER|NO\.?|ID))?"
                  r"[\s:#=-]+[A-Z0-9-]*\d[A-Z0-9-]*$", "", text)
    return text.strip(" ,;:#()[]-")


def _identity_prefix(left: str, right: str) -> bool:
    """A feed may omit trailing merchant words; partial words are not evidence."""
    if {left, right} & {"unknown", "transfer", "card-payment"}:
        return False
    peers = ("zelle", "venmo", "cash-app", "cashapp", "apple-cash")
    if (left not in peers and right not in peers and
            any(key.startswith(tuple(peer + "-" for peer in peers)) for key in (left, right))):
        return False  # a shorter recipient name may be a different person
    shorter, longer = sorted((left.split("-"), right.split("-")), key=len)
    return (len(shorter) >= 2 or len(shorter[0]) >= 8) and longer[:len(shorter)] == shorter


def _opaque_description(text: str) -> bool:
    words = set(re.findall(r"[A-Z]+", text.upper()))
    generic = {"UNKNOWN", "NO", "DESCRIPTION", "MERCHANT", "POS", "ACH", "CARD", "DEBIT", "CREDIT",
               "PURCHASE", "TRANSACTION", "PAYMENT", "PYMT", "PMT", "WITHDRAWAL", "DEPOSIT", "TRANSFER",
               "ONLINE", "ELECTRONIC", "PENDING", "POSTED", "AUTHORIZED", "AUTH", "ON"}
    return not words.difference(generic)


def take_match(pool: dict[int, list[dict]], amount_cents: int, d: date,
               description: str, merchant_hint: str | None = None, account_type: str = "bank") -> dict | None:
    """Consume one unambiguous cross-source match; an amount alone is not an identity."""
    candidates = pool.get(amount_cents) or []
    def merchant(text, hint):
        hint = hint if hint and not _opaque_description(hint) else None
        return classify(text, amount_cents, "", "bank", merchant_hint=hint)[1]
    description = _matching_description(description)
    key = merchant(description, merchant_hint)
    exact = re.sub(r"\W+", "", description.casefold())
    opaque = _opaque_description(description) and _opaque_description(merchant_hint or "")
    scored = []
    nearby = []
    for row in candidates:
        distance = abs((date.fromisoformat(row["date"]) - d).days)
        if distance > MATCH_DAYS:
            continue
        other_description = _matching_description(row["description"])
        other = re.sub(r"\W+", "", other_description.casefold())
        other_key = merchant(other_description, row.get("merchant_hint"))
        other_opaque = _opaque_description(other_description) and _opaque_description(row.get("merchant_hint") or "")
        hints_conflict = bool(merchant_hint and row.get("merchant_hint") and
                              not _opaque_description(merchant_hint) and not _opaque_description(row["merchant_hint"]) and
                              key != other_key and not _identity_prefix(key, other_key))
        nearby.append((row, other_key, other_opaque, hints_conflict))
        if hints_conflict:
            continue
        # Broad category labels such as Transfer must never equate unrelated payees.
        same_merchant = not (opaque or other_opaque) and key == other_key and key not in {"unknown", "transfer", "card-payment"}
        same_text = not (opaque or other_opaque) and bool(exact) and exact == other
        # Some feeds shorten a payee. Only accept that evidence on the same day.
        shortened = not (opaque or other_opaque) and distance == 0 and _identity_prefix(key, other_key)
        interest = distance == 0 and "interest" in exact and "interest" in other
        # A recognizable institution is stronger evidence than the generic Transfer key.
        transfer = key == other_key == "transfer" and any(
            word in exact and word in other for word in ("fidelity", "schwab", "vanguard", "robinhood"))
        card_payment = (account_type == "credit" and amount_cents > 0 and distance == 0
                        and is_card_repayment(description) and is_card_repayment(other_description))
        if same_text or same_merchant or shortened or interest or transfer or card_payment:
            scored.append(((0 if same_text else 1, distance), row))
    if not scored:
        # Posting dates and shortened feed names can differ. Broaden only when
        # the amount/date window contains exactly one candidate and its visible
        # identity agrees, or one source has no identifying merchant words at all.
        # Two different named merchants must never be paired just by amount.
        if len(nearby) == 1:
            row, other_key, other_opaque, hints_conflict = nearby[0]
            if not hints_conflict and (_identity_prefix(key, other_key) or opaque or other_opaque):
                candidates.remove(row)
                return row
        return None
    best = min(score for score, _ in scored)
    matches = [row for score, row in scored if score == best]
    if len(matches) != 1:
        return None  # keep ambiguous transactions instead of silently deleting one
    candidates.remove(matches[0])
    return matches[0]


def insert_transactions(conn, account_id: str, txns: list[RawTxn], source: str) -> int:
    """Insert rows, skipping ones already stored. Identical rows in one file (two $5 coffees the
    same day) are kept apart by counting them, so re-importing an overlapping export adds nothing.
    Rows that bank sync (SimpleFIN) already brought in are skipped too."""
    seen: Counter = Counter()
    added = 0
    account_type = conn.execute("SELECT type FROM accounts WHERE id = ?", (account_id,)).fetchone()["type"]
    synced: dict[int, list[dict]] = defaultdict(list)
    for r in conn.execute("SELECT id, date, amount_cents, description, merchant_hint FROM transactions t "
                          "WHERE account_id = ? AND source_file LIKE 'simplefin:%' "
                          "AND NOT EXISTS (SELECT 1 FROM transaction_sources s WHERE s.transaction_id = t.id AND s.source_type = 'csv')",
                          (account_id,)):
        synced[r["amount_cents"]].append(dict(r))
    for t in txns:
        base = f"{account_id}|{t.date}|{t.amount_cents}|{' '.join(t.description.upper().split())}"
        seen[base] += 1
        uid = hashlib.sha1(f"{base}|{seen[base]}".encode()).hexdigest()
        source_uid = "csv:" + uid
        if conn.execute("SELECT 1 FROM transaction_sources WHERE source_uid = ?", (source_uid,)).fetchone():
            continue
        old = conn.execute("SELECT id FROM transactions WHERE uid = ?", (uid,)).fetchone()
        if old:
            conn.execute("INSERT OR IGNORE INTO transaction_sources VALUES(?, ?, 'csv', ?)",
                         (source_uid, old["id"], account_id))
            continue
        matched = take_match(synced, t.amount_cents, date.fromisoformat(t.date), t.description, t.merchant_hint, account_type)
        if matched:
            conn.execute("INSERT INTO transaction_sources VALUES(?, ?, 'csv', ?)",
                         (source_uid, matched["id"], account_id))
            conn.execute("INSERT OR IGNORE INTO source_matches(bank_source_uid, csv_source_uid) "
                         "SELECT source_uid, ? FROM transaction_sources WHERE transaction_id = ? AND source_type = 'simplefin'",
                         (source_uid, matched["id"]))
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO transactions(uid, account_id, date, description, merchant, merchant_key, "
            "amount_cents, bank_category, bank_type, merchant_hint, hint_kind, category, kind, source_file) "
            "VALUES(?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, 'Other', 'spend', ?)",
            (uid, account_id, t.date, t.description, t.amount_cents, t.bank_category, t.bank_type,
             t.merchant_hint, t.hint_kind, source),
        )
        added += cur.rowcount
        conn.execute("INSERT INTO transaction_sources VALUES(?, ?, 'csv', ?)",
                     (source_uid, cur.lastrowid, account_id))
    return added


def remember_corrected_csv_identity(conn, transaction_id: int) -> None:
    """A provider correction also changes the fingerprint of a later CSV export.

    Preserve the old CSV alias and add the current exact row identity. Occurrence
    numbers still distinguish an additional identical row in that later export.
    """
    row = conn.execute("SELECT account_id, date, amount_cents, description FROM transactions WHERE id = ?",
                       (transaction_id,)).fetchone()
    if not row or not conn.execute("SELECT 1 FROM transaction_sources WHERE transaction_id = ? AND source_type = 'csv'",
                                   (transaction_id,)).fetchone():
        return
    description = " ".join(row["description"].upper().split())
    peers = [peer["id"] for peer in conn.execute("SELECT id, description FROM transactions "
              "WHERE account_id = ? AND date = ? AND amount_cents = ? ORDER BY id",
              (row["account_id"], row["date"], row["amount_cents"]))
             if " ".join(peer["description"].upper().split()) == description]
    occurrence = peers.index(transaction_id) + 1
    base = f"{row['account_id']}|{row['date']}|{row['amount_cents']}|{description}"
    source_uid = "csv:" + hashlib.sha1(f"{base}|{occurrence}".encode()).hexdigest()
    conn.execute("INSERT OR IGNORE INTO transaction_sources VALUES(?, ?, 'csv', ?)",
                 (source_uid, transaction_id, row["account_id"]))
    owner = conn.execute("SELECT transaction_id FROM transaction_sources WHERE source_uid = ?", (source_uid,)).fetchone()
    if owner["transaction_id"] == transaction_id:
        conn.execute("INSERT OR IGNORE INTO source_matches(bank_source_uid, csv_source_uid) "
                     "SELECT source_uid, ? FROM transaction_sources WHERE transaction_id = ? AND source_type = 'simplefin'",
                     (source_uid, transaction_id))


def recategorize(conn, rules_path: str | Path) -> None:
    """Re-run every rule over every transaction, so rule changes apply to old rows too."""
    rules = load_user_rules(rules_path)
    overrides = {r["merchant_key"]: r["category"] for r in conn.execute("SELECT merchant_key, category FROM merchant_rules")}
    types = {r["id"]: r["type"] for r in conn.execute("SELECT id, type FROM accounts")}
    updates = []
    for r in conn.execute("SELECT id, account_id, description, amount_cents, bank_category, bank_type, "
                          "merchant_hint, hint_kind FROM transactions"):
        merchant, key, category, kind = classify(
            r["description"], r["amount_cents"], r["account_id"], types.get(r["account_id"], "bank"),
            bank_category=r["bank_category"], bank_type=r["bank_type"], merchant_hint=r["merchant_hint"],
            hint_kind=r["hint_kind"], user_rules=rules, overrides=overrides)
        updates.append((merchant, key, category, kind, r["id"]))
    conn.executemany("UPDATE transactions SET merchant = ?, merchant_key = ?, category = ?, kind = ? WHERE id = ?", updates)


def import_inbox(conn, inbox: str | Path, accounts_config: str | Path, rules_path: str | Path) -> list[dict]:
    inbox = Path(inbox)
    by_folder = sync_accounts(conn, load_accounts(accounts_config), inbox)
    report = []
    for folder, acct in by_folder.items():
        d = inbox / folder
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if f.suffix.lower() != ".csv" or f.name.startswith("."):
                continue
            rel = f"{folder}/{f.name}"
            old_digest = hashlib.sha256(f.read_bytes()).hexdigest()
            digest = hashlib.sha256(f"{acct['id']}|{old_digest}".encode()).hexdigest()
            if conn.execute("SELECT 1 FROM imports WHERE file_hash IN (?, ?) AND account_id = ?",
                            (digest, old_digest, acct["id"])).fetchone():
                report.append({"file": rel, "status": "already imported"})
                continue
            try:
                fmt, txns = parse_file(f, acct["type"], amount_sign=acct.get("amount_sign"))
            except UnknownFormat as e:
                report.append({"file": rel, "status": "error", "error": str(e)})
                continue
            added = insert_transactions(conn, acct["id"], txns, rel)
            conn.execute("INSERT INTO imports(file_hash, path, account_id, format, rows, added, imported_at) "
                         "VALUES(?, ?, ?, ?, ?, ?, ?)", (digest, rel, acct["id"], fmt, len(txns), added, db.now_iso()))
            dates = sorted(t.date for t in txns)
            report.append({"file": rel, "status": "imported", "format": fmt, "rows": len(txns), "added": added,
                           "from": dates[0] if dates else None, "to": dates[-1] if dates else None})
    recategorize(conn, rules_path)
    db.set_meta(conn, "last_import", db.now_iso())
    conn.commit()
    return report
