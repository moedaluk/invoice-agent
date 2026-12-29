"""Invoice Decision Engine: live run view + dashboard.   Run:  streamlit run ui.py"""
import html
import json
import os
import time

import pandas as pd
import streamlit as st

from app import config as C
from app import db
from app.pipeline import STAGES, run
from app.rules import inr, load_master

st.set_page_config(page_title="Invoice Decision Engine", page_icon="🧾", layout="wide",
                   initial_sidebar_state="expanded")
try:  # Streamlit Cloud secrets -> env, so the LLM extractor can see them
    for _k in ("OPENAI_API_KEY", "LLM_MODEL", "OPENAI_BASE_URL"):
        if _k in st.secrets and not os.getenv(_k):
            os.environ[_k] = st.secrets[_k]
except Exception:
    pass

SAMPLES = sorted((C.ROOT / "samples").glob("*.pdf"))
LLM_ON = bool(os.getenv("OPENAI_API_KEY"))
TONE = {  # status -> (accent, soft background, text)
    "pass": ("#059669", "#ECFDF5", "#065F46"),
    "warn": ("#D97706", "#FFFBEB", "#92400E"),
    "fail": ("#DC2626", "#FEF2F2", "#991B1B"),
    "running": ("#4F46E5", "#EEF2FF", "#3730A3"),
    "waiting": ("#CBD5E1", "#F8FAFC", "#64748B"),
}
DECISION = {"APPROVE": ("pass", "Approved"), "HOLD": ("warn", "On hold"), "REJECT": ("fail", "Rejected")}
LEVEL = {"REJECT": ("fail", "Blocker"), "HOLD": ("warn", "Needs review"), "NOTE": ("running", "Note")}
e = html.escape

# ------------------------------------------------------------------ styles
st.markdown("""
<style>
#MainMenu, footer, header [data-testid="stToolbar"] {visibility:hidden;}
.block-container {padding-top:1.4rem; max-width:1400px;}
html, body, [class*="css"] {font-family: Inter, -apple-system, "Segoe UI", Roboto, sans-serif;}
.topbar {display:flex; justify-content:space-between; align-items:center; padding:18px 24px; border-radius:14px;
  background:linear-gradient(135deg,#0F172A 0%,#1E293B 60%,#312E81 100%); color:#fff; margin-bottom:18px;}
.topbar h1 {font-size:1.45rem; margin:0; font-weight:700; color:#fff; letter-spacing:-0.01em;}
.topbar p {margin:2px 0 0 0; color:#CBD5E1; font-size:0.88rem;}
.chip {display:inline-block; padding:4px 10px; border-radius:999px; font-size:0.75rem; font-weight:600;}
.panel {background:#fff; border:1px solid #E2E8F0; border-radius:14px; padding:18px 20px; margin-bottom:16px;
  box-shadow:0 1px 2px rgba(15,23,42,0.04);}
.panel h3 {font-size:0.8rem; text-transform:uppercase; letter-spacing:0.06em; color:#64748B; margin:0 0 12px 0; font-weight:600;}
.stepper {display:flex; gap:0; align-items:flex-start;}
.step {flex:1; position:relative; padding:0 8px; text-align:center;}
.step .dot {width:34px; height:34px; border-radius:50%; margin:0 auto 8px; display:flex; align-items:center;
  justify-content:center; font-weight:700; font-size:0.85rem; border:2px solid; position:relative; z-index:2; background:#fff;}
.step .line {position:absolute; top:16px; left:calc(50% + 20px); right:calc(-50% + 20px); height:2px; z-index:1;}
.step .name {font-weight:600; font-size:0.85rem; color:#0F172A;}
.step .sum {font-size:0.75rem; color:#475569; margin-top:4px; line-height:1.35; min-height:2.6em;}
.step .ms {font-size:0.68rem; color:#94A3B8; margin-top:2px;}
.decision {border-radius:14px; padding:20px 22px; border:1px solid; border-left:6px solid; margin-bottom:16px;}
.decision .label {font-size:1.6rem; font-weight:800; letter-spacing:-0.01em;}
.facts {display:grid; grid-template-columns:repeat(5,1fr); gap:12px; margin-top:14px;}
.fact .k {font-size:0.7rem; text-transform:uppercase; letter-spacing:0.05em; color:#64748B;}
.fact .v {font-size:0.95rem; font-weight:600; color:#0F172A; margin-top:2px;}
.next {margin-top:14px; padding:10px 14px; background:rgba(255,255,255,0.7); border-radius:10px; font-size:0.9rem; color:#0F172A;}
.reason {display:flex; gap:10px; align-items:flex-start; padding:10px 0; border-bottom:1px solid #F1F5F9; font-size:0.9rem; color:#1E293B;}
.reason:last-child {border-bottom:none;}
.kpi {background:#fff; border:1px solid #E2E8F0; border-radius:14px; padding:16px 18px;}
.kpi .k {font-size:0.75rem; color:#64748B; text-transform:uppercase; letter-spacing:0.05em;}
.kpi .v {font-size:1.6rem; font-weight:800; color:#0F172A; margin-top:4px;}
.kpi .s {font-size:0.75rem; color:#94A3B8;}
.rule {font-size:0.82rem; color:#334155; padding:6px 0; border-bottom:1px dashed #E2E8F0;}
section[data-testid="stSidebar"] {background:#F8FAFC;}
</style>
""", unsafe_allow_html=True)


