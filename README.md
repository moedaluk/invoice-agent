<<<<<<< HEAD
# Invoice → (Zamp ASA Case Study PS1)
=======
# Invoice →(Zamp ASA Case Study, PS1)
>>>>>>> ceb8b40 (Fix stage titles in dark mode)

An invoice PDF goes in. A clear **APPROVE / HOLD / REJECT** decision comes out, with the reasons and the next action, and every stage is visible as it runs.

**Design principle: AI reads, rules decide.** An LLM (or the built-in parser) only *extracts* fields. Every money decision is plain, deterministic Python in `app/rules.py`, so the same invoice always gives the same decision and every decision can be explained to a finance team.

## Run it
```bash
pip install -r requirements.txt          # plus system packages: tesseract-ocr, poppler-utils
python scripts/make_invoices.py          # (re)creates the 11 test invoices in samples/
streamlit run ui.py                      # live run view + dashboard
python run_cli.py --reset samples/*.pdf  # same pipeline in the terminal
```
Optional LLM extraction: `export OPENAI_API_KEY=...` (and `LLM_MODEL`, `OPENAI_BASE_URL` for any OpenAI-compatible API). Without a key it uses the rule-based parser. With a key, both run and **cross-check each other**. If they disagree on a money field, confidence drops and the invoice goes to a human.

## The pipeline
1. **Ingest:** file check and fingerprint
2. **Read text:** PDF text layer, or **Tesseract OCR** when it's a scan (with per-line confidence)
3. **Extract fields:** vendor, GSTIN, invoice no., date, PO, line items, subtotal, tax, total, plus a confidence for each field
4. **Validate:** required fields, line items = subtotal, subtotal + tax = total, valid GST slab, date not in future
5. **Match:** vendor by GSTIN (falls back to fuzzy name), PO by number (or *inferred* when missing), live PO balance, duplicate check
6. **Decide:** APPROVE / HOLD / REJECT + reasons + next action + draft note to the vendor

## Rules (`app/config.py`)
| Situation | Decision |
|---|---|
| Within PO balance, or ≤ 2% over | APPROVE (note added) |
| 2–10% over remaining PO balance | HOLD for buyer |
| > 10% over, or PO already fully billed | REJECT |
| Vendor unknown / not approved, PO belongs to another vendor | REJECT |
| Same invoice number already paid (after normalising `INV-1001` = `inv 1001`) | REJECT |
| Same vendor + same total within 30 days, or same invoice already in review | HOLD |
| Required field missing or confidence < 80%, or arithmetic doesn't add up | HOLD (never guess) |

## Test invoices and expected results (run in order)
| File | Scenario | Expected |
|---|---|---|
| 01_happy_acme | clean invoice, exact PO | APPROVE |
| 02/03_split_*_bluewave | one PO billed as ₹60k + ₹40k | APPROVE, APPROVE |
| 04_split_overbill_bluewave | third invoice on a fully billed PO | REJECT |
| 05_duplicate_acme | `inv 1001` resubmitted (was `INV-1001`) | REJECT duplicate |
| 06_missing_po_nimbus | no PO number on invoice | APPROVE, PO inferred |
| 07_over_tolerance_orion | 6% over PO | HOLD |
| 08_unapproved_vendor_shadow | vendor not approved | REJECT |
| 09_scanned_nimbus | image-only scan → OCR | APPROVE |
| 10_missing_fields_orion | no invoice number or date | HOLD |
| 11_math_mismatch_acme | total ≠ subtotal + tax | HOLD |

## Assumptions
- PO amounts are **pre-tax**; invoices are matched on subtotal, so GST never looks like over-billing.
- Only approved invoices consume PO balance; held invoices don't until a human clears them.
- The system never sends anything or pays anyone: it prepares the decision and a draft vendor note for a person.

## What I'd build next
Email inbox intake, a reviewer queue with one-click approve/override (and learning from overrides), multi-currency, 3-way match with goods receipts, ERP integration (Tally/SAP).

## Deploy (free)
Push to GitHub, then go to **Streamlit Community Cloud** and choose `ui.py`. `packages.txt` installs Tesseract and Poppler. Add `OPENAI_API_KEY` under Secrets if you want LLM extraction.
