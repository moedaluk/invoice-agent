"""Generate realistic test invoices in 3 vendor layouts + 1 scanned image PDF.

Run:  python scripts/make_invoices.py
"""
from pathlib import Path
import random

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.lib import colors

OUT = Path(__file__).resolve().parent.parent / "samples"
OUT.mkdir(exist_ok=True)
W, H = A4


def inr(x: float) -> str:
    """Indian digit grouping: 118000 -> 1,18,000.00"""
    neg = x < 0
    x = abs(x)
    whole, frac = f"{x:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + frac


# ---------------- Layout A: classic table (Acme / Orion / Shadow) ----------------
def layout_a(path, v, inv):
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFillColor(colors.HexColor("#1f3b73"))
    c.rect(0, H - 90, W, 90, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(40, H - 50, v["name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 68, f"GSTIN: {v['gstin']}   |   {v['addr']}")
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, H - 130, "TAX INVOICE")
    c.setFont("Helvetica", 10)
    y = H - 155
    if inv.get("number"):
        c.drawString(40, y, f"Invoice No: {inv['number']}"); y -= 15
    if inv.get("date"):
        c.drawString(40, y, f"Invoice Date: {inv['date']}"); y -= 15
    if inv.get("po"):
        c.drawString(40, y, f"PO Number: {inv['po']}"); y -= 15
    c.drawString(330, H - 155, "Bill To: Zenith Manufacturing Ltd")
    c.drawString(330, H - 170, "Plot 14, Peenya Industrial Area, Bengaluru")
    y = H - 230
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, "Description"); c.drawString(320, y, "Qty"); c.drawString(380, y, "Rate"); c.drawRightString(550, y, "Amount")
    c.line(40, y - 5, 555, y - 5)
    c.setFont("Helvetica", 10)
    y -= 22
    for d, q, r in inv["lines"]:
        c.drawString(40, y, d); c.drawString(320, y, str(q)); c.drawString(380, y, inr(r)); c.drawRightString(550, y, inr(q * r))
        y -= 18
    c.line(300, y, 555, y); y -= 18
    sub = inv.get("subtotal_override", sum(q * r for _, q, r in inv["lines"]))
    tax = round(sub * 0.18, 2)
    total = inv.get("total_override", sub + tax)
    c.drawString(320, y, "Subtotal"); c.drawRightString(550, y, inr(sub)); y -= 16
    c.drawString(320, y, "GST @ 18%"); c.drawRightString(550, y, inr(tax)); y -= 16
    c.setFont("Helvetica-Bold", 11)
    c.drawString(320, y, "Grand Total (INR)"); c.drawRightString(550, y, inr(total))
    c.setFont("Helvetica", 8)
    c.drawString(40, 60, "Payment terms: Net 30. Bank: HDFC Bank, A/C 50200012345678, IFSC HDFC0000123")
    c.save()


# ---------------- Layout B: logistics style, labels on the right ----------------
def layout_b(path, v, inv):
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("Helvetica-Bold", 24)
    c.setFillColor(colors.HexColor("#0a7d8c"))
    c.drawString(40, H - 60, v["name"].upper())
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 76, v["addr"]); c.drawString(40, H - 88, f"GST Reg: {v['gstin']}")
    c.setFont("Helvetica-Bold", 12)
    c.drawRightString(555, H - 60, "INVOICE")
    c.setFont("Helvetica", 10)
    c.drawRightString(555, H - 78, f"Bill # {inv['number']}")
    c.drawRightString(555, H - 92, f"Dated {inv['date']}")
    c.drawRightString(555, H - 106, f"Purchase Order: {inv['po']}")
    c.drawString(40, H - 130, "Customer: Zenith Manufacturing Ltd, Bengaluru")
    y = H - 170
    c.setFillColor(colors.HexColor("#e6f4f5")); c.rect(38, y - 6, 520, 20, fill=1, stroke=0); c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(44, y, "Service"); c.drawRightString(550, y, "Charges")
    c.setFont("Helvetica", 10); y -= 24
    for d, q, r in inv["lines"]:
        c.drawString(44, y, f"{d} (x{q} @ {inr(r)})"); c.drawRightString(550, y, inr(q * r)); y -= 18
    sub = sum(q * r for _, q, r in inv["lines"])
    tax = round(sub * 0.18, 2)
    y -= 10
    c.drawString(360, y, "Taxable Value"); c.drawRightString(550, y, inr(sub)); y -= 16
    c.drawString(360, y, "IGST 18%"); c.drawRightString(550, y, inr(tax)); y -= 18
    c.setFont("Helvetica-Bold", 12)
    c.drawString(360, y, "Amount Due"); c.drawRightString(550, y, inr(sub + tax))
    c.save()


