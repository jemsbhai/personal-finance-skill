"""A small local web server for the dashboard. Listens on 127.0.0.1 only."""
from __future__ import annotations

import json
import mimetypes
from datetime import date, timedelta
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import threading

from . import budget, db, quadrants, report, simplefin
from .categorize import CATEGORY_GROUPS
from .importer import recategorize
from .config import ConfigError, load_json, with_saved_notes

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
_SYNC_LOCK = threading.Lock()   # one bank sync at a time
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def make_handler(db_path: Path, rules_path: Path, static_dir: Path, demo: bool, config_dir: Path | None = None):
    static_dir = static_dir.resolve()
    if demo:
        config_dir = None  # demo requests must never read or write the person's real configuration

    class Handler(BaseHTTPRequestHandler):
        server_version = "Finances/1.0"

        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, fmt, *args):  # keep the terminal quiet
            pass

        def _local(self) -> bool:
            # Refuse other host names, so a web page cannot read this data by pointing its own domain here.
            host = (self.headers.get("Host") or "").strip()
            host = host[: host.find("]") + 1] if host.startswith("[") else host.split(":")[0]
            return host in LOCAL_HOSTS

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json; charset=utf-8")

        def do_GET(self):
            try:
                return self._get()
            except ConfigError as exc:
                return self._json({"error": f"Configuration error: {exc}", "code": "invalid_config"}, 422)

        def _get(self):
            if not self._local():
                return self._send(403, b"Forbidden", "text/plain")
            path = urlparse(self.path).path
            if path == "/api/data":
                with closing(db.connect(db_path)) as conn:
                    data = report.build(conn, demo=demo, config_dir=config_dir)
                    data["connection"] = ({"available": True, **simplefin.status(conn, db_path.parent, config_dir)}
                                          if config_dir and not demo else {"available": False, "connected": False})
                    # logos you saved yourself (dashboard/icons/<charge key>.png or .svg) replace the lettered tiles
                    data["icons"] = sorted(f.name for f in (static_dir / "icons").glob("*")
                                           if f.suffix.lower() in (".png", ".svg", ".jpg", ".jpeg", ".webp")) if (static_dir / "icons").is_dir() else []
                    return self._json(data)
            if path.startswith("/reports/") and path.endswith(".md"):
                if demo:
                    return self._send(404, b"Not found", "text/plain")
                reports = (static_dir.parent / "reports").resolve()
                doc = (reports / path[len("/reports/"):]).resolve()
                if doc.is_relative_to(reports) and doc.is_file():
                    return self._send(200, doc.read_bytes(), "text/plain; charset=utf-8")
                return self._send(404, b"Not found", "text/plain")
            target = (static_dir / ("index.html" if path in ("/", "") else path.lstrip("/"))).resolve()
            if not target.is_relative_to(static_dir) or not target.is_file():
                return self._send(404, b"Not found", "text/plain")
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "text/javascript"):
                ctype += "; charset=utf-8"
            return self._send(200, target.read_bytes(), ctype)

        def do_POST(self):
            try:
                return self._post()
            except ConfigError as exc:
                return self._json({"error": f"Configuration error: {exc}", "code": "invalid_config"}, 422)

        def _post(self):
            # The custom header makes browsers refuse cross-site requests to this server.
            if not self._local() or self.headers.get("X-Finances") != "1":
                return self._send(403, b"Forbidden", "text/plain")
            if self.headers.get("Transfer-Encoding"):
                return self._json({"error": "unsupported request encoding"}, 400)
            lengths = self.headers.get_all("Content-Length", [])
            try:
                if len(lengths) > 1:
                    raise ValueError
                length = int(lengths[0]) if lengths else 0
                if length < 0:
                    raise ValueError
            except ValueError:
                return self._json({"error": "bad content length"}, 400)
            if length > 100_000:
                return self._send(413, b"Too large", "text/plain")
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    return self._json({"error": "incomplete request body"}, 400)
                def invalid_constant(value):
                    raise ValueError("non-finite number")
                body = json.loads(raw or b"{}", parse_constant=invalid_constant)
            except (ValueError, UnicodeDecodeError, RecursionError):
                return self._json({"error": "bad JSON"}, 400)
            except TimeoutError:
                return self._json({"error": "request body timed out"}, 408)
            if not isinstance(body, dict):
                return self._json({"error": "JSON body must be an object"}, 400)
            path = urlparse(self.path).path
            with closing(db.connect(db_path)) as conn:
                if path == "/api/status":
                    key, status = body.get("key", ""), body.get("status")
                    note = body.get("note")
                    if (not isinstance(key, str) or not 0 < len(key) <= 200 or status not in report.STATUSES
                            or (note is not None and (not isinstance(note, str) or len(note) > 2000))):
                        return self._json({"error": "bad status"}, 400)
                    conn.execute(
                        "INSERT INTO recurring_status(stream_key, status, note, updated_at) VALUES(?, ?, ?, ?) "
                        "ON CONFLICT(stream_key) DO UPDATE SET status = excluded.status, "
                        "note = COALESCE(excluded.note, recurring_status.note), updated_at = excluded.updated_at",
                        (key, status, body.get("note"), db.now_iso()))
                    conn.commit()
                    return self._json({"ok": True})
                if path == "/api/action":
                    aid, status = body.get("id", ""), body.get("status")
                    if (not isinstance(aid, str) or not 0 < len(aid) <= 200 or status not in ("done", "later", "undo")
                            or not isinstance(body.get("title") or "", str)):
                        return self._json({"error": "bad action"}, 400)
                    if status == "undo":
                        conn.execute("DELETE FROM action_status WHERE id = ?", (aid,))
                    else:
                        today = date.today()
                        until = (today + timedelta(days=1)).isoformat() if status == "later" else None
                        info = {"title": str(body.get("title") or "")[:200]}
                        t = body.get("transfer")
                        if isinstance(t, dict) and "from" in t and t["from"] is None:
                            t = None    # no account could spare the money (actions.py): mark the to-do done, record no move
                        if status == "done" and t is not None:
                            known = {r["id"] for r in conn.execute("SELECT id FROM accounts")}
                            if (not isinstance(t, dict) or not isinstance(t.get("from"), str)
                                    or not isinstance(t.get("to"), str) or t["from"] not in known or t["to"] not in known
                                    or t["from"] == t["to"] or type(t.get("amount_cents")) is not int
                                    or not 0 < t["amount_cents"] < 1_000_000_000):
                                return self._json({"error": "bad transfer"}, 400)
                            info.update({"type": "transfer", "from": t["from"], "to": t["to"],
                                         "amount_cents": t["amount_cents"], "date": today.isoformat()})
                        data = json.dumps(info)
                        conn.execute(
                            "INSERT INTO action_status(id, status, until, data, updated_at) VALUES(?, ?, ?, ?, ?) "
                            "ON CONFLICT(id) DO UPDATE SET status = excluded.status, until = excluded.until, "
                            "data = excluded.data, updated_at = excluded.updated_at",
                            (aid, status, until, data, db.now_iso()))
                    conn.commit()
                    return self._json({"ok": True})
                if path in ("/api/connect", "/api/match", "/api/sync", "/api/disconnect"):
                    if config_dir is None or demo:
                        return self._json({"error": "Bank sync is off in demo mode."}, 400)
                    data_dir = db_path.parent
                    try:
                        if path == "/api/connect":
                            if not isinstance(body.get("token"), str):
                                return self._json({"error": "bad setup token"}, 400)
                            return self._json({"ok": True, **simplefin.connect(data_dir, config_dir, body["token"])})
                        if path == "/api/match":
                            choices = body.get("choices")
                            if not isinstance(choices, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in choices.items()):
                                return self._json({"error": "Nothing to save."}, 400)
                            simplefin.set_matches(config_dir, {str(k): str(v) for k, v in choices.items()})
                            db.set_meta(conn, "simplefin_matches_changed", "1")   # lets the next sync run right away
                            conn.commit()
                            return self._json({"ok": True})
                        if path == "/api/disconnect":
                            simplefin.disconnect(data_dir)
                            return self._json({"ok": True})
                        if not simplefin.is_connected(data_dir):
                            return self._json({"error": "Not connected to SimpleFIN yet."}, 400)
                        if any(key in body and type(body[key]) is not bool for key in ("force", "auto")):
                            return self._json({"error": "sync options must be true or false"}, 400)
                        if not _SYNC_LOCK.acquire(blocking=False):
                            return self._json({"ok": True, "skipped": True, "reason": "A sync is already running."})
                        try:
                            return self._json({"ok": True, **simplefin.sync(conn, data_dir, config_dir, rules_path,
                                                                            force=bool(body.get("force")), auto=bool(body.get("auto")))})
                        finally:
                            _SYNC_LOCK.release()
                    except simplefin.SimpleFinError as e:
                        return self._json({"error": str(e)}, 400)
                if path == "/api/balances":
                    incoming = body.get("accounts")
                    known = {r["id"] for r in conn.execute("SELECT id FROM accounts")}
                    ok = not demo and config_dir is not None and isinstance(incoming, dict) and incoming and all(
                        k in known and isinstance(v, (int, float)) and not isinstance(v, bool) and -1e7 < v < 1e7
                        for k, v in incoming.items())
                    if not ok:
                        return self._json({"error": "bad balances"}, 400)
                    bal_path = Path(config_dir) / "balances.json"
                    current = load_json(bal_path, {})
                    previous_time = current.get("as_of_time") or current.get("as_of")
                    times = current.setdefault("as_of_by_account", {})
                    for account_id in current.get("accounts", {}):
                        times.setdefault(account_id, previous_time)
                    current.setdefault("accounts", {}).update({k: round(float(v), 2) for k, v in incoming.items()})
                    current["as_of"] = date.today().isoformat()
                    current["as_of_time"] = db.now_iso()
                    times.update({k: current["as_of_time"] for k in incoming})
                    bank_ids = {r["id"] for r in conn.execute("SELECT id FROM accounts WHERE type = 'bank'")}
                    observed = [times.get(k) for k in bank_ids if k in current["accounts"]]
                    oldest = min(observed) if observed and all(observed) else None
                    current["as_of_time"] = oldest if oldest and "T" in oldest else None
                    current["as_of"] = oldest[:10] if oldest else None
                    current["source"] = "you"
                    current.setdefault("source_by_account", {}).update({k: {"source": "you"} for k in incoming})
                    for account_id in incoming:
                        current.get("remap_warnings", {}).pop(account_id, None)
                    current.pop("note", None)
                    # A manual edit invalidates bank metadata only for the edited account.
                    for stale in ("posted", "invested"):
                        if stale in current:
                            current[stale] = {k: v for k, v in current[stale].items() if k not in incoming}
                    if "pending" in current:
                        current["pending"] = [p for p in current["pending"] if p["account_id"] not in incoming]
                    tmp = bal_path.with_name("balances.json.tmp")
                    tmp.write_text(json.dumps(with_saved_notes(bal_path, current), indent=2) + "\n", encoding="utf-8")
                    tmp.replace(bal_path)
                    return self._json({"ok": True})
                if path == "/api/quadrant":
                    if config_dir is None or demo:
                        return self._json({"error": "not in the demo"}, 400)
                    txns = [dict(r) for r in conn.execute("SELECT account_id, date, description, merchant, merchant_key, amount_cents, kind FROM transactions")]
                    known = set(quadrants.build(txns, {}, date.today())["keys"])
                    try:
                        quadrants.save(Path(config_dir), str(body.get("key", "")), body.get("quadrant"), known)
                    except ConfigError:
                        raise
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                    return self._json({"ok": True})
                if path == "/api/budget":
                    if config_dir is None or demo:
                        return self._json({"error": "no budget in the demo"}, 400)
                    try:
                        saved = budget.save_limits(Path(config_dir), body.get("limits"), set(budget.flexible_categories()))
                    except ConfigError:
                        raise
                    except ValueError as e:
                        return self._json({"error": str(e)}, 400)
                    return self._json({"ok": True, "limits": saved})
                if path == "/api/category":
                    key, category = body.get("merchant_key", ""), body.get("category")
                    if not isinstance(key, str) or not 0 < len(key) <= 200 or not isinstance(category, str) or category not in CATEGORY_GROUPS:
                        return self._json({"error": "bad category"}, 400)
                    conn.execute(
                        "INSERT INTO merchant_rules(merchant_key, category, updated_at) VALUES(?, ?, ?) "
                        "ON CONFLICT(merchant_key) DO UPDATE SET category = excluded.category, updated_at = excluded.updated_at",
                        (key, category, db.now_iso()))
                    recategorize(conn, rules_path)
                    conn.commit()
                    return self._json({"ok": True})
            return self._json({"error": "not found"}, 404)

    return Handler


def serve(db_path: Path, rules_path: Path, static_dir: Path, port: int, demo: bool = False,
          config_dir: Path | None = None) -> None:
    with closing(db.connect(db_path)):
        pass  # create the file and tables if this is the first run
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(db_path, rules_path, static_dir, demo, config_dir))
    print(f"Finances dashboard{' (DEMO DATA)' if demo else ''}: http://127.0.0.1:{port}   Ctrl+C stops it.", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
