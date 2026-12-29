"""Stage 2 (read text) and Stage 3 (extract fields).

Design choice: AI *reads* the invoice, plain rules *decide*. Extraction uses an LLM
when OPENAI_API_KEY is set, and a deterministic rule-based parser otherwise. When both
run, they cross-check each other: disagreement lowers confidence instead of guessing.
"""
from __future__ import annotations

import io
import json
import os
import re
from statistics import mean

import pdfplumber

AMT = r"([\d,]+\.\d{2})"
FIELDS = ["vendor_name", "vendor_gstin", "invoice_number", "invoice_date", "po_number",
          "subtotal", "tax", "total", "currency"]


def to_num(s):
    if s is None:
        return None
    try:
        return float(str(s).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return None


# ---------------------------------------------------------------- Stage 2: read text
def read_text(pdf_bytes: bytes) -> dict:
    """Returns {text, method, pages, line_conf}. Uses OCR if the PDF has no text layer."""
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        pages = len(pdf.pages)
        text = "\n".join((p.extract_text() or "") for p in pdf.pages).strip()
    if len(text) >= 40:
        return {"text": text, "method": "pdf-text-layer", "pages": pages, "line_conf": {}, "ocr_mean_conf": None}

    # Scanned / image-only PDF -> OCR
    import pytesseract
    from pdf2image import convert_from_bytes
    lines: dict[tuple, list] = {}
    for pi, img in enumerate(convert_from_bytes(pdf_bytes, dpi=300)):
        d = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
        for i, w in enumerate(d["text"]):
            if not w.strip():
                continue
            key = (pi, d["block_num"][i], d["par_num"][i], d["line_num"][i])
            lines.setdefault(key, []).append((w, float(d["conf"][i])))
    out_lines, line_conf = [], {}
    for key in sorted(lines):
        words = lines[key]
        line = " ".join(w for w, _ in words)
        out_lines.append(line)
        line_conf[line] = mean(c for _, c in words) / 100.0
    all_conf = [c for ws in lines.values() for _, c in ws]
    return {"text": "\n".join(out_lines), "method": "ocr-tesseract", "pages": pages,
            "line_conf": line_conf, "ocr_mean_conf": round(mean(all_conf) / 100.0, 3) if all_conf else 0.0}


# ---------------------------------------------------------------- Stage 3a: rule parser
PATTERNS = {
    "invoice_number": r"(?:Invoice\s*No\.?|Invoice\s*Number|Bill\s*#|Bill\s*No\.?)\s*[:#]?\s*([A-Za-z]{2,5}\s\d{2,}|[A-Za-z0-9][A-Za-z0-9/\-]{2,})",
    "invoice_date": r"(?:Invoice\s*Date|Dated|Issue\s*Date|Date)\s*:?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})",
    "po_number": r"(?:PO\s*Number|Purchase\s*Order|Your\s*Ref|PO\s*No\.?)\s*[:#]?\s*(PO[\s\-]?\d{3,})",
    "vendor_gstin": r"(?:GSTIN|GST\s*Reg)\s*:?\s*(\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]{3})",
    "subtotal": r"(?:Sub\s*total|Taxable\s*Value)\s*" + AMT,
    "tax": r"^(?:Tax|GST|IGST|CGST|SGST)\b[^\n\d]*(?:\d+\s*%\)?)?\s*" + AMT + r"\s*$",
    "total": r"(?:Grand\s*Total[^\n\d]*|Amount\s*Due|^TOTAL|Total\s*Payable)\s*" + AMT,
}


def _line_conf_for(value: str, read: dict) -> float:
    """Confidence of a field = OCR confidence of the line it was read from (1.0 for text PDFs)."""
    if read["method"] != "ocr-tesseract":
        return 0.98
    for line, c in read["line_conf"].items():
        if value and value in line:
            return round(c, 3)
    return 0.5


def rule_extract(read: dict) -> dict:
    text = read["text"]
    fields, conf = {}, {}
    for f, pat in PATTERNS.items():
        m = re.search(pat, text, flags=re.IGNORECASE | re.MULTILINE)
        raw = m.group(1).strip() if m else None
        conf[f] = _line_conf_for(raw, read) if raw else 0.0
        fields[f] = to_num(raw) if f in ("subtotal", "tax", "total") else raw
    lines = [l for l in text.splitlines() if l.strip()]
    fields["vendor_name"] = lines[0].strip() if lines else None
    conf["vendor_name"] = _line_conf_for(fields["vendor_name"], read) * 0.95 if lines else 0.0
    fields["currency"] = "INR" if re.search(r"INR|₹|GST", text) else None
    conf["currency"] = 0.9 if fields["currency"] else 0.0
    fields["line_items"] = _line_items(lines)
    return {"fields": fields, "confidence": conf, "extractor": "rules"}


def _line_items(lines):
    items, inside = [], False
    for l in lines:
        low = l.lower()
        if not inside and (("amount" in low and ("description" in low or "item" in low)) or ("service" in low and "charges" in low)):
            inside = True
            continue
        if inside:
            if re.match(r"\s*(sub\s*total|taxable value)", low):
                break
            m = re.match(r"^(.+?)\s+" + AMT + r"\s*$", l)
            if m and not set(m.group(1).strip()) <= set("-_ "):
                items.append({"description": m.group(1).strip(), "amount": to_num(m.group(2))})
    return items


# ---------------------------------------------------------------- Stage 3b: LLM parser
LLM_PROMPT = """You extract data from Indian vendor invoices. Return ONLY JSON with keys:
vendor_name, vendor_gstin, invoice_number, invoice_date (YYYY-MM-DD), po_number,
line_items (list of {description, amount}), subtotal (pre-tax number), tax (number),
total (number), currency, and confidence (object mapping each field name to 0..1).
Use null for anything not present. NEVER invent a value: if a field is missing or unreadable, null + confidence 0.
Numbers must be plain numbers without commas.

INVOICE TEXT:
"""


def llm_extract(read: dict) -> dict | None:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    import requests
    base = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model = os.getenv("LLM_MODEL", "gpt-4o-mini")
    r = requests.post(f"{base}/chat/completions", timeout=60,
                      headers={"Authorization": f"Bearer {key}"},
                      json={"model": model, "temperature": 0,
                            "response_format": {"type": "json_object"},
                            "messages": [{"role": "user", "content": LLM_PROMPT + read["text"][:12000]}]})
    r.raise_for_status()
    data = json.loads(r.json()["choices"][0]["message"]["content"])
    conf = data.pop("confidence", {}) or {}
    fields = {f: data.get(f) for f in FIELDS}
    for f in ("subtotal", "tax", "total"):
        fields[f] = to_num(fields[f])
    fields["line_items"] = data.get("line_items") or []
    conf = {f: float(conf.get(f, 0.9 if fields.get(f) is not None else 0.0)) for f in FIELDS}
    return {"fields": fields, "confidence": conf, "extractor": f"llm:{model}"}


def extract(read: dict) -> dict:
    rules = rule_extract(read)
    try:
        llm = llm_extract(read)
    except Exception as e:  # LLM down -> keep going on rules, and say so
        llm = None
        rules["warning"] = f"LLM extraction failed ({type(e).__name__}); used rule-based parser."
    if not llm:
        return rules
    if read["method"] == "ocr-tesseract":
        # An LLM can't be more sure than the OCR text it read.
        for f in FIELDS:
            cap = rules["confidence"].get(f) or read.get("ocr_mean_conf") or 0.5
            llm["confidence"][f] = min(llm["confidence"].get(f, 0.0), cap)
    # Cross-check money fields. Disagreement = low confidence -> human review, never a guess.
    disagreements = []
    for f in ("subtotal", "total", "invoice_number", "po_number"):
        a, b = llm["fields"].get(f), rules["fields"].get(f)
        if a is not None and b is not None and str(a).replace(" ", "").lower() != str(b).replace(" ", "").lower():
            if not (isinstance(a, float) and isinstance(b, float) and abs(a - b) < 1):
                llm["confidence"][f] = min(llm["confidence"][f], 0.5)
                disagreements.append(f"{f}: LLM={a} vs rules={b}")
    llm["cross_check"] = disagreements or "LLM and rule parser agree on money fields"
    return llm
