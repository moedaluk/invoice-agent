"""Stage 4 (validate), Stage 5 (match to vendor + PO) and Stage 6 (decide).

Everything here is plain, deterministic Python: same invoice in -> same decision out,
and every decision carries reasons a finance person can read.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from difflib import SequenceMatcher

import pandas as pd

from . import config as C
from . import db


def inr(x):
    if x is None:
        return "?"
    neg, x = x < 0, abs(x)
    whole, frac = f"{x:.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        g = []
        while len(head) > 2:
            g.insert(0, head[-2:]); head = head[:-2]
        if head:
            g.insert(0, head)
        whole = ",".join(g + [tail])
    return ("-" if neg else "") + "₹" + whole + ("" if frac == "00" else "." + frac)


def load_master():
    vendors = pd.read_csv(C.DATA_DIR / "vendors.csv", dtype=str)
    pos = pd.read_csv(C.DATA_DIR / "purchase_orders.csv", dtype={"po_number": str, "vendor_id": str})
    return vendors, pos


def parse_date(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


# ------------------------------------------------------------------ Stage 4: validate
def validate(ext: dict) -> list[dict]:
    f, conf = ext["fields"], ext["confidence"]
    checks = []

    def add(name, status, detail):
        checks.append({"check": name, "status": status, "detail": detail})

    for field in C.REQUIRED_FIELDS:
        v, c = f.get(field), conf.get(field, 0)
        label = field.replace("_", " ")
        if v in (None, ""):
            add(f"{label} present", "fail", f"No {label} found on the invoice.")
        elif c < C.MIN_FIELD_CONFIDENCE:
            add(f"{label} readable", "fail", f"{label.capitalize()} read as '{v}' but confidence is only {c:.0%}.")
        else:
            add(f"{label} present", "pass", f"{v} ({c:.0%} confidence)")

    items = f.get("line_items") or []
    sub, tax, tot = f.get("subtotal"), f.get("tax"), f.get("total")
    if items and sub is not None:
        s = sum((i.get("amount") or 0) for i in items)
        ok = abs(s - sub) <= C.MATH_TOLERANCE
        add("line items add up", "pass" if ok else "fail",
            f"{len(items)} line(s) sum to {inr(s)}; subtotal says {inr(sub)}.")
    if sub is not None and tax is not None and tot is not None:
        ok = abs(sub + tax - tot) <= C.MATH_TOLERANCE
        add("subtotal + tax = total", "pass" if ok else "fail",
            f"{inr(sub)} + {inr(tax)} = {inr(sub + tax)}; invoice total says {inr(tot)}.")
        if sub:
            rate = round(tax / sub * 100, 1)
            ok = any(abs(rate - r) < 0.6 for r in (0, 5, 12, 18, 28))
            add("tax rate is a valid GST slab", "pass" if ok else "warn", f"Effective tax rate {rate}%.")
    elif sub is None and tot is not None:
        add("subtotal present", "warn", "No pre-tax subtotal; PO comparison will use the total.")

    d = parse_date(f.get("invoice_date"))
    if f.get("invoice_date") and not d:
        add("date format", "fail", f"Could not understand date '{f.get('invoice_date')}'.")
    elif d and d > date.today():
        add("date not in future", "fail", f"Invoice is dated {d}, which is in the future.")
    elif d:
        add("date not in future", "pass", str(d))
    return checks


# ------------------------------------------------------------------ Stage 5: match
def invoice_key(num):
    """'INV-1001', 'inv 1001', 'INV/1001' -> 'INV1001' so formatting tricks can't create a second payment."""
    return re.sub(r"[^A-Z0-9]", "", (num or "").upper()) or None


def _sim(a, b):
    return SequenceMatcher(None, (a or "").lower(), (b or "").lower()).ratio()


