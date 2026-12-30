# VeriPay AP — Automated Invoice Processing Engine (PS-1)

An end-to-end Accounts Payable automation workflow built for the **AI Solutions Analyst Case Study (PS-1: Finance / AP — Invoice Processing from PDF to Decision)**.

**Core Design Philosophy:** *AI reads messy, unstructured vendor invoices (including skewed scanned PDFs); deterministic Python code performs all arithmetic and enforces AP approval policies so the system never hallucinates an approval.*

---

## Architecture (5 Live-Streaming Stages)

1. **Stage 1 — Document Ingestion & Extraction (AI / OCR Layer):** Accepts digital or image-only scanned PDFs. Uses Google Gemini Multimodal (`gemini-2.5-flash`) with strict JSON structured outputs, plus a built-in deterministic fallback parser so the app works immediately out of the box.
2. **Stage 2 — Vendor Normalization & PO Lookup:** Cleans legal suffixes (`LLC`, `Inc.`, `Corp.`) via fuzzy matching against the approved vendor master. Matches explicit PO references or **infers missing POs** using weighted line-item description similarity (70%) + amount proximity (30%).
3. **Stage 3 — Deterministic Policy & Compliance Engine (Pure Python):** Runs 9 auditable controls with zero LLM math:
   - `R1` Approved Active Vendor Check (unknown vendors are flagged for review; deactivated vendors are rejected)
   - `R2` Mandatory Fields & Extraction Confidence Floor
   - `R3` Exact & Near-Duplicate Detection (30-day rolling window + stem normalization catching `INV-882` vs `INV-882-R`)
   - `R4` Purchase Order Match (Explicit vs. Inferred; no PO is flagged for review, a non-existent PO is rejected)
   - `R5` Line-Item, Tax & Grand Total Arithmetic Verification
   - `R6` Cumulative Split-PO Ceiling & Line-Item Unit-Price Creep Tolerance (`±2%` or `$50`, whichever is lower)
   - `R7` Signature, stamp, digital signature, IRN or computer-generated statement (India: CGST Rule 46(q); not required in the US)
   - `R8` Statutory contents: India (CGST Rules 36, 46, 49) or US (IRS records guidance, Form W-9, FAR 32.905 as a benchmark)
   - `R9` Audit red flags: already paid, bad dates, amount in words mismatch, billed to another company
4. **Stage 4 — Plain-English Decision Synthesis:** Produces `AUTO_APPROVED`, `FLAGGED_FOR_REVIEW`, or `REJECTED` with a transparent `0–100` risk score, plain-English buyer explanation, recommended next step, and an auto-drafted vendor reply email whenever action is needed.
5. **Stage 5 — Audit Trail & Dynamic PO Ledger:** Persists every run to SQLite (`data/ap_ops.db`), supports Human-in-the-Loop overrides (`Approve Anyway` / `Confirm Rejection`), and automatically updates remaining PO balances upon approval.

---

## Quick Start (Local — Under 2 Minutes)

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python tests	est_pipeline.py
uvicorn app.main:app --reload --port 8000
```

### macOS / Linux
```bash
chmod +x start.sh
./start.sh
```

Open **http://localhost:8000** in your browser.

### Adding Approved Vendors
Open **PO Ledger & Rules → Approved Vendor Master → Add vendor**, or use the **Add … to approved vendors** button on a flagged invoice. Vendors can be deactivated from the same list, and vendors you add survive **Reset Demo**.

### Creating Purchase Orders
Open **PO Ledger & Rules → Create PO**. The PO total should include tax. An invoice is auto-approved only if it prints the PO number (such as `PO-1051`) and passes every check; a PO found by matching items is always sent to a person. Uninvoiced POs can be cancelled, and POs you add survive **Reset Demo** with their balances cleared.

### Statutory Checks: Scope and Limits
`R7`-`R9` support a human reviewer. They do not certify an invoice or replace a CA / CPA. The app does not validate digital-signature certificates, judge whether a signature is genuine, or look up GSTINs, IRNs or GSTR-2B online. Stamps and signatures on scanned pages need a Gemini key. Set `COMPANY_NAME` and `COMPANY_GSTIN` to flag invoices addressed to someone else.

### Optional: Enable Live Gemini Multimodal OCR
1. Get a free API key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
2. Either click the top-right **Local Fallback (Add Gemini Key)** button inside the web UI to paste it live, **or** copy `.env.example` to `.env` and set `GEMINI_API_KEY=your_key_here`.

---

## Included Test Scenarios (`sample_invoices/`)

| # | File | Scenario | Expected Verdict |
|---|---|---|---|
| 1 | `01_happy_path_cloudscale.pdf` | Clean digital PDF, exact `PO-1041` match ($12,420 incl. 8% tax) | **AUTO_APPROVED** |
| 2 | `02_edge_split_po_overrun_apex.pdf` | Fuzzy vendor match + cumulative Split-PO overrun (`$6,500` prior + `$4,200` = `$10,700` vs `$10,000` `PO-1042`) | **FLAGGED_FOR_REVIEW** |
| 3 | `03_edge_scanned_missing_po_price_creep_vanguard.pdf` | Rotated image-only scanned PDF (`0` text chars), missing PO (inferred `PO-1045`), bundled tax, `+5.8%` unit-price hike on desks | **FLAGGED_FOR_REVIEW** |
| 4 | `04_edge_near_duplicate_meridian.pdf` | Re-submitted invoice `INV-882-R` matching prior approved `INV-882` ($4,850, 4 days prior) | **REJECTED** |
| 5 | `05_edge_missing_data_unapproved_novatech.pdf` | Unapproved vendor, missing invoice date & PO, plus `+$228` arithmetic error | **REJECTED** |

> Regenerate all 5 PDFs anytime with: `python scripts/generate_sample_pdfs.py`

---

## 1-Click Cloud Deployment (Render.com — Free Live Link for Day 7 Submission)

1. Push this folder to a GitHub repository.
2. Go to [render.com](https://render.com) → **New +** → **Blueprint** (or **Web Service**) and connect your repo.
3. Render automatically reads `render.yaml` (`pip install -r requirements.txt` & `uvicorn app.main:app --host 0.0.0.0 --port $PORT`).
4. Add your `GEMINI_API_KEY` in Render Environment Variables and deploy. You will receive a live public HTTPS URL ready to send on Day 7.

---

## 5-Minute Live Demo Flow

1. **0:00–0:45:** Open **Operations Dashboard** & **PO Ledger & Rules** briefly. Frame the core philosophy: AI extracts messy PDFs, deterministic Python enforces every dollar and policy rule.
2. **0:45–2:00:** Click **Happy Path — CloudScale**. Show the PDF preview alongside the 5 stages streaming live into `AUTO_APPROVED`, and note `PO-1041` updating to `CLOSED`.
3. **2:00–3:15:** Click **Edge 2 — Scanned + Missing PO**. Highlight that it is a real rotated image-only scan with no PO printed—show how the engine inferred `PO-1045` (98% confidence) and caught the `+5.8%` unit-price hike on desks, plus the auto-drafted vendor email.
4. **3:15–4:15:** Click **Edge 1 — Split-PO Overrun** (visual cumulative bar `$6,500 + $4,200 vs $10,000`) or **Edge 3 — Near-Duplicate Bill** (`INV-882-R` vs `INV-882` double-pay catch).
5. **4:15–5:00:** Switch to **Operations Dashboard** to show updated KPIs (`Spend Protected`) and click any row to open the **Audit Detail Drawer**. Use **Reset Demo** before your live interview to start with a pristine ledger.
