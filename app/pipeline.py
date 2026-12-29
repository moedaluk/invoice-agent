"""The 6-stage pipeline. A generator, so the UI can show each stage live as it runs."""
from __future__ import annotations

import hashlib
import time

from . import db
from .extract import extract, read_text
from .rules import decide, inr, match, validate

STAGES = ["Ingest", "Read text", "Extract fields", "Validate", "Match vendor & PO", "Decide"]


def run(pdf_bytes: bytes, filename: str):
    """Yields ('stage', dict) for each finished stage, then ('done', result)."""
    t0 = time.time()
    done = []

    def stage(idx, status, summary, detail, started):
        s = {"idx": idx, "name": STAGES[idx], "status": status, "summary": summary,
             "detail": detail, "ms": int((time.time() - started) * 1000)}
        done.append(s)
        return ("stage", s)

    def running(idx):
        return ("running", {"idx": idx, "name": STAGES[idx]})

    # 1. Ingest
    t = time.time(); yield running(0)
    sha = hashlib.sha256(pdf_bytes).hexdigest()[:12]
    if not pdf_bytes.startswith(b"%PDF"):
        yield stage(0, "fail", "Not a PDF file", {"filename": filename}, t)
        result = {"decision": "REJECT", "reasons": [("REJECT", "File is not a PDF.")], "fields": {}, "match": {},
                  "next_action": "Ask the vendor to resend the invoice as a PDF.", "vendor_note": None}
        db.save_run(filename, result, done, int((time.time() - t0) * 1000))
        yield ("done", result); return
    yield stage(0, "pass", f"{filename} · {len(pdf_bytes)/1024:.0f} KB", {"filename": filename, "sha256": sha}, t)

    # 2. Read text
    t = time.time(); yield running(1)
    rd = read_text(pdf_bytes)
    summ = ("Text layer found" if rd["method"] == "pdf-text-layer"
            else f"Scanned image → OCR (avg confidence {rd['ocr_mean_conf']:.0%})")
    yield stage(1, "pass" if rd["text"] else "fail", summ,
                {"method": rd["method"], "pages": rd["pages"], "text": rd["text"]}, t)

    # 3. Extract
    t = time.time(); yield running(2)
    ext = extract(rd)
    f = ext["fields"]
    low = [k for k, c in ext["confidence"].items() if f.get(k) is not None and c < 0.8]
    missing = [k for k in ("invoice_number", "invoice_date", "po_number", "total") if f.get(k) in (None, "")]
    summ = f"{f.get('vendor_name') or '?'} · {f.get('invoice_number') or 'no number'} · {inr(f.get('total'))}"
    status = "warn" if (missing or low) else "pass"
    yield stage(2, status, summ + (f" · missing: {', '.join(missing)}" if missing else ""),
                {"extractor": ext["extractor"], "fields": f, "confidence": {k: round(v, 2) for k, v in ext["confidence"].items()},
                 "cross_check": ext.get("cross_check"), "warning": ext.get("warning")}, t)

    # 4. Validate
    t = time.time(); yield running(3)
    checks = validate(ext)
    nfail = sum(c["status"] == "fail" for c in checks)
    nwarn = sum(c["status"] == "warn" for c in checks)
    yield stage(3, "fail" if nfail else ("warn" if nwarn else "pass"),
                f"{len(checks) - nfail - nwarn}/{len(checks)} checks passed" + (f", {nfail} failed" if nfail else ""), checks, t)

    # 5. Match
    t = time.time(); yield running(4)
    m = match(ext)
    v, po = m.get("vendor"), m.get("po")
    if not v:
        summ, st = "Vendor not found in master", "fail"
    else:
        summ = f"{v['name']} ({m['vendor_method']}) → " + (f"{po['po_number']}, remaining {inr(m['remaining_before'])}" if po else m["po_method"])
        st = "fail" if (m["duplicates"] or str(v.get("approved")).lower() != "yes") else ("warn" if (not po or m["suspected_duplicates"]) else "pass")
        if m["duplicates"]:
            summ += " · DUPLICATE"
    yield stage(4, st, summ, m, t)

    # 6. Decide
    t = time.time(); yield running(5)
    dec = decide(ext, checks, m)
    result = {**dec, "fields": f, "match": m, "checks": checks, "extractor": ext["extractor"], "read_method": rd["method"]}
    yield stage(5, {"APPROVE": "pass", "HOLD": "warn", "REJECT": "fail"}[dec["decision"]], dec["decision"], dec, t)

    result["duration_ms"] = int((time.time() - t0) * 1000)
    result["run_id"] = db.save_run(filename, result, done, result["duration_ms"])
    yield ("done", result)


def run_to_end(pdf_bytes, filename):
    out = None
    for kind, payload in run(pdf_bytes, filename):
        if kind == "done":
            out = payload
    return out