def match(ext: dict) -> dict:
    f = ext["fields"]
    vendors, pos = load_master()
    out = {"vendor": None, "vendor_method": None, "po": None, "po_method": None, "po_candidates": [],
           "remaining_before": None, "duplicates": [], "suspected_duplicates": [], "invoice_key": invoice_key(f.get("invoice_number"))}

    # Vendor: GSTIN is the strongest identifier; fall back to fuzzy name.
    gstin = f.get("vendor_gstin")
    hit = vendors[vendors.gstin == gstin] if gstin else vendors.iloc[0:0]
    if len(hit):
        out["vendor"], out["vendor_method"] = hit.iloc[0].to_dict(), "GSTIN exact match"
    else:
        scored = sorted(((_sim(f.get("vendor_name"), n), i) for i, n in enumerate(vendors.name)), reverse=True)
        if scored and scored[0][0] >= 0.85:
            out["vendor"] = vendors.iloc[scored[0][1]].to_dict()
            out["vendor_method"] = f"name match ({scored[0][0]:.0%})"
    if not out["vendor"]:
        return out
    if gstin and out["vendor"]["gstin"] != gstin:
        out["gstin_mismatch"] = f"Invoice GSTIN {gstin} differs from vendor master {out['vendor']['gstin']}"

    vid = out["vendor"]["vendor_id"]

    def remaining(po_row):
        return float(po_row["amount"]) - float(po_row["billed_so_far"]) - db.approved_on_po(po_row["po_number"])

    amount = f.get("subtotal") if f.get("subtotal") is not None else f.get("total")
    po_num = f.get("po_number")
    if po_num:
        norm = "PO-" + re.sub(r"\D", "", po_num)
        hit = pos[pos.po_number == norm]
        if len(hit):
            row = hit.iloc[0].to_dict()
            out["po"], out["po_method"] = row, "PO number on invoice"
            out["remaining_before"] = remaining(row)
            out["po_wrong_vendor"] = row["vendor_id"] != vid
        else:
            out["po_method"] = f"PO {po_num} not found in procurement system"
    else:
        # No PO on the invoice: infer from this vendor's open POs that can absorb the amount.
        cands = []
        for _, r in pos[(pos.vendor_id == vid) & (pos.status == "open")].iterrows():
            rem = remaining(r)
            if amount is not None and rem > 0 and amount <= rem * (1 + C.AUTO_APPROVE_TOLERANCE):
                cands.append({**r.to_dict(), "remaining": rem})
        out["po_candidates"] = [c["po_number"] for c in cands]
        if len(cands) == 1:
            out["po"], out["po_method"] = cands[0], "inferred (only open PO for this vendor that fits the amount)"
            out["remaining_before"] = cands[0]["remaining"]
        elif len(cands) > 1:
            out["po_method"] = f"ambiguous: {len(cands)} open POs could fit"
        else:
            out["po_method"] = "no PO on invoice and none could be inferred"

    # Duplicates
    d_this = parse_date(f.get("invoice_date"))
    for p in db.prior_for_vendor(vid):
        if out["invoice_key"] and p["invoice_key"] == out["invoice_key"]:
            out["duplicates"].append(p)
        elif f.get("total") and p["total"] and abs(p["total"] - f["total"]) < 1:
            d_prev = parse_date(p["invoice_date"])
            if d_this and d_prev and abs((d_this - d_prev).days) <= C.DUPLICATE_WINDOW_DAYS:
                out["suspected_duplicates"].append(p)
    return out


