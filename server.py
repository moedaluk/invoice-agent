"""Web app: FastAPI backend that streams the pipeline live to an animated front end.

Run:  uvicorn server:app --reload      then open http://localhost:8000
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from app import config as C
from app import db
from app.pipeline import STAGES, run
from app.rules import load_master

app = FastAPI(title="Invoice Decision Engine")
STATIC = Path(__file__).parent / "static"
SAMPLES_DIR = C.ROOT / "samples"

SAMPLE_INFO = {
    "01_happy_acme.pdf": ("Clean invoice", "Exact PO match, all checks pass", "APPROVE"),
    "02_split_part1_bluewave.pdf": ("Split billing 1/2", "₹60k against a ₹1L PO", "APPROVE"),
    "03_split_part2_bluewave.pdf": ("Split billing 2/2", "₹40k uses the rest of the PO · run 02 first", "APPROVE"),
    "04_split_overbill_bluewave.pdf": ("Over-billing", "Third bill on a used-up PO · run 02, 03 first", "REJECT"),
    "05_duplicate_acme.pdf": ("Hidden duplicate", "'inv 1001' resent · run 01 first", "REJECT"),
    "06_missing_po_nimbus.pdf": ("Missing PO", "PO inferred from vendor and amount", "APPROVE"),
    "07_over_tolerance_orion.pdf": ("Over tolerance", "6% above PO balance", "HOLD"),
    "08_unapproved_vendor_shadow.pdf": ("Unapproved vendor", "Vendor not cleared by procurement", "REJECT"),
    "09_scanned_nimbus.pdf": ("Scanned invoice", "Image only, read with OCR", "APPROVE"),
    "10_missing_fields_orion.pdf": ("Missing fields", "No invoice number or date", "HOLD"),
    "11_math_mismatch_acme.pdf": ("Math mismatch", "Total ≠ subtotal + GST", "HOLD"),
}


def enc(o):
    """JSON encoder for numpy / pandas values."""
    if hasattr(o, "item"):
        return o.item()
    return str(o)


def dumps(o):
    return json.dumps(o, default=enc, ensure_ascii=False)


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/meta")
def meta():
    import os
    return {"stages": STAGES, "llm": bool(os.getenv("OPENAI_API_KEY")),
            "policy": {"auto": C.AUTO_APPROVE_TOLERANCE, "hold": C.HOLD_TOLERANCE,
                       "conf": C.MIN_FIELD_CONFIDENCE, "dup_days": C.DUPLICATE_WINDOW_DAYS}}


@app.get("/api/samples")
def samples():
    out = []
    for p in sorted(SAMPLES_DIR.glob("*.pdf")):
        t, d, exp = SAMPLE_INFO.get(p.name, (p.stem, "", ""))
        out.append({"name": p.name, "title": t, "desc": d, "expected": exp, "kb": round(p.stat().st_size / 1024)})
    return out


@app.get("/api/samples/{name}")
def sample_pdf(name: str):
    p = (SAMPLES_DIR / name).resolve()
    if p.parent != SAMPLES_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf")


_PREVIEW_CACHE: dict[str, bytes] = {}


def _png(pdf_bytes: bytes) -> bytes:
    """First page of a PDF as a PNG, so every browser can show it (no PDF plugin needed)."""
    import io
    from pdf2image import convert_from_bytes
    img = convert_from_bytes(pdf_bytes, dpi=110, first_page=1, last_page=1)[0]
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


@app.get("/api/preview")
def preview_sample(sample: str):
    p = (SAMPLES_DIR / sample).resolve()
    if p.parent != SAMPLES_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    if sample not in _PREVIEW_CACHE:
        _PREVIEW_CACHE[sample] = _png(p.read_bytes())
    return Response(_PREVIEW_CACHE[sample], media_type="image/png")


@app.post("/api/preview")
async def preview_upload(file: UploadFile = File(...)):
    try:
        return Response(_png(await file.read()), media_type="image/png")
    except Exception:
        raise HTTPException(400, "could not render PDF")


@app.post("/api/run")
async def run_invoice(file: UploadFile | None = File(None), sample: str | None = Form(None), delay: int = Form(450)):
    if file is not None:
        data, name = await file.read(), file.filename or "upload.pdf"
    elif sample:
        p = (SAMPLES_DIR / sample).resolve()
        if p.parent != SAMPLES_DIR.resolve() or not p.exists():
            raise HTTPException(404, "sample not found")
        data, name = p.read_bytes(), sample
    else:
        raise HTTPException(400, "send a file or a sample name")
    pause = max(0, min(delay, 2000)) / 1000

    def stream():
        for kind, payload in run(data, name):
            yield dumps({"type": kind, "data": payload}) + "\n"
            if kind == "running":
                time.sleep(pause)  # pacing so a human can follow each stage

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@app.get("/api/runs")
def runs():
    out = []
    for r in db.runs():
        r = dict(r)
        r["reasons"] = json.loads(r["reasons"] or "[]")
        r.pop("result", None)
        out.append(r)
    return JSONResponse(json.loads(dumps(out)))


@app.get("/api/runs/{rid}")
def run_detail(rid: int):
    r = next((x for x in db.runs() if x["id"] == rid), None)
    if not r:
        raise HTTPException(404)
    stages = db.stages_for(rid)
    for s in stages:
        s["detail"] = json.loads(s["detail"])
    return JSONResponse(json.loads(dumps({"result": json.loads(r["result"]), "stages": stages, "filename": r["filename"]})))


@app.get("/api/master")
def master():
    vendors, pos = load_master()
    pos = pos.copy()
    pos["approved_in_app"] = pos.po_number.apply(db.approved_on_po)
    pos["remaining"] = pos.amount - pos.billed_so_far - pos.approved_in_app
    return JSONResponse(json.loads(dumps({"vendors": vendors.to_dict("records"), "pos": pos.to_dict("records")})))


@app.post("/api/reset")
def reset():
    db.reset()
    return {"ok": True}