def chip(text, status):
    a, bg, fg = TONE[status]
    return f"<span class='chip' style='background:{bg};color:{fg};border:1px solid {a}33'>{e(text)}</span>"


def stepper_html(states):
    parts = []
    for i, (status, summary, ms) in enumerate(states):
        a, bg, fg = TONE[status]
        mark = {"pass": "✓", "warn": "!", "fail": "✕", "running": "…", "waiting": str(i + 1)}[status]
        line = "" if i == len(states) - 1 else \
            f"<div class='line' style='background:{TONE['pass'][0] if status in ('pass','warn') else '#E2E8F0'}'></div>"
        parts.append(
            f"<div class='step'>{line}<div class='dot' style='border-color:{a};color:{a};background:{bg}'>{mark}</div>"
            f"<div class='name'>{e(STAGES[i])}</div><div class='sum'>{e(summary)}</div>"
            f"<div class='ms'>{'' if ms is None else f'{ms} ms'}</div></div>")
    return f"<div class='panel'><h3>Pipeline</h3><div class='stepper'>{''.join(parts)}</div></div>"


def decision_html(res):
    status, label = DECISION[res["decision"]]
    a, bg, fg = TONE[status]
    f, m = res.get("fields", {}), res.get("match", {})
    po = (m.get("po") or {}).get("po_number") or "None matched"
    facts = [("Vendor", f.get("vendor_name") or "Unknown"), ("Invoice no.", f.get("invoice_number") or "Missing"),
             ("Purchase order", po), ("Invoice total", inr(f.get("total"))),
             ("Payable now", inr(res.get("payable") or 0))]
    grid = "".join(f"<div class='fact'><div class='k'>{k}</div><div class='v'>{e(str(v))}</div></div>" for k, v in facts)
    return (f"<div class='decision' style='background:{bg};border-color:{a}55;border-left-color:{a}'>"
            f"<div style='display:flex;justify-content:space-between;align-items:center'>"
            f"<div class='label' style='color:{fg}'>{label}</div>"
            f"<div style='color:#64748B;font-size:0.8rem'>Run #{res.get('run_id', '')} · {res.get('duration_ms', 0)} ms</div></div>"
            f"<div class='facts'>{grid}</div>"
            f"<div class='next'><b>Next action:</b> {e(res['next_action'])}</div></div>")


def reasons_html(reasons):
    if not reasons:
        return ""
    rows = "".join(f"<div class='reason'>{chip(LEVEL[l][1], LEVEL[l][0])}<div>{e(r)}</div></div>" for l, r in reasons)
    return f"<div class='panel'><h3>Why this decision</h3>{rows}</div>"


