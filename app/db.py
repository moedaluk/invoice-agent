"""SQLite store for run history (dashboard) and for PO balances / duplicate checks."""
import json
import sqlite3
from datetime import datetime

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at TEXT, filename TEXT, decision TEXT,
  vendor_id TEXT, vendor_name TEXT, invoice_number TEXT, invoice_key TEXT,
  invoice_date TEXT, po_number TEXT, subtotal REAL, total REAL,
  reasons TEXT, result TEXT, duration_ms INTEGER
);
CREATE TABLE IF NOT EXISTS stages (
  run_id INTEGER, idx INTEGER, name TEXT, status TEXT, summary TEXT, detail TEXT, ms INTEGER
);
"""


def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def save_run(filename, result, stages, duration_ms):
    f = result.get("fields", {})
    m = result.get("match", {})
    with conn() as c:
        cur = c.execute(
            "INSERT INTO runs (created_at, filename, decision, vendor_id, vendor_name, invoice_number, invoice_key,"
            " invoice_date, po_number, subtotal, total, reasons, result, duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), filename, result["decision"],
             (m.get("vendor") or {}).get("vendor_id"), (m.get("vendor") or {}).get("name") or f.get("vendor_name"), f.get("invoice_number"),
             m.get("invoice_key"), f.get("invoice_date"), (m.get("po") or {}).get("po_number"),
             f.get("subtotal"), f.get("total"), json.dumps(result["reasons"]), json.dumps(result, default=lambda o: o.item() if hasattr(o, "item") else str(o)), duration_ms))
        rid = cur.lastrowid
        for s in stages:
            c.execute("INSERT INTO stages VALUES (?,?,?,?,?,?,?)",
                      (rid, s["idx"], s["name"], s["status"], s["summary"], json.dumps(s["detail"], default=lambda o: o.item() if hasattr(o, "item") else str(o)), s["ms"]))
    return rid


def runs():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM runs ORDER BY id DESC")]


def stages_for(run_id):
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM stages WHERE run_id=? ORDER BY idx", (run_id,))]


def approved_on_po(po_number):
    with conn() as c:
        r = c.execute("SELECT COALESCE(SUM(subtotal),0) s FROM runs WHERE po_number=? AND decision='APPROVE'", (po_number,)).fetchone()
        return float(r["s"])


def prior_for_vendor(vendor_id):
    """Earlier invoices from this vendor that were not rejected (approved or still on hold)."""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, filename, invoice_number, invoice_key, invoice_date, total, decision FROM runs"
            " WHERE vendor_id=? AND decision IN ('APPROVE','HOLD')", (vendor_id,))]


def reset():
    with conn() as c:
        c.execute("DELETE FROM runs")
        c.execute("DELETE FROM stages")
