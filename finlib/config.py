"""Validate local settings without mistaking damaged files for empty finances."""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from pathlib import Path


class ConfigError(ValueError):
    """A settings file cannot safely be used; messages never include its contents."""


def _reject_constant(_):
    raise ValueError("Non-finite JSON number")


def _without_notes(value):
    """Underscore-prefixed keys are comments, including inside financial maps."""
    if isinstance(value, dict):
        return {key: _without_notes(item) for key, item in value.items() if not key.startswith("_")}
    if isinstance(value, list):
        return [_without_notes(item) for item in value]
    return value


def load_json(path: Path, default, warnings: list[str] | None = None, *, preserve_notes: bool = False):
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return default
    except (OSError, UnicodeError) as exc:
        raise ConfigError(f"{path.name}: could not read UTF-8 settings") from exc
    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError) as exc:
        location = f" at line {exc.lineno}, column {exc.colno}" if isinstance(exc, json.JSONDecodeError) else ""
        raise ConfigError(f"{path.name}: invalid JSON{location}; fix the file before continuing") from exc
    messages = validate(path.name, value)
    if warnings is not None:
        warnings.extend(messages)
    return value if preserve_notes else _without_notes(value)


def with_saved_notes(path: Path, value: dict) -> dict:
    """Keep hand-written comments when an existing settings writer saves its computed values."""
    original = load_json(path, {}, preserve_notes=True)

    def merge(old, new, field=""):
        if isinstance(old, dict) and isinstance(new, dict):
            out = {key: merge(old.get(key), item, key) for key, item in new.items()}
            out.update({key: item for key, item in old.items() if key.startswith("_")})
            return out
        if field in ("cards", "accounts") and isinstance(old, list) and isinstance(new, list):
            # These rows have stable unique IDs; never attach a comment by a possibly changed list position.
            id_key = "account_id" if field == "cards" else "id"
            by_id = {row[id_key]: row for row in old if isinstance(row, dict) and id_key in row}
            return [merge(by_id.get(row.get(id_key)), row) if isinstance(row, dict) else row for row in new]
        if isinstance(old, list) and isinstance(new, list):
            # Pending rows have no stable ID. Preserve notes only on unchanged rows, matched one to one.
            remaining, out = list(old), []
            for item in new:
                match = next((i for i, previous in enumerate(remaining)
                              if _without_notes(previous) == _without_notes(item)), None)
                out.append(merge(remaining.pop(match), item) if match is not None else item)
            return out
        return new

    return merge(original, value)


