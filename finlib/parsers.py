"""Read bank and card CSV exports into one shape.

Every parser returns RawTxn rows whose amount_cents is negative when money left the
account (a purchase, a bill, a payment out) and positive when money came in (a refund,
a paycheck, or a payment received by a card).
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path


@dataclass
class RawTxn:
    date: str                      # YYYY-MM-DD
    description: str
    amount_cents: int              # negative = money out
    bank_category: str | None = None
    bank_type: str | None = None
    merchant_hint: str | None = None
    hint_kind: str | None = None   # spend | income | transfer | investing, when the format says so
    card_last4: str | None = None


class UnknownFormat(Exception):
    pass


DATE_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%Y/%m/%d", "%m-%d-%Y",
                "%d-%b-%Y", "%b %d, %Y", "%d %b %Y", "%Y%m%d")


def parse_date(text: str | None) -> str | None:
    s = (text or "").strip()
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}[ T]", s):
        s = s[:10]
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_money(text: str | None) -> int | None:
    """'$1,234.56' -> 123456 cents; '(12.00)' and '12.00-' are negative; blank -> None."""
    s = (text or "").strip().replace("$", "").replace(",", "").replace("USD", "").strip()
    if not s or s in ("-", "--"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg, s = True, s[1:-1].strip()
    if s.endswith("-"):
        neg, s = True, s[:-1].strip()
    if s.startswith("+"):
        s = s[1:]
    try:
        value = Decimal(s)
        if not value.is_finite():
            return None
        cents = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return -cents if neg else cents


def read_rows(path: str | Path) -> list[list[str]]:
    raw = Path(path).read_bytes()
    text = None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("latin-1")
    rows = []
    try:
        for row in csv.reader(io.StringIO(text), strict=True):
            cells = [c.strip() for c in row]
            if any(cells):
                rows.append(cells)
    except csv.Error as exc:
        raise UnknownFormat(f"Malformed CSV: {exc}. No rows from this file were imported.") from None
    return rows


def _norm(cell: str) -> str:
    return re.sub(r"\s+", " ", cell.strip().lower())


def _find_header(rows, required: set[str], limit: int = 40):
    for i, row in enumerate(rows[:limit]):
        names = [_norm(c) for c in row]
        if required.issubset(names):
            return i, {name: j for j, name in enumerate(names)}
    return None, None


def _get(row: list[str], col: dict, name: str) -> str:
    j = col.get(name)
    return row[j].strip() if j is not None and j < len(row) else ""


# ---------------------------------------------------------------- known formats

def parse_capital_one(rows):
    # Transaction Date, Posted Date, Card No., Description, Category, Debit, Credit
    i, col = _find_header(rows, {"transaction date", "description", "debit", "credit"})
    if i is None:
        return None
    out = []
    for r in rows[i + 1:]:
        d = parse_date(_get(r, col, "transaction date")) or parse_date(_get(r, col, "posted date"))
        if not d:
            continue
        debit = abs(parse_money(_get(r, col, "debit")) or 0)
        credit = abs(parse_money(_get(r, col, "credit")) or 0)
        out.append(RawTxn(d, _get(r, col, "description"), credit - debit,
                          bank_category=_get(r, col, "category") or None,
                          card_last4=_get(r, col, "card no.") or None))
    return out


def parse_apple_card(rows):
    # Transaction Date, Clearing Date, Description, Merchant, Category, Type, Amount (USD), Purchased By
    i, col = _find_header(rows, {"transaction date", "description", "merchant", "type", "amount (usd)"})
    if i is None:
        return None
    out = []
    for r in rows[i + 1:]:
        d = parse_date(_get(r, col, "transaction date")) or parse_date(_get(r, col, "clearing date"))
        amount = parse_money(_get(r, col, "amount (usd)"))
        if not d or amount is None:
            continue
        kind = _get(r, col, "type")
        out.append(RawTxn(d, _get(r, col, "description"), -amount,   # Apple lists purchases as positive
                          bank_category=_get(r, col, "category") or None,
                          bank_type=kind or None,
                          merchant_hint=_get(r, col, "merchant") or None,
                          hint_kind="transfer" if kind.lower() == "payment" else None))
    return out


def parse_bofa_card(rows):
    # Posted Date, Reference Number, Payee, Address, Amount  (purchases negative)
    i, col = _find_header(rows, {"posted date", "payee", "amount"})
    if i is None:
        return None
    out = []
    for r in rows[i + 1:]:
        d = parse_date(_get(r, col, "posted date"))
        amount = parse_money(_get(r, col, "amount"))
        if not d or amount is None:
            continue
        out.append(RawTxn(d, _get(r, col, "payee"), amount))
    return out


# Card networks' merchant category codes -> our categories (used when no merchant rule matches).
_MCC_RANGES = (
    ((3000, 3299), "Travel"), ((3351, 3441), "Travel"), ((3501, 3999), "Travel"),
    ((5811, 5814), "Dining"), ((8011, 8099), "Health"), ((9211, 9402), "Taxes & Government"),
)
_MCC = {
    **{c: "Groceries" for c in (5411, 5422, 5441, 5451, 5462, 5499)},
    **{c: "Gas & Auto" for c in (5541, 5542, 5983, 7523, 4784, 7538, 7542, 5531, 5532, 5533)},
    **{c: "Rideshare & Transit" for c in (4111, 4112, 4121, 4131)},
    **{c: "Travel" for c in (4511, 4722, 7011, 7512)},
    **{c: "Phone" for c in (4812, 4814)},
    4899: "Streaming & Media", 5815: "Streaming & Media", 4900: "Utilities",
    **{c: "Apps & Software" for c in (4816, 5734, 5817, 5818, 7372)},
    7997: "Memberships", 7995: "Betting", 5816: "Entertainment",
    **{c: "Entertainment" for c in (7832, 7922, 7929, 7941, 7996, 7998, 7999)},
    5912: "Health", 6300: "Insurance", 5960: "Insurance",
    **{c: "Personal Care" for c in (7230, 7298)},
    **{c: "Home" for c in (5200, 5211, 5251, 5712, 5713, 5714, 5719, 5722)},
    **{c: "Cash & ATM" for c in (6010, 6011)},
    **{c: "Shopping" for c in (5300, 5310, 5311, 5331, 5399, 5611, 5621, 5631, 5641, 5651, 5655, 5661, 5691,
                               5699, 5732, 5942, 5944, 5945, 5947, 5948, 5949, 5964, 5970, 5992, 5993, 5995, 5999)},
}


def mcc_category(code: str) -> str | None:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return None
    if c in _MCC:
        return _MCC[c]
    return next((cat for (lo, hi), cat in _MCC_RANGES if lo <= c <= hi), None)


def parse_bofa_business(rows):
    # Bank of America small-business card: summary lines, then
    # CardHolder Name, Account/Card Number - last 4 digits, Posting Date, Trans. Date, Reference ID,
    # Description, Amount, MCC, Merchant Category, Transaction Type (D/C), Expense Category
    i, col = _find_header(rows, {"cardholder name", "trans. date", "description", "amount", "transaction type"})
    if i is None:
        return None
    out = []
    for r in rows[i + 1:]:
        d = parse_date(_get(r, col, "trans. date")) or parse_date(_get(r, col, "posting date"))
        amount = parse_money(_get(r, col, "amount"))
        if not d or amount is None:
            continue
        kind = _get(r, col, "transaction type").upper()
        amount = -abs(amount) if kind == "D" else abs(amount) if kind == "C" else amount
        desc = _get(r, col, "description")
        out.append(RawTxn(d, desc, amount,
                          bank_category=mcc_category(_get(r, col, "mcc")) or _get(r, col, "merchant category") or None,
                          card_last4=_get(r, col, "account/card number - last 4 digits") or None,
                          hint_kind="transfer" if kind == "C" and PAYMENT_WORDS.search(desc) else None))
    return out


def _fidelity_kind(action: str, amount: int) -> str | None:
    a = action.upper()
    if re.search(r"YOU BOUGHT|YOU SOLD|REINVEST|PURCHASE INTO CORE|REDEMPTION FROM CORE|EXCHANGED|SHORT SALE", a):
        return "investing"
    if re.search(r"DIRECT DEPOSIT|DIVIDEND|INTEREST EARNED|CAP GAIN|CAPITAL GAIN", a) and amount > 0:
        return "income"
    if re.search(r"TRANSFER|EFT|ELECTRONIC FUNDS|JOURNAL|CONTRIBUTION|DISTRIBUTION|MONEYLINE|WIRE", a):
        return "transfer"
    return None


def parse_fidelity(rows):
    # Run Date, [Account,] Action, Symbol, Description, Type, ..., Amount ($), ..., Settlement Date
    i, col = _find_header(rows, {"run date", "action"})
    if i is None:
        return None
    amount_name = next((n for n in ("amount ($)", "amount", "amount (usd)") if n in col), None)
    if amount_name is None:
        return None
    out = []
    for r in rows[i + 1:]:
        d = parse_date(_get(r, col, "run date"))
        amount = parse_money(_get(r, col, amount_name))
        if not d or not amount:
            continue
        action = _get(r, col, "action")
        desc = _get(r, col, "description")
        text = action if action else desc
        out.append(RawTxn(d, text, amount, bank_type=_get(r, col, "type") or None,
                          hint_kind=_fidelity_kind(action, amount)))
    return out


def parse_wells_fargo(rows):
    # No header: "Date","Amount","*","","Description"  (debits negative)
    if not rows:
        return None
    first = rows[0]
    if len(first) < 5 or not parse_date(first[0]) or parse_money(first[1]) is None or first[2] not in ("*", ""):
        return None
    out = []
    for r in rows:
        if len(r) < 5:
            continue
        d = parse_date(r[0])
        amount = parse_money(r[1])
        if not d or amount is None:
            continue
        out.append(RawTxn(d, r[4], amount))
    return out


def parse_pnc(rows):
    # Older PNC layout, no header: first row = account, start, end, opening balance, closing balance;
    # then: date, amount, description, memo, reference, DEBIT|CREDIT
    if not rows or len(rows[0]) < 5 or not (parse_date(rows[0][1]) and parse_date(rows[0][2])):
        return None
    out = []
    for r in rows[1:]:
        if len(r) < 3:
            continue
        d = parse_date(r[0])
        amount = parse_money(r[1])
        if not d or amount is None:
            continue
        kind = r[5].strip().upper() if len(r) > 5 else ""
        if kind == "DEBIT":
            amount = -abs(amount)
        elif kind == "CREDIT":
            amount = abs(amount)
        out.append(RawTxn(d, r[2], amount))
    return out


# ---------------------------------------------------------------- fallback

DATE_HEADERS = ("transaction date", "trans. date", "trans date", "date", "posted date",
                "posting date", "post date", "effective date")
DESC_HEADERS = ("description", "transaction description", "merchant name", "payee", "merchant",
                "name", "details", "transaction", "memo")
AMOUNT_HEADERS = ("amount", "transaction amount", "amount ($)", "amount (usd)", "net amount")
DEBIT_HEADERS = ("debit", "debits", "withdrawal", "withdrawals", "withdrawal amount", "debit amount",
                 "money out", "charges", "amount debit")
CREDIT_HEADERS = ("credit", "credits", "deposit", "deposits", "deposit amount", "credit amount",
                  "money in", "payments", "amount credit")


def _first(names: list[str], candidates) -> int | None:
    for c in candidates:
        if c in names:
            return names.index(c)
    return None


def parse_generic(rows):
    """Any CSV with a date, a description and either one amount column or debit + credit columns."""
    for i, row in enumerate(rows[:40]):
        names = [_norm(c) for c in row]
        dcol, tcol = _first(names, DATE_HEADERS), _first(names, DESC_HEADERS)
        acol = _first(names, AMOUNT_HEADERS)
        out_col, in_col = _first(names, DEBIT_HEADERS), _first(names, CREDIT_HEADERS)
        if dcol is None or tcol is None or (acol is None and (out_col is None or in_col is None)):
            continue
        ccol = _first(names, ("category", "transaction category"))

        def cell(r, j):
            return r[j].strip() if j is not None and j < len(r) else ""

        out = []
        for r in rows[i + 1:]:
            d = parse_date(cell(r, dcol))
            if not d:
                continue
            if acol is not None:
                amount = parse_money(cell(r, acol))
                if amount is None:
                    continue
            else:
                amount = abs(parse_money(cell(r, in_col)) or 0) - abs(parse_money(cell(r, out_col)) or 0)
            out.append(RawTxn(d, cell(r, tcol), amount, bank_category=cell(r, ccol) or None))
        return out, acol is None   # separate in/out columns means the sign is certain
    return None


# ---------------------------------------------------------------- entry point

PAYMENT_WORDS = re.compile(r"\b(PAYMENT|PYMT|PMT|AUTOPAY|AUTO PAY|THANK YOU)\b", re.I)
CARD_REPAYMENT = re.compile(
    r"^(?:(?:(?:ONLINE|MOBILE|AUTOMATIC|ACH) )?PAYMENT (?:RECEIVED|THANK YOU)(?: .*)?|"
    r"THANK YOU FOR YOUR PAYMENT(?: .*)?|PAYMENT|AUTOMATIC PAYMENT|AUTOPAY(?: PYMT| PMT| PAYMENT)?|AUTO PAY)$", re.I)


def is_card_repayment(description: str) -> bool:
    """Recognize issuer repayment labels, including punctuation and location suffixes.

    A merchant name followed by PAYMENT/AUTOPAY is not a card repayment label.
    """
    text = re.sub(r"[^A-Z0-9]+", " ", description.upper()).strip()
    return bool(CARD_REPAYMENT.fullmatch(text)) and not re.search(r"\b(?:REFUND|REFUNDED|REVERSAL|REVERSED|RETURNED)\b", text)


def card_sign_flipped(txns: list[RawTxn]) -> bool:
    """Infer a convention only from consistent, explicitly named card payments."""
    payments = [t for t in txns if is_card_repayment(t.description) and t.amount_cents]
    if payments:
        signs = {t.amount_cents > 0 for t in payments}
        if len(signs) == 1:
            return not signs.pop()
    raise UnknownFormat("The credit-card amount sign is ambiguous. Set this account's amount_sign in accounts.json "
                        "to 1 when purchases are negative, or -1 when purchases are positive. No rows were imported.")


def _validate_rows(rows: list[list[str]], fmt: str) -> None:
    """Reject partial imports. Recognized single-cell disclosure/footer lines are not transactions."""
    expected_columns = None
    if fmt in ("wells_fargo", "pnc"):
        start, dates, amounts = (0 if fmt == "wells_fargo" else 1), [0], [1]
    else:
        required = {
            "capital_one": {"transaction date", "description", "debit", "credit"},
            "apple_card": {"transaction date", "description", "merchant", "type", "amount (usd)"},
            "bank_of_america_business_card": {"cardholder name", "trans. date", "description", "amount", "transaction type"},
            "bank_of_america_card": {"posted date", "payee", "amount"},
            "fidelity": {"run date", "action"},
        }.get(fmt)
        if required:
            header, col = _find_header(rows, required)
        else:
            header, col = None, None
            for index, row in enumerate(rows[:40]):
                names = [_norm(c) for c in row]
                if (_first(names, DATE_HEADERS) is not None and _first(names, DESC_HEADERS) is not None
                        and (_first(names, AMOUNT_HEADERS) is not None or
                             (_first(names, DEBIT_HEADERS) is not None and _first(names, CREDIT_HEADERS) is not None))):
                    header, col = index, {name: i for i, name in enumerate(names)}
                    break
        if header is None:
            return
        start = header + 1
        expected_columns = len(rows[header])
        date_names = {
            "capital_one": ("transaction date", "posted date"),
            "apple_card": ("transaction date", "clearing date"),
            "bank_of_america_business_card": ("trans. date", "posting date"),
            "bank_of_america_card": ("posted date",),
            "fidelity": ("run date",),
        }.get(fmt, tuple(name for name in DATE_HEADERS if name in col)[:1])
        dates = [col[name] for name in date_names if name in col]
        amount_headers = ("amount ($)", "amount", "amount (usd)") if fmt == "fidelity" else AMOUNT_HEADERS
        amount_names = [name for name in amount_headers if name in col]
        separate = fmt == "capital_one" or not amount_names
        amounts = ([col[name] for name in DEBIT_HEADERS + CREDIT_HEADERS if name in col]
                   if separate else [col[amount_names[0]]])
    def cells(row, indices):
        return [row[i] if i < len(row) else "" for i in indices]

    last_transaction = max((index for index in range(start, len(rows))
                            if any(parse_date(value) for value in cells(rows[index], dates))), default=start - 1)
    errors = []
    for index in range(start, len(rows)):
        row = rows[index]
        # Fidelity's export ends with several arbitrary single-cell disclosures.
        # Only trailing non-transaction lines are footers: the same malformed
        # row between transactions must still reject the file.
        date_shaped = bool(row and re.match(r"^\d{1,4}[-/]\w{1,3}[-/]\d{1,4}\b", row[0]))
        trailing_text = index > last_transaction and len(row) == 1 and not parse_date(row[0]) and not date_shaped
        if trailing_text and (fmt == "fidelity" or re.match(
                r"^(the data and information|this information|disclaimer\b|total\b)", row[0], re.I)):
            continue
        if expected_columns is not None and any(value.strip() for value in row[expected_columns:]):
            errors.append(f"row {index + 1}: more fields than the header (check quoted commas)")
            continue
        if not any(parse_date(value) for value in cells(row, dates)):
            errors.append(f"row {index + 1}: invalid or missing date")
            continue
        values = cells(row, amounts)
        populated = [value for value in values if value.strip()]
        if not populated or any(parse_money(value) is None for value in populated):
            errors.append(f"row {index + 1}: invalid or missing amount")
    if errors:
        detail = "; ".join(errors[:5])
        if len(errors) > 5:
            detail += f"; and {len(errors) - 5} more invalid rows"
        raise UnknownFormat(f"{detail}. No rows from this file were imported; correct the export and try again.")


# (name, parser, sign is certain for this format)
PARSERS = (
    ("capital_one", parse_capital_one, True),
    ("apple_card", parse_apple_card, True),
    ("bank_of_america_business_card", parse_bofa_business, True),
    ("bank_of_america_card", parse_bofa_card, True),
    ("fidelity", parse_fidelity, True),
    ("wells_fargo", parse_wells_fargo, True),
    ("pnc", parse_pnc, True),
)


def parse_file(path: str | Path, account_type: str, *, amount_sign: int | None = None) -> tuple[str, list[RawTxn]]:
    if amount_sign is not None and (type(amount_sign) is not int or amount_sign not in (1, -1)):
        raise UnknownFormat("amount_sign must be 1 or -1 in accounts.json")
    rows = read_rows(path)
    if not rows:
        raise UnknownFormat("the file is empty")
    for name, fn, sign_certain in PARSERS:
        txns = fn(rows)
        if txns is None:
            continue
        _validate_rows(rows, name)
        if txns and account_type == "credit" and not sign_certain and card_sign_flipped(txns):
            for t in txns:
                t.amount_cents = -t.amount_cents
        return name, txns
    generic = parse_generic(rows)
    if generic is not None:
        txns, sign_certain = generic
        _validate_rows(rows, "generic")
        flip = bool(txns) and not sign_certain and (amount_sign == -1 or
               (amount_sign is None and account_type == "credit" and card_sign_flipped(txns)))
        if flip:
            for t in txns:
                t.amount_cents = -t.amount_cents
        return "generic", txns
    preview = "\n".join(", ".join(r) for r in rows[:3])
    raise UnknownFormat(f"no date/description/amount columns found. First lines:\n{preview}")