# ------------------------------------------------------------------ Stage 6: decide
def decide(ext: dict, checks: list[dict], m: dict) -> dict:
    f = ext["fields"]
    reject, hold, notes = [], [], []
    amount = f.get("subtotal") if f.get("subtotal") is not None else f.get("total")

    v = m.get("vendor")
    if not v:
        reject.append(f"Vendor '{f.get('vendor_name')}' is not in the approved vendor master.")
    elif str(v.get("approved")).lower() != "yes":
        reject.append(f"{v['name']} exists but is NOT an approved vendor. Payment blocked until procurement approves them.")
    if m.get("gstin_mismatch"):
        hold.append(m["gstin_mismatch"] + ". Possible bank/identity fraud; verify with vendor.")

    for d in m.get("duplicates", []):
        if d["decision"] == "HOLD":
            hold.append(f"Same invoice '{f.get('invoice_number')}' is already waiting in the review queue (run #{d['id']}); "
                        "not creating a second payable.")
            continue
        reject.append(f"Duplicate: invoice '{f.get('invoice_number')}' matches '{d['invoice_number']}' "
                      f"already processed ({d['decision']}, run #{d['id']}).")
    for d in m.get("suspected_duplicates", []):
        hold.append(f"Possible duplicate: same vendor and same total {inr(f.get('total'))} as run #{d['id']} "
                    f"({d['invoice_number']}) within {C.DUPLICATE_WINDOW_DAYS} days.")

    for c in checks:
        if c["status"] == "fail":
            hold.append(c["detail"])
        elif c["status"] == "warn":
            notes.append(c["detail"])

    po = m.get("po")
    if v and not po:
        hold.append(f"No purchase order matched: {m.get('po_method')}"
                    + (f" ({', '.join(m['po_candidates'])})" if m.get("po_candidates") else "") + ".")
    elif po:
        if m.get("po_wrong_vendor"):
            reject.append(f"{po['po_number']} belongs to a different vendor ({po['vendor_id']}).")
        rem = m.get("remaining_before")
        if amount is not None and rem is not None:
            over = amount - rem
            if rem <= 0:
                reject.append(f"{po['po_number']} is already fully billed ({inr(float(po['amount']))}); "
                              f"this invoice of {inr(amount)} would be over-billing.")
            elif over > 0:
                pct = over / rem
                if pct <= C.AUTO_APPROVE_TOLERANCE:
                    notes.append(f"{inr(amount)} is {pct:.1%} over the remaining {inr(rem)} on {po['po_number']}; "
                                 f"within the {C.AUTO_APPROVE_TOLERANCE:.0%} auto-approve tolerance.")
                elif pct <= C.HOLD_TOLERANCE:
                    hold.append(f"{inr(amount)} is {pct:.1%} above the remaining {inr(rem)} on {po['po_number']} "
                                f"(tolerance {C.AUTO_APPROVE_TOLERANCE:.0%}). Needs a buyer to approve the difference of {inr(over)}.")
                else:
                    reject.append(f"{inr(amount)} is {pct:.1%} above the remaining {inr(rem)} on {po['po_number']}.")
            else:
                notes.append(f"Within PO: {inr(amount)} of {inr(rem)} remaining on {po['po_number']} "
                             f"(leaves {inr(rem - amount)}).")
        if "inferred" in (m.get("po_method") or ""):
            notes.append(f"PO not on invoice; matched to {po['po_number']} as the only open PO for this vendor that fits.")

    if reject:
        decision = "REJECT"
    elif hold:
        decision = "HOLD"
    else:
        decision = "APPROVE"

    vname = (v or {}).get("name") or f.get("vendor_name") or "vendor"
    if decision == "APPROVE":
        action = f"Schedule payment of {inr(f.get('total'))} (incl. GST) to {vname}. Book {inr(amount)} against {po['po_number']}."
    elif decision == "HOLD":
        action = "Route to AP reviewer with the reasons above. Nothing is paid until a human clears it."
    else:
        action = f"Do not pay. Send the note below to {vname} and log for audit."

    reasons = [("REJECT", r) for r in reject] + [("HOLD", r) for r in hold] + [("NOTE", r) for r in notes]
    vendor_note = None
    if decision != "APPROVE":
        asks = "\n".join(f"- {r}" for r in (reject + hold))
        vendor_note = (f"Subject: Invoice {f.get('invoice_number') or '(no number)'}: action needed\n\n"
                       f"Hello {vname} team,\n\nWe could not process this invoice yet because:\n{asks}\n\n"
                       f"Please reply with a corrected invoice or the missing details.\n\nThanks,\nAccounts Payable, Zenith Manufacturing")
    return {"decision": decision, "reasons": reasons, "next_action": action, "vendor_note": vendor_note,
            "payable": f.get("total") if decision == "APPROVE" else 0}