def validate(filename: str, value) -> list[str]:
    value = _without_notes(value)
    warnings = []

    def known(row, fields, prefix=""):
        for key in sorted(row.keys() - set(fields)):
            warnings.append(f"{filename}: {prefix}{key} is not used by the dashboard; check the setting name.")

    def require(ok, field, expected):
        if not ok:
            raise ConfigError(f"{filename}: {field} must be {expected}")

    def number(v, field, nonnegative=False):
        try:
            valid = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and (not nonnegative or v >= 0)
        except OverflowError:
            valid = False
        require(valid, field, "a finite number" + (" at least zero" if nonnegative else ""))

    def stamp(v, field, timestamp=False):
        if v is None:
            return
        try:
            require(isinstance(v, str), field, "an ISO date" )
            (datetime.fromisoformat if timestamp else date.fromisoformat)(v)
        except (ValueError, TypeError):
            raise ConfigError(f"{filename}: {field} must be a valid ISO {'timestamp' if timestamp else 'date'}") from None

    require(isinstance(value, dict), "root", "an object")
    if filename in ("accounts.json", "cards.json"):
        key = "accounts" if filename == "accounts.json" else "cards"
        known(value, (key,))
        require(isinstance(value.get(key), list), key, "a list (use [] only when intentionally empty)")
        seen = set()
        for index, row in enumerate(value[key]):
            field = f"{key}[{index}]"
            require(isinstance(row, dict), field, "an object")
            id_key = "id" if key == "accounts" else "account_id"
            ident = row.get(id_key)
            require(isinstance(ident, str) and bool(ident.strip()), field + "." + id_key, "a nonempty string")
            require(ident not in seen, field + "." + id_key, "unique")
            seen.add(ident)
            if key == "accounts":
                known(row, ("id", "name", "institution", "type", "folder", "last4", "nickname", "amount_sign"), field + ".")
                require(row.get("type") in ("bank", "credit", "brokerage"), field + ".type", "bank, credit or brokerage")
                require(isinstance(row.get("name"), str), field + ".name", "a string")
                if "last4" in row:
                    require(isinstance(row["last4"], list) and all(isinstance(x, str) for x in row["last4"]), field + ".last4", "a list of strings")
                if "amount_sign" in row:
                    require(type(row["amount_sign"]) is int and row["amount_sign"] in (-1, 1), field + ".amount_sign", "1 or -1")
            else:
                known(row, ("account_id", "name", "pay_from", "autopay_note", "balance", "credit_line", "minimum_due",
                            "purchase_apr", "autopay_amount", "due_date", "autopay_date", "as_of", "minimum_paid_for",
                            "minimum_payment_cleared_for", "minimum_payment_cleared_at", "balance_as_of_time",
                            "balance_source", "balance_identity", "balance_reconfirmation_required", "past_due", "business"), field + ".")
                for k in ("name", "pay_from", "autopay_note"):
                    if k in row and (row[k] is not None or k == "name"):
                        require(isinstance(row[k], str), field + "." + k, "a string")
                for k in ("balance", "credit_line", "minimum_due", "purchase_apr", "autopay_amount"):
                    if row.get(k) is not None:
                        number(row[k], field + "." + k, k != "balance")
                for k in ("due_date", "autopay_date", "as_of", "minimum_paid_for", "minimum_payment_cleared_for"):
                    stamp(row.get(k), field + "." + k)
                for k in ("minimum_payment_cleared_at", "balance_as_of_time"):
                    stamp(row.get(k), field + "." + k, True)
                for k in ("past_due", "business"):
                    if k in row:
                        require(isinstance(row[k], bool), field + "." + k, "true or false")
    elif filename == "balances.json":
        known(value, ("accounts", "posted", "retirement", "as_of", "as_of_time", "as_of_by_account", "source",
                      "remap_warnings", "pending", "invested", "source_by_account"))
        require(isinstance(value.get("accounts"), dict), "accounts", "an object")
        for key in ("accounts", "posted"):
            if key in value:
                require(isinstance(value[key], dict), key, "an object")
                for account, amount in value[key].items():
                    number(amount, key + "." + account)
        if "retirement" in value:
            require(isinstance(value["retirement"], dict), "retirement", "an object")
            known(value["retirement"], ("401k",), "retirement.")
            if value["retirement"].get("401k") is not None:
                number(value["retirement"]["401k"], "retirement.401k")
        stamp(value.get("as_of"), "as_of")
        stamp(value.get("as_of_time"), "as_of_time", True)
        if "remap_warnings" in value:
            require(isinstance(value["remap_warnings"], dict), "remap_warnings", "an object")
            for account, warning in value["remap_warnings"].items():
                require(isinstance(warning, str), "remap_warnings." + account, "a string")
        if "as_of_by_account" in value:
            require(isinstance(value["as_of_by_account"], dict), "as_of_by_account", "an object")
            for account, timestamp in value["as_of_by_account"].items():
                stamp(timestamp, "as_of_by_account." + account, True)
        if "pending" in value:
            require(isinstance(value["pending"], list), "pending", "a list")
            for index, row in enumerate(value["pending"]):
                field = f"pending[{index}]"
                require(isinstance(row, dict), field, "an object")
                known(row, ("account_id", "description", "amount_cents", "date"), field + ".")
                require(isinstance(row.get("account_id"), str), field + ".account_id", "a string")
                require(isinstance(row.get("description", ""), str), field + ".description", "a string")
                number(row.get("amount_cents"), field + ".amount_cents")
                require(isinstance(row["amount_cents"], int), field + ".amount_cents", "integer cents")
                stamp(row.get("date"), field + ".date")
        for key in ("invested", "source_by_account"):
            if key in value:
                require(isinstance(value[key], dict), key, "an object")
                for account, row in value[key].items():
                    field = key + "." + account
                    require(isinstance(row, dict), field, "an object")
                    if key == "invested":
                        known(row, ("cash", "as_of_time", "name"), field + ".")
                        if row.get("cash") is not None:
                            number(row["cash"], field + ".cash")
                        stamp(row.get("as_of_time"), field + ".as_of_time", True)
                        if "name" in row:
                            require(isinstance(row["name"], str), field + ".name", "a string")
                    else:
                        known(row, ("source", "identity"), field + ".")
    elif filename == "profile.json":
        known(value, ("first_name", "annual_gross_income", "never_import_last4", "debt_plan"))
        if value.get("annual_gross_income") is not None:
            number(value["annual_gross_income"], "annual_gross_income", True)
        if "never_import_last4" in value:
            require(isinstance(value["never_import_last4"], list) and all(isinstance(x, str) for x in value["never_import_last4"]),
                    "never_import_last4", "a list of strings")
    elif filename in ("budget.json", "income.json"):
        key = "limits" if filename == "budget.json" else "sources"
        known(value, (key,))
        require(isinstance(value.get(key, {}), dict), key, "an object")
        for name, item in value.get(key, {}).items():
            if key == "limits":
                number(item, "limits." + name, True)
            else:
                require(item in ("E", "S", "B", "I", "X"), "sources." + name, "E, S, B, I or X")
    elif filename == "simplefin_map.json":
        known(value, ("accounts",))
        require(isinstance(value.get("accounts", {}), dict), "accounts", "an object")
        for ident, row in value.get("accounts", {}).items():
            field = "accounts." + ident
            require(isinstance(row, dict), field, "an object")
            known(row, ("account", "amount_sign", "balance_sign", "suggested", "source_id", "source_identity", "previous_account"), field + ".")
            require(row.get("account") is None or isinstance(row["account"], str), field + ".account", "a string or null")
            for key in ("amount_sign", "balance_sign"):
                if key in row:
                    require(type(row[key]) is int and row[key] in (-1, 1), field + "." + key, "1 or -1")
    elif filename == "subscriptions_seen.json":
        known(value, ("as_of", "amazon"))
        rows = value.get("amazon", [])
        require(isinstance(rows, list), "amazon", "a list")
        for index, row in enumerate(rows):
            field = f"amazon[{index}]"
            require(isinstance(row, dict), field, "an object")
            known(row, ("name", "price", "cadence", "renews"), field + ".")
            for key in ("name", "cadence", "renews"):
                require(isinstance(row.get(key), str), field + "." + key, "a string")
            number(row.get("price"), field + ".price", True)
            stamp(row.get("renews"), field + ".renews")
    elif filename == "today.json":
        known(value, ("items",))
        items = value.get("items") or {}
        require(isinstance(items, dict), "items", "an object")
        for ident, row in items.items():
            if isinstance(row, dict):
                known(row, ("title", "why", "detail", "due", "group", "level", "done_label", "link"), f"items.{ident}.")
                if isinstance(row.get("link"), dict):
                    known(row["link"], ("label", "url"), f"items.{ident}.link.")
    return warnings


