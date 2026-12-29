"""Invoice → Decision: live run view + dashboard.   Run:  streamlit run ui.py"""
import json
import time
from pathlib import Path

import pandas as pd
import streamlit as st

from app import config as C
from app import db
from app.pipeline import STAGES, run
from app.rules import inr, load_master

st.set_page_config(page_title="Invoice → Decision", page_icon="🧾", layout="wide")
try:  # Streamlit Cloud secrets -> env, so the LLM extractor can see them
    import os
    for _k in ("OPENAI_API_KEY", "LLM_MODEL", "OPENAI_BASE_URL"):
        if _k in st.secrets and not os.getenv(_k):
            os.environ[_k] = st.secrets[_k]
except Exception:
    pass
SAMPLES = sorted((C.ROOT / "samples").glob("*.pdf"))
COLOR = {"pass": "#16a34a", "warn": "#d97706", "fail": "#dc2626", "running": "#2563eb", "waiting": "#9ca3af"}
ICON = {"pass": "✓", "warn": "!", "fail": "✕", "running": "⟳", "waiting": "·"}
DEC_STYLE = {"APPROVE": ("#dcfce7", "#166534", "✅ APPROVED"), "HOLD": ("#fef3c7", "#92400e", "⏸️ ON HOLD"),
             "REJECT": ("#fee2e2", "#991b1b", "⛔ REJECTED")}

st.markdown("""<style>
.stage{border-radius:10px;padding:10px 12px;border:2px solid;min-height:118px;background:#fff}
.stage h4{margin:0 0 4px 0;font-size:0.95rem;color:#111827}.stage p{margin:0;font-size:0.8rem;color:#374151}
.badge{font-weight:700}.dec{border-radius:12px;padding:16px 20px;margin:8px 0}
</style>""", unsafe_allow_html=True)


def card(ph, idx, status, summary="", ms=None):
    col = COLOR[status]
    t = f"<br><span style='color:#6b7280;font-size:0.72rem'>{ms} ms</span>" if ms is not None else ""
    ph.markdown(f"<div class='stage' style='border-color:{col}'><h4><span class='badge' style='color:{col}'>"
                f"{ICON[status]}</span> {idx+1}. {STAGES[idx]}</h4><p>{summary}</p>{t}</div>", unsafe_allow_html=True)


def show_result(res, stages):
    bg, fg, label = DEC_STYLE[res["decision"]]
    f = res.get("fields", {})
    st.markdown(f"<div class='dec' style='background:{bg};color:{fg}'><h2 style='margin:0'>{label}</h2>"
                f"<div>{f.get('vendor_name') or ''} · Invoice {f.get('invoice_number') or '(none)'} · "
                f"{inr(f.get('total'))}</div><div style='margin-top:6px'><b>Next:</b> {res['next_action']}</div></div>",
                unsafe_allow_html=True)
    st.markdown("**Why**")
    for lvl, r in res["reasons"]:
        st.markdown(f"- {'⛔' if lvl == 'REJECT' else '⏸️' if lvl == 'HOLD' else 'ℹ️'} {r}")
    if res.get("vendor_note"):
        with st.expander("✉️ Draft message to vendor (human sends after review)"):
            st.code(res["vendor_note"], language=None)
    st.markdown("**Stage details**")
    for s in stages:
        detail = s["detail"] if isinstance(s["detail"], (dict, list)) else json.loads(s["detail"])
        with st.expander(f"{ICON[s['status']]} {s['idx']+1}. {s['name']}: {s['summary']}"):
            if s["name"] == "Read text" and isinstance(detail, dict):
                st.caption(f"Method: {detail.get('method')}")
                st.code(detail.get("text", "")[:3000], language=None)
            elif s["name"] == "Extract fields":
                fl, cf = detail["fields"], detail["confidence"]
                rows = [{"field": k, "value": fl.get(k), "confidence": f"{cf.get(k, 0):.0%}"}
                        for k in ["vendor_name", "vendor_gstin", "invoice_number", "invoice_date", "po_number", "subtotal", "tax", "total"]]
                st.caption(f"Extractor: {detail['extractor']}" + (f" · {detail['cross_check']}" if detail.get("cross_check") else ""))
                st.dataframe(pd.DataFrame(rows), hide_index=True, width='stretch')
                if fl.get("line_items"):
                    st.dataframe(pd.DataFrame(fl["line_items"]), hide_index=True, width='stretch')
            elif s["name"] == "Validate":
                st.dataframe(pd.DataFrame(detail), hide_index=True, width='stretch')
            else:
                st.json(detail, expanded=False)


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.header("🧾 Invoice → Decision")
    st.caption("AI reads the invoice. Plain rules decide. Every decision is explained.")
    st.markdown(f"""**Rules in force**
- ≤ {C.AUTO_APPROVE_TOLERANCE:.0%} over PO balance → approve with note
- {C.AUTO_APPROVE_TOLERANCE:.0%}–{C.HOLD_TOLERANCE:.0%} over → hold for buyer
- > {C.HOLD_TOLERANCE:.0%} over, unapproved vendor, duplicate → reject
- Missing / low-confidence (< {C.MIN_FIELD_CONFIDENCE:.0%}) field → hold
- Same vendor + same total within {C.DUPLICATE_WINDOW_DAYS} days → hold""")
    import os
    st.caption("Extractor: " + (f"LLM ({os.getenv('LLM_MODEL', 'gpt-4o-mini')}) + rule cross-check" if os.getenv("OPENAI_API_KEY") else "rule-based parser (set OPENAI_API_KEY for LLM)"))
    st.divider()
    run_all = st.button("▶️ Run full demo (all samples in order)", width='stretch')
    if st.button("🗑️ Reset history & PO balances", width='stretch'):
        db.reset(); st.session_state.pop("last", None); st.rerun()