# ---------------- Layout C: SaaS style, compact ----------------
def layout_c(path, v, inv, scanned=False):
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(40, H - 60, v["name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 74, f"{v['addr']} | GSTIN {v['gstin']}")
    c.setFont("Helvetica", 11)
    y = H - 120
    rows = [("Invoice Number", inv.get("number")), ("Issue Date", inv.get("date")), ("Your Ref", inv.get("po"))]
    for k, val in rows:
        if val:
            c.drawString(40, y, f"{k}: {val}"); y -= 18
    y -= 20
    c.setFont("Helvetica-Bold", 11); c.drawString(40, y, "Item"); c.drawRightString(550, y, "Amount (INR)"); y -= 6
    c.line(40, y, 555, y); y -= 18
    c.setFont("Helvetica", 11)
    for d, q, r in inv["lines"]:
        c.drawString(40, y, f"{d} - {q} x {inr(r)}"); c.drawRightString(550, y, inr(q * r)); y -= 18
    sub = sum(q * r for _, q, r in inv["lines"])
    tax = round(sub * 0.18, 2)
    y -= 8
    c.drawString(350, y, "Subtotal"); c.drawRightString(550, y, inr(sub)); y -= 18
    c.drawString(350, y, "Tax (GST 18%)"); c.drawRightString(550, y, inr(tax)); y -= 20
    c.setFont("Helvetica-Bold", 13)
    c.drawString(350, y, "TOTAL"); c.drawRightString(550, y, inr(sub + tax))
    c.save()


def to_scanned(pdf_path: Path, blur=0.8):
    """Turn a clean PDF into an image-only 'scan' (no text layer)."""
    from pdf2image import convert_from_path
    from PIL import ImageFilter
    img = convert_from_path(str(pdf_path), dpi=150)[0].convert("L")
    img = img.rotate(0.7, expand=True, fillcolor=255).filter(ImageFilter.GaussianBlur(blur))
    img.save(str(pdf_path), "PDF", resolution=150)


V = {
    "acme": {"name": "Acme Steel Pvt Ltd", "gstin": "29AABCA1234F1Z5", "addr": "No. 8, Hosur Road, Bengaluru 560068"},
    "blue": {"name": "BlueWave Logistics", "gstin": "27AACCB5678G1Z2", "addr": "Unit 3, Bhiwandi, Thane 421302"},
    "nimbus": {"name": "Nimbus Cloud Services", "gstin": "36AADCN9012H1Z8", "addr": "HITEC City, Hyderabad 500081"},
    "orion": {"name": "Orion Office Supplies", "gstin": "29AAECO3456J1Z1", "addr": "Jayanagar 4th Block, Bengaluru 560011"},
    "shadow": {"name": "Shadow Traders", "gstin": "07AAFCS7890K1Z4", "addr": "Chandni Chowk, Delhi 110006"},
}

if __name__ == "__main__":
    random.seed(7)
    # Happy path
    layout_a(OUT / "01_happy_acme.pdf", V["acme"], {"number": "INV-1001", "date": "2026-12-10", "po": "PO-1001",
             "lines": [("MS Steel Plates 6mm", 40, 1500.0), ("TMT Bars Fe500 (bundle)", 20, 2000.0)]})
    # Split billing across one PO (60k + 40k, then an over-bill of 10k)
    layout_b(OUT / "02_split_part1_bluewave.pdf", V["blue"], {"number": "BW/26/0451", "date": "2026-12-08", "po": "PO-1002",
             "lines": [("FTL Freight Bengaluru-Pune", 3, 20000.0)]})
    layout_b(OUT / "03_split_part2_bluewave.pdf", V["blue"], {"number": "BW/26/0467", "date": "2026-12-15", "po": "PO-1002",
             "lines": [("FTL Freight Bengaluru-Pune", 2, 20000.0)]})
    layout_b(OUT / "04_split_overbill_bluewave.pdf", V["blue"], {"number": "BW/26/0489", "date": "2026-12-22", "po": "PO-1002",
             "lines": [("Detention charges", 1, 10000.0)]})
    # Hidden duplicate of 01 (same invoice, different number formatting)
    layout_a(OUT / "05_duplicate_acme.pdf", V["acme"], {"number": "inv 1001", "date": "2026-12-10", "po": "PO-1001",
             "lines": [("MS Steel Plates 6mm", 40, 1500.0), ("TMT Bars Fe500 (bundle)", 20, 2000.0)]})
    # Missing PO number -> inferred from vendor + amount
    layout_c(OUT / "06_missing_po_nimbus.pdf", V["nimbus"], {"number": "NCS-2026-0912", "date": "2026-12-12", "po": None,
             "lines": [("Managed Kubernetes (Dec)", 1, 30000.0), ("Object Storage 5 TB", 1, 15000.0)]})
    # 6% over PO -> hold
    layout_a(OUT / "07_over_tolerance_orion.pdf", V["orion"], {"number": "OOS-7781", "date": "2026-12-14", "po": "PO-1004",
             "lines": [("Ergonomic Chairs", 10, 4200.0), ("Standing Desk Converter", 4, 2750.0)]})
    # Vendor not approved -> reject
    layout_a(OUT / "08_unapproved_vendor_shadow.pdf", V["shadow"], {"number": "ST-0099", "date": "2026-12-16", "po": "PO-1006",
             "lines": [("Packaging material", 100, 200.0)]})
    # Scanned image PDF -> OCR path
    p = OUT / "09_scanned_nimbus.pdf"
    layout_c(p, V["nimbus"], {"number": "NCS-2026-0950", "date": "2026-12-18", "po": "PO-1005",
             "lines": [("GPU Compute Hours", 50, 600.0)]})
    to_scanned(p)
    # Missing invoice number and date -> hold
    layout_a(OUT / "10_missing_fields_orion.pdf", V["orion"], {"number": None, "date": None, "po": "PO-1004",
             "lines": [("Printer Toner", 5, 1800.0)]})
    # Arithmetic doesn't add up -> hold
    layout_a(OUT / "11_math_mismatch_acme.pdf", V["acme"], {"number": "INV-1044", "date": "2026-12-20", "po": "PO-1007",
             "lines": [("Angle Iron 50x50", 10, 900.0)], "total_override": 12620.0})
    print("Wrote", len(list(OUT.glob('*.pdf'))), "invoices to", OUT)