def show_result(res, stages):
    st.markdown(decision_html(res), unsafe_allow_html=True)
    st.markdown(reasons_html(res["reasons"]), unsafe_allow_html=True)
    d = {s["name"]: (s["detail"] if isinstance(s["detail"], (dict, list)) else json.loads(s["detail"])) for s in stages}
    tabs = st.tabs(["Extracted data", "Validation checks", "Vendor & PO match", "Source text", "Vendor message"])
    with tabs[0]:
        x = d.get("Extract fields")
        if x:
            fl, cf = x["fields"], x["confidence"]
            rows = [{"Field": k.replace("_", " ").capitalize(), "Value": "" if fl.get(k) is None else str(fl.get(k)),
                     "Confidence": cf.get(k, 0)} for k in
                    ["vendor_name", "vendor_gstin", "invoice_number", "invoice_date", "po_number", "subtotal", "tax", "total"]]
            st.caption(f"Extractor: {x['extractor']}" + (f"  ·  Cross-check: {x['cross_check']}" if x.get("cross_check") else ""))
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch",
                         column_config={"Confidence": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1)})
            if fl.get("line_items"):
                st.markdown("**Line items**")
                st.dataframe(pd.DataFrame(fl["line_items"]).rename(columns=str.capitalize), hide_index=True, width="stretch")
    with tabs[1]:
        v = d.get("Validate")
        if v:
            vdf = pd.DataFrame(v).rename(columns={"check": "Check", "status": "Result", "detail": "Detail"})
            vdf["Result"] = vdf["Result"].map({"pass": "Pass", "warn": "Warning", "fail": "Fail"})
            st.dataframe(vdf, hide_index=True, width="stretch")
    with tabs[2]:
        m = d.get("Match vendor & PO") or {}
        if m:
            v, po = m.get("vendor") or {}, m.get("po") or {}
            c1, c2 = st.columns(2)
            c1.markdown(f"**Vendor**  \n{v.get('name', 'Not found')}  \n"
                        f"<span style='color:#64748B'>{m.get('vendor_method') or ''} · approved: {v.get('approved', 'n/a')}</span>",
                        unsafe_allow_html=True)
            c2.markdown(f"**Purchase order**  \n{po.get('po_number', 'None')}  \n"
                        f"<span style='color:#64748B'>{m.get('po_method') or ''}"
                        + (f" · remaining before this invoice {inr(m.get('remaining_before'))}" if m.get("remaining_before") is not None else "")
                        + "</span>", unsafe_allow_html=True)
            dups = m.get("duplicates", []) + m.get("suspected_duplicates", [])
            if dups:
                st.markdown("**Possible duplicates found**")
                st.dataframe(pd.DataFrame(dups), hide_index=True, width="stretch")
    with tabs[3]:
        r = d.get("Read text")
        if r:
            st.caption(f"Method: {r.get('method')} · {r.get('pages')} page(s)")
            st.code(r.get("text", "")[:4000], language=None)
    with tabs[4]:
        if res.get("vendor_note"):
            st.caption("Drafted automatically. A person reviews and sends it; nothing is sent by the system.")
            st.code(res["vendor_note"], language=None)
        else:
            st.caption("No message needed: the invoice was approved.")


# ------------------------------------------------------------------ header
mode = chip("LLM + rules cross-check", "running") if LLM_ON else chip("Rule-based extraction", "waiting")
st.markdown(f"""<div class='topbar'><div><h1>Invoice Decision Engine</h1>
<p>Accounts payable automation · invoice PDF in, reasoned decision out</p></div><div>{mode}</div></div>""",
            unsafe_allow_html=True)

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.markdown("### Controls")
    run_all = st.button("Run full demo", type="primary", width="stretch",
                        help="Resets history, then processes all sample invoices in order")
    if st.button("Reset history and PO balances", width="stretch"):
        db.reset(); st.session_state.pop("last", None); st.rerun()
    st.markdown("### Decision policy")
    rules = [f"Within PO balance or ≤ {C.AUTO_APPROVE_TOLERANCE:.0%} over: <b>approve</b>",
             f"{C.AUTO_APPROVE_TOLERANCE:.0%} to {C.HOLD_TOLERANCE:.0%} over: <b>hold for buyer</b>",
             f"Over {C.HOLD_TOLERANCE:.0%}, PO fully billed: <b>reject</b>",
             "Unknown or unapproved vendor: <b>reject</b>",
             "Exact duplicate already paid: <b>reject</b>",
             f"Missing field or confidence < {C.MIN_FIELD_CONFIDENCE:.0%}: <b>hold</b>",
             "Totals don't add up: <b>hold</b>",
             f"Same vendor and total within {C.DUPLICATE_WINDOW_DAYS} days: <b>hold</b>"]
    st.markdown("".join(f"<div class='rule'>{r}</div>" for r in rules), unsafe_allow_html=True)
    st.caption("AI only reads the invoice. These rules make every money decision, so results are consistent and explainable.")