tab_run, tab_dash, tab_data = st.tabs(["⚡ Process invoice", "📊 Dashboard", "📁 Vendors & POs"])

# ---------------------------------------------------------------- live run view
with tab_run:
    c1, c2 = st.columns([2, 2])
    up = c1.file_uploader("Upload an invoice PDF", type=["pdf"])
    pick = c2.selectbox("…or pick a test invoice", ["—"] + [p.name for p in SAMPLES])
    go = st.button("Process invoice", type="primary", disabled=not (up or pick != "—"))

    def execute(data, name, slow=0.35):
        st.markdown(f"#### Run: `{name}`")
        cols = st.columns(len(STAGES))
        phs = [c.empty() for c in cols]
        for i, ph in enumerate(phs):
            card(ph, i, "waiting", "waiting…")
        stages, res = [], None
        for kind, p in run(data, name):
            if kind == "running":
                card(phs[p["idx"]], p["idx"], "running", "running…")
                time.sleep(slow)  # let the viewer see each stage happen
            elif kind == "stage":
                stages.append(p)
                card(phs[p["idx"]], p["idx"], p["status"], p["summary"], p["ms"])
            else:
                res = p
        return res, stages

    if run_all:
        db.reset()
        for p in SAMPLES:
            res, stages = execute(p.read_bytes(), p.name, slow=0.12)
            bg, fg, label = DEC_STYLE[res["decision"]]
            st.markdown(f"<div class='dec' style='background:{bg};color:{fg};padding:8px 14px'><b>{label}</b> · "
                        f"{res['reasons'][0][1] if res['reasons'] else ''}</div>", unsafe_allow_html=True)
        st.success("Demo finished. Open the Dashboard tab.")
    elif go:
        data, name = (up.getvalue(), up.name) if up else ((C.ROOT / "samples" / pick).read_bytes(), pick)
        res, stages = execute(data, name)
        st.session_state["last"] = (res, stages)
        show_result(res, stages)
    elif "last" in st.session_state:
        show_result(*st.session_state["last"])
    else:
        st.info("Pick a test invoice or upload your own PDF, then press **Process invoice**. "
                "Suggested demo order: 01 → 02 → 03 → 04 → 05 (each builds on the history before it).")

# ---------------------------------------------------------------- dashboard
with tab_dash:
    runs = db.runs()
    if not runs:
        st.info("No runs yet.")
    else:
        df = pd.DataFrame(runs)
        k = st.columns(5)
        k[0].metric("Invoices processed", len(df))
        for i, d in enumerate(["APPROVE", "HOLD", "REJECT"]):
            k[i + 1].metric(d.title(), int((df.decision == d).sum()))
        k[4].metric("Approved for payment", inr(df.loc[df.decision == "APPROVE", "total"].sum()))
        st.caption(f"Avg processing time {df.duration_ms.mean()/1000:.1f} s per invoice "
                   "(≈ 5 min each by hand).")
        df["first reason"] = df.reasons.apply(lambda r: (json.loads(r) or [[None, ""]])[0][1])
        show = df[["id", "created_at", "filename", "vendor_name", "invoice_number", "po_number", "total", "decision", "first reason"]]
        show = show.assign(total=show.total.apply(inr))
        filt = st.multiselect("Filter by decision", ["APPROVE", "HOLD", "REJECT"], default=["APPROVE", "HOLD", "REJECT"])
        st.dataframe(show[show.decision.isin(filt)], hide_index=True, width='stretch',
                     column_config={"decision": st.column_config.TextColumn("decision")})
        rid = st.selectbox("Open a run", df.id.tolist(), format_func=lambda i: f"#{i} · {df.set_index('id').loc[i, 'filename']}")
        if rid:
            r = df.set_index("id").loc[rid]
            show_result(json.loads(r.result), db.stages_for(int(rid)))

# ---------------------------------------------------------------- reference data
with tab_data:
    vendors, pos = load_master()
    st.subheader("Vendor master")
    st.dataframe(vendors, hide_index=True, width='stretch')
    st.subheader("Purchase orders (live balance)")
    pos = pos.copy()
    pos["approved_in_app"] = pos.po_number.apply(db.approved_on_po)
    pos["remaining"] = pos.amount - pos.billed_so_far - pos.approved_in_app
    st.dataframe(pos, hide_index=True, width='stretch')
    st.caption("PO amounts are pre-tax; invoices are matched on their subtotal, so GST never looks like over-billing.")
