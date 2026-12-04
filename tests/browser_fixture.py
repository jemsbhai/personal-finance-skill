"""Synthetic loopback server for the optional browser regression test."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
from contextlib import closing
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from finlib import db, importer, server  # noqa: E402
from finlib.parsers import RawTxn  # noqa: E402


def main():
    with tempfile.TemporaryDirectory(prefix="finance-browser-") as temporary:
        root = Path(temporary)
        cfg = root / "config"
        cfg.mkdir()
        account = {"id": "chk", "name": "Synthetic checking", "institution": "Synthetic bank", "type": "bank", "folder": "Checking"}
        for name, content in {
            "accounts": {"accounts": [account]}, "cards": {"cards": []}, "rules": {"rules": []},
            "balances": {"as_of": date.today().isoformat(), "accounts": {"chk": 1234}},
        }.items():
            (cfg / (name + ".json")).write_text(json.dumps(content), encoding="utf-8")
        db_path = root / "data" / "fixture.db"
        with closing(db.connect(db_path)) as conn:
            conn.execute("INSERT INTO accounts(id,name,institution,type,folder) VALUES (?,?,?,?,?)",
                         tuple(account[key] for key in ("id", "name", "institution", "type", "folder")))
            importer.insert_transactions(conn, "chk", [RawTxn(date.today().isoformat(), "Synthetic grocery", -1000)], "synthetic.csv")
            importer.recategorize(conn, cfg / "rules.json")
            conn.commit()
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0),
            server.make_handler(db_path, cfg / "rules.json", ROOT / "dashboard", False, cfg))
        thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            print(f"http://127.0.0.1:{httpd.server_port}", flush=True)
            sys.stdin.readline()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