def balance_warnings(balances: dict, accounts: list[dict], now: datetime) -> list[str]:
    """Warnings are per bank account; a recent fetch does not make an old balance fresh."""
    warnings = []
    times = balances.get("as_of_by_account") or {}
    fallback = balances.get("as_of_time") or balances.get("as_of")
    for account in accounts:
        if account.get("type") != "bank":
            continue
        ident, name = account["id"], account.get("name", account["id"])
        if ident not in balances.get("accounts", {}):
            warnings.append(f"{name}: no bank balance is recorded; available-to-spend estimates are incomplete.")
            continue
        stamp = times.get(ident) if ident in times else fallback
        if not stamp:
            warnings.append(f"{name}: the age of the balance is unknown.")
            continue
        try:
            observed = datetime.fromisoformat(stamp)
            current = now
            if observed.tzinfo is not None:
                current = now.astimezone(observed.tzinfo)
            elif current.tzinfo is not None:
                current = current.astimezone().replace(tzinfo=None)
            hours = (current - observed).total_seconds() / 3600
        except (ValueError, TypeError):
            warnings.append(f"{name}: the balance timestamp is invalid.")
            continue
        if hours < -1:
            warnings.append(f"{name}: the balance timestamp is in the future; check its date.")
        elif hours > 36:
            warnings.append(f"{name}: the balance is older than a day and a half ({stamp[:10]}); it may have moved.")
    return warnings