tab_run, tab_dash, tab_data = st.tabs(["Process invoice", "Dashboard", "Vendors & purchase orders"])

# ------------------------------------------------------------------ live run view
with tab_run:
    c1, c2, c3 = st.columns([3, 3, 1.2], vertical_alignment="bottom")
    up = c1.file_uploader("Upload invoice (PDF)", type=["pdf"])
    pick = c2.selectbox("Or choose a sample invoice", ["Select a sample…"] + [p.name for p in SAMPLES])
    go = c3.button("Process", type="primary", width="stretch", disabled=not (up or pick != "Select a sample…"))

    def execute(data, name, slow=0.35, compact=False):
        st.markdown(f"<div style='color:#64748B;font-size:0.85rem;margin:6px 0'>Processing <b style='color:#0F172A'>{e(name)}</b></div>",
                    unsafe_allow_html=True)
        ph = st.empty()
        states = [("waiting", "Waiting", None) for _ in STAGES]
        ph.markdown(stepper_html(states), unsafe_allow_html=True)
        stages, res = [], None
        for kind, p in run(data, name):
            if kind == "running":
                states[p["idx"]] = ("running", "Running…", None)
                ph.markdown(stepper_html(states), unsafe_allow_html=True)
                time.sleep(slow)
            elif kind == "stage":
                stages.append(p)
                states[p["idx"]] = (p["status"], p["summary"], p["ms"])
                ph.markdown(stepper_html(states), unsafe_allow_html=True)
            else:
                res = p
        return res, stages

    if run_all:
        db.reset()
        results = []
        for p in SAMPLES:
            res, _ = execute(p.read_bytes(), p.name, slow=0.1)
            results.append({"Invoice": p.name, "Decision": DECISION[res["decision"]][1],
                            "Main reason": res["reasons"][0][1] if res["reasons"] else ""})
        st.markdown("<div class='panel'><h3>Demo summary</h3></div>", unsafe_allow_html=True)
        st.dataframe(pd.DataFrame(results), hide_index=True, width="stretch")
        st.success("Demo complete. Open the Dashboard tab for history and totals.")
    elif go:
        data, name = (up.getvalue(), up.name) if up else ((C.ROOT / "samples" / pick).read_bytes(), pick)
        res, stages = execute(data, name)
        st.session_state["last"] = (res, stages)
        show_result(res, stages)
    elif "last" in st.session_state:
        res, stages = st.session_state["last"]
        st.markdown(stepper_html([(s["status"], s["summary"], s["ms"]) for s in stages]), unsafe_allow_html=True)
        show_result(res, stages)
    else:
        st.markdown("<div class='panel'><h3>Get started</h3><div style='color:#334155;font-size:0.92rem'>"
                    "Upload an invoice PDF or choose a sample, then press <b>Process</b>. "
                    "Each of the six stages updates live as it runs.<br><br>"
                    "<b>Suggested order:</b> 01 → 02 → 03 → 04 → 05. Later invoices build on earlier history "
                    "(PO balances, duplicate checks).</div></div>", unsafe_allow_html=True)

