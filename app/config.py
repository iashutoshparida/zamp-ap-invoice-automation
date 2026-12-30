"""Centralized configuration and AP policy thresholds."""

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
UPLOAD_DIR = ROOT_DIR / "uploads"
SAMPLE_DIR = ROOT_DIR / "sample_invoices"
STATIC_DIR = ROOT_DIR / "static"

DATA_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "ap_ops.db"

# Gemini API configuration (can also be overridden at runtime via Settings modal)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
DEMO_OCR_FALLBACK = os.getenv("DEMO_OCR_FALLBACK", "true").lower() == "true"

# Optional: your own company, so invoices addressed to someone else are flagged
COMPANY_NAME = os.getenv("COMPANY_NAME", "").strip()
COMPANY_GSTIN = os.getenv("COMPANY_GSTIN", "").strip().upper()

# Deterministic AP Policy Thresholds (Documented Assumptions)
POLICY_CONFIG = {
    "po_tolerance_pct": 2.0,          # Max allowed positive variance over PO (%)
    "po_tolerance_abs": 50.0,         # Max allowed positive variance over PO ($)
    "unit_price_tolerance_pct": 2.0,  # Max allowed unit-price creep per line item (%)
    "math_rounding_tolerance": 0.05,  # Allowed rounding drift for subtotal + tax == total ($)
    "duplicate_window_days": 30,      # Lookback window for near-duplicate invoice checks
    "vendor_fuzzy_threshold": 0.78,   # Minimum similarity score to match approved vendor name
    "po_infer_threshold": 0.55,       # Minimum line-item/amount similarity to infer missing PO
    "auto_approve_min_confidence": 0.80,  # Minimum extraction confidence for touchless approval
    "stale_invoice_days": 180,        # Flag invoices older than this when no PO explains them
}

POLICY_ASSUMPTIONS = [
    {
        "rule": "PO Variance Tolerance",
        "setting": "Lower of ±2.0% or $50.00",
        "rationale": "Absorbs minor freight/rounding adjustments without holding up routine invoices while blocking meaningful overbilling."
    },
    {
        "rule": "Split-PO Cumulative Enforcement",
        "setting": "Sum of all prior approved invoices + current invoice ≤ PO ceiling (+ tolerance)",
        "rationale": "Prevents gradual budget leakage when vendors bill one PO across multiple milestone invoices."
    },
    {
        "rule": "Near-Duplicate Detection Window",
        "setting": "30-day rolling lookback on normalized invoice stem + vendor + amount",
        "rationale": "Catches accidental or fraudulent re-submissions with suffix edits like INV-882 vs INV-882-R."
    },
    {
        "rule": "Implicit PO Inference",
        "setting": "Fuzzy match open POs for the same vendor by line-item descriptions and total; always flagged for human verification",
        "rationale": "Eliminates manual PO hunting for missing references while maintaining a human-in-the-loop safeguard."
    },
    {
        "rule": "Arithmetic & Tax Integrity",
        "setting": "Line items + tax must equal printed grand total within $0.05 (pure Python — never LLM math)",
        "rationale": "Deterministic arithmetic guarantees zero hallucinated approvals on miscalculated invoices."
    },
    {
        "rule": "Vendor Master Gating",
        "setting": "Only ACTIVE approved vendors can be auto-approved; unknown vendors go to human review and deactivated vendors are rejected",
        "rationale": "Blocks payment fraud and unauthorized spend before an invoice enters payment queues."
    },
    {
        "rule": "Signature & Authentication (India)",
        "setting": "Signature, stamp, digital signature, IRN or computer-generated statement; none found goes to review",
        "rationale": "CGST Rule 46(q) requires a signature or digital signature, with an exception for electronic invoices. US invoices need none."
    },
    {
        "rule": "Statutory Contents (India / US)",
        "setting": "India: CGST Rules 36, 46, 49. US: IRS records guidance, Form W-9, FAR 32.905 as a benchmark",
        "rationale": "Gaps are flagged, not rejected, because a person can often obtain the missing detail from the supplier."
    },
    {
        "rule": "Audit Red Flags",
        "setting": "Already paid, future-dated, over 180 days old without a PO, amount in words mismatch, billed to another company",
        "rationale": "Catches problems a reviewer would notice even when the arithmetic is right."
    }
]
