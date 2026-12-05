"""SQLite storage for invoices, the audit log and the approved-only export."""
from __future__ import annotations

import csv
import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from app.checks import number_key, supplier_key
from app.schema import FIELDS

STATUSES = ["New", "Read", "Needs review", "Approved", "Sent back"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_name TEXT NOT NULL,
  stored_path TEXT NOT NULL,
  pages INTEGER DEFAULT 0,
  added_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'New',
  engine TEXT,
  read_json TEXT,
  entry_json TEXT,
  checks_json TEXT,
  supplier_key TEXT,
  number_key TEXT,
  decided_at TEXT,
  decided_by TEXT,
  note TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_id INTEGER,
  at TEXT NOT NULL,
  who TEXT NOT NULL,
  action TEXT NOT NULL,
  detail TEXT
);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Store:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        for sub in ("uploads", "pages", "exports"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "invoices.db"
        self._lock = threading.Lock()
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ------------------------------------------------------------ invoices

    def add(self, file_name: str, stored_path: str, pages: int, who: str = "system") -> int:
        with self._lock, self._conn() as c:
            cur = c.execute("INSERT INTO invoices (file_name, stored_path, pages, added_at, status) VALUES (?,?,?,?,?)",
                            (file_name, stored_path, pages, now(), "New"))
            iid = cur.lastrowid
            c.execute("INSERT INTO audit (invoice_id, at, who, action, detail) VALUES (?,?,?,?,?)",
                      (iid, now(), who, "added", json.dumps({"file": file_name})))
            return iid

    def get(self, iid: int) -> dict | None:
        with self._conn() as c:
            r = c.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
        return self._row(r) if r else None

    def list(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM invoices ORDER BY id DESC").fetchall()
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(r) -> dict:
        d = dict(r)
        for k in ("read_json", "entry_json", "checks_json"):
            d[k[:-5]] = json.loads(d.pop(k)) if d.get(k) else None
        return d

    def save_read(self, iid: int, engine: str, read: dict, checks: dict):
        e = read["entry"]
        status = "Needs review" if checks["needs_review"] else "Read"
        with self._lock, self._conn() as c:
            c.execute("UPDATE invoices SET engine=?, read_json=?, entry_json=?, checks_json=?, status=?, supplier_key=?, "
                      "number_key=? WHERE id=?",
                      (engine, json.dumps(read), json.dumps(e), json.dumps(checks), status, supplier_key(e),
                       number_key(e) or None, iid))
            c.execute("INSERT INTO audit (invoice_id, at, who, action, detail) VALUES (?,?,?,?,?)",
                      (iid, now(), "assistant", "read", json.dumps({"engine": engine, "status": status,
                                                                  "seconds": read.get("seconds")})))
        return status

    def find_duplicate(self, iid: int, skey: str, nkey: str) -> str | None:
        if not nkey:
            return None
        with self._conn() as c:
            r = c.execute("SELECT id, file_name FROM invoices WHERE supplier_key=? AND number_key=? AND id<>? "
                          "AND status<>'Sent back' ORDER BY id LIMIT 1", (skey, nkey, iid)).fetchone()
        return f"invoice {r['id']} ({r['file_name']})" if r else None

    def decide(self, iid: int, status: str, who: str, entry: dict, checks: dict, detail: dict, note: str | None = None):
        with self._lock, self._conn() as c:
            c.execute("UPDATE invoices SET status=?, entry_json=?, checks_json=?, decided_at=?, decided_by=?, note=?, "
                      "supplier_key=?, number_key=? WHERE id=?",
                      (status, json.dumps(entry), json.dumps(checks), now(), who, note, supplier_key(entry),
                       number_key(entry) or None, iid))
            c.execute("INSERT INTO audit (invoice_id, at, who, action, detail) VALUES (?,?,?,?,?)",
                      (iid, now(), who, status.lower(), json.dumps(detail)))

    def audit(self, iid: int | None = None) -> list[dict]:
        with self._conn() as c:
            if iid is None:
                rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 500").fetchall()
            else:
                rows = c.execute("SELECT * FROM audit WHERE invoice_id=? ORDER BY id", (iid,)).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else None} for r in rows]

    # ------------------------------------------------------------ export (approved only)

    def approved(self) -> list[dict]:
        out = []
        for r in sorted(self.list(), key=lambda r: r["id"]):
            if r["status"] == "Approved":
                out.append({"invoice_id": r["id"], "file": r["file_name"], "approved_at": r["decided_at"],
                            "approved_by": r["decided_by"], "engine": r["engine"], **r["entry"]})
        return out

    def write_exports(self) -> dict:
        rows = self.approved()
        jpath = self.dir / "exports" / "approved_entries.json"
        cpath = self.dir / "exports" / "approved_entries.csv"
        jpath.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        head = ["invoice_id", "approved_at", "approved_by", "supplier_name", "supplier_tax_id", "invoice_number",
                "invoice_date", "due_date", "po_number", "currency", "line_no", "description", "code", "quantity", "rate",
                "amount", "subtotal", "tax_summary", "tax_total", "total"]
        n = 0
        with open(cpath, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(head)
            for r in rows:
                taxes = r.get("tax_lines") or []
                tax_summary = "; ".join(f"{t.get('type')} {t.get('rate'):g}% {t.get('amount'):.2f}" for t in taxes
                                        if t.get("rate") is not None and t.get("amount") is not None)
                tax_total = round(sum(t.get("amount") or 0 for t in taxes), 2)
                lines = r.get("line_items") or [{}]
                for k, li in enumerate(lines, 1):
                    w.writerow([r["invoice_id"], r["approved_at"], r["approved_by"]] +
                               [r.get(f) for f in FIELDS[:7]] +
                               [k, li.get("description"), li.get("code"), li.get("quantity"), li.get("rate"),
                                li.get("amount"), r.get("subtotal"), tax_summary, tax_total, r.get("total")])
                    n += 1
        return {"json": str(jpath), "csv": str(cpath), "csv_display": "exports/approved_entries.csv",
                "entries": len(rows), "csv_rows": n}