# ------------------------------------------------------------------ dashboard
with tab_dash:
    runs = db.runs()
    if not runs:
        st.markdown("<div class='panel'><h3>Dashboard</h3><div style='color:#64748B'>No invoices processed yet.</div></div>",
                    unsafe_allow_html=True)
    else:
        df = pd.DataFrame(runs)
        n = len(df)
        cnt = {d: int((df.decision == d).sum()) for d in DECISION}
        approved_amt = df.loc[df.decision == "APPROVE", "total"].sum()
        kpis = [("Invoices processed", str(n), f"avg {df.duration_ms.mean()/1000:.1f} s each"),
                ("Approved", str(cnt["APPROVE"]), f"{cnt['APPROVE']/n:.0%} straight-through"),
                ("On hold", str(cnt["HOLD"]), "awaiting a reviewer"),
                ("Rejected", str(cnt["REJECT"]), "blocked before payment"),
                ("Approved value", inr(approved_amt), "incl. GST")]
        cols = st.columns(5)
        for c, (k, v, s) in zip(cols, kpis):
            c.markdown(f"<div class='kpi'><div class='k'>{k}</div><div class='v'>{v}</div><div class='s'>{s}</div></div>",
                       unsafe_allow_html=True)
        st.write("")
        df["Main reason"] = df.reasons.apply(lambda r: (json.loads(r) or [[None, ""]])[0][1])
        df["Decision"] = df.decision.map(lambda d: DECISION[d][1])
        table = df[["id", "created_at", "filename", "vendor_name", "invoice_number", "po_number", "total", "Decision", "Main reason"]]
        table = table.rename(columns={"id": "Run", "created_at": "Processed at", "filename": "File", "vendor_name": "Vendor",
                                      "invoice_number": "Invoice no.", "po_number": "PO", "total": "Total (₹)"})
        f1, f2 = st.columns([2, 3])
        filt = f1.multiselect("Filter by decision", ["Approved", "On hold", "Rejected"], default=["Approved", "On hold", "Rejected"])
        q = f2.text_input("Search vendor or invoice", "")
        view = table[table.Decision.isin(filt)]
        if q:
            view = view[view.apply(lambda r: q.lower() in f"{r['Vendor']} {r['Invoice no.']}".lower(), axis=1)]

        def tint(v):
            return {"Approved": "background-color:#ECFDF5;color:#065F46;font-weight:600",
                    "On hold": "background-color:#FFFBEB;color:#92400E;font-weight:600",
                    "Rejected": "background-color:#FEF2F2;color:#991B1B;font-weight:600"}.get(v, "")

        st.dataframe(view.style.map(tint, subset=["Decision"]).format({"Total (₹)": lambda x: inr(x) if pd.notna(x) else ""}),
                     hide_index=True, width="stretch")
        st.markdown("<div class='panel' style='margin-top:12px'><h3>Run detail</h3></div>", unsafe_allow_html=True)
        rid = st.selectbox("Open a run", df.id.tolist(),
                           format_func=lambda i: f"Run #{i} · {df.set_index('id').loc[i, 'filename']}", label_visibility="collapsed")
        if rid:
            r = df.set_index("id").loc[rid]
            stg = db.stages_for(int(rid))
            st.markdown(stepper_html([(s["status"], s["summary"], s["ms"]) for s in stg]), unsafe_allow_html=True)
            show_result(json.loads(r.result), stg)

# ------------------------------------------------------------------ reference data
with tab_data:
    vendors, pos = load_master()
    st.markdown("<div class='panel'><h3>Vendor master</h3></div>", unsafe_allow_html=True)
    st.dataframe(vendors.rename(columns={"vendor_id": "Vendor ID", "name": "Name", "gstin": "GSTIN", "approved": "Approved"}),
                 hide_index=True, width="stretch")
    st.markdown("<div class='panel'><h3>Purchase orders · live balance</h3></div>", unsafe_allow_html=True)
    pos = pos.copy()
    pos["approved_in_app"] = pos.po_number.apply(db.approved_on_po)
    pos["remaining"] = pos.amount - pos.billed_so_far - pos.approved_in_app
    pos["used"] = ((pos.amount - pos.remaining) / pos.amount).clip(0, 1)
    st.dataframe(pos[["po_number", "vendor_id", "amount", "billed_so_far", "approved_in_app", "remaining", "used", "status", "issued_on"]]
                 .rename(columns={"po_number": "PO", "vendor_id": "Vendor", "amount": "PO amount (₹, pre-tax)",
                                  "billed_so_far": "Billed before", "approved_in_app": "Approved here",
                                  "remaining": "Remaining (₹)", "used": "Utilised", "status": "Status", "issued_on": "Issued"}),
                 hide_index=True, width="stretch",
                 column_config={"Utilised": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1)})
    st.caption("PO amounts are pre-tax. Invoices are matched on their subtotal, so GST never looks like over-billing.")
