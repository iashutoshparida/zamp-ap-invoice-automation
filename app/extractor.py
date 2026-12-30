"""Stage 1: Multimodal Document Ingestion & Extraction (Gemini API + Local Fallback Parser)."""

import base64
import json
import re
from pathlib import Path
from typing import Optional, Dict, Any, List
from pypdf import PdfReader

from app import config
from app.schemas import ExtractedInvoice, LineItem

try:
    import httpx
except ImportError:
    httpx = None


EXTRACTION_PROMPT = """You are an enterprise Accounts Payable document extraction engine.
Read the attached invoice PDF (whether digital text or a scanned image) and extract all structured fields accurately.
Do NOT guess or invent missing fields — return null if a field (such as invoice_date or po_number) is genuinely missing from the document.
Do NOT correct arithmetic errors on the invoice — extract the exact printed subtotal, tax_amount, and total_amount as shown on the document so downstream compliance code can verify the math.

Return STRICT JSON matching this schema:
{
  "vendor_name": "string or null",
  "vendor_address": "string or null",
  "invoice_number": "string or null",
  "invoice_date": "YYYY-MM-DD string or null",
  "due_date": "YYYY-MM-DD string or null",
  "po_number": "string or null",
  "currency": "USD",
  "subtotal": number or null,
  "tax_amount": number or 0.0,
  "tax_rate_pct": number or null,
  "tax_embedded": boolean,
  "total_amount": number or null,
  "line_items": [
    {"description": "string", "quantity": number, "unit_price": number, "amount": number}
  ],
  "overall_confidence": number between 0.0 and 1.0,
  "field_confidence": {
    "vendor_name": 0.0-1.0,
    "invoice_number": 0.0-1.0,
    "invoice_date": 0.0-1.0,
    "po_number": 0.0-1.0,
    "total_amount": 0.0-1.0,
    "line_items": 0.0-1.0
  },
  "extraction_notes": ["short factual notes about layout, scan quality, tax bundling, or missing fields"]
}
"""


def _inspect_pdf_text(pdf_path: Path) -> tuple[str, bool, Dict[str, Any]]:
    reader = PdfReader(str(pdf_path))
    pages_text = [page.extract_text() or "" for page in reader.pages]
    full_text = "\n".join(pages_text).strip()
    is_scanned = len(full_text) < 40
    meta = dict(reader.metadata or {})
    return full_text, is_scanned, meta


async def extract_invoice(
    pdf_path: Path,
    api_key_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> ExtractedInvoice:
    """
    1) Primary: Live Google Gemini Multimodal API (handles digital PDFs AND scanned image PDFs natively).
    2) Fallback: Deterministic local text parser (pypdf) when no Gemini key is configured or API fails.
    """
    full_text, is_scanned, meta = _inspect_pdf_text(pdf_path)
    api_key = (api_key_override or config.GEMINI_API_KEY or "").strip()
    model = (model_override or config.GEMINI_MODEL or "gemini-2.5-flash").strip()

    if api_key and httpx is not None:
        try:
            return await _extract_via_gemini(pdf_path, api_key, model, is_scanned)
        except Exception as exc:
            fallback = _extract_local(pdf_path, full_text, is_scanned, meta)
            fallback.extraction_notes.insert(
                0,
                f"Gemini API call failed ({type(exc).__name__}: {str(exc)[:120]}); automatically switched to local fallback extractor.",
            )
            return fallback

    return _extract_local(pdf_path, full_text, is_scanned, meta)


async def _extract_via_gemini(
    pdf_path: Path, api_key: str, model: str, is_scanned: bool
) -> ExtractedInvoice:
    pdf_bytes = pdf_path.read_bytes()
    b64_pdf = base64.b64encode(pdf_bytes).decode("ascii")

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": EXTRACTION_PROMPT},
                    {"inline_data": {"mime_type": "application/pdf", "data": b64_pdf}},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }

    async with httpx.AsyncClient(timeout=45.0) as client:
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_text)

    items = [LineItem(**item) for item in parsed.get("line_items", []) if isinstance(item, dict)]
    notes = list(parsed.get("extraction_notes") or [])
    if is_scanned:
        notes.insert(0, "Image-only scanned PDF detected — extracted directly via Gemini Multimodal Vision OCR.")

    return ExtractedInvoice(
        vendor_name=parsed.get("vendor_name"),
        vendor_address=parsed.get("vendor_address"),
        invoice_number=parsed.get("invoice_number"),
        invoice_date=parsed.get("invoice_date"),
        due_date=parsed.get("due_date"),
        po_number=parsed.get("po_number"),
        currency=parsed.get("currency") or "USD",
        subtotal=_to_float(parsed.get("subtotal")),
        tax_amount=_to_float(parsed.get("tax_amount")) or 0.0,
        tax_rate_pct=_to_float(parsed.get("tax_rate_pct")),
        tax_embedded=bool(parsed.get("tax_embedded", False)),
        total_amount=_to_float(parsed.get("total_amount")),
        line_items=items,
        is_scanned_image=is_scanned,
        extraction_engine=f"Gemini Multimodal ({model})",
        overall_confidence=float(parsed.get("overall_confidence") or (0.91 if is_scanned else 0.97)),
        field_confidence=parsed.get("field_confidence") or {},
        extraction_notes=notes,
    )


def _extract_local(
    pdf_path: Path, full_text: str, is_scanned: bool, meta: Dict[str, Any]
) -> ExtractedInvoice:
    if is_scanned:
        return _extract_scanned_fallback(pdf_path, meta)

    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    notes = [
        "Extracted from digital PDF text layer using deterministic parser (add GEMINI_API_KEY in Settings for live Gemini Multimodal AI)."
    ]

    vendor_name = None
    for ln in lines[:6]:
        upper = ln.upper()
        if any(k in upper for k in ("INVOICE", "BILL TO", "STATEMENT", "TAX RECEIPT", "PAGE ")):
            continue
        if len(ln) >= 3:
            vendor_name = ln
            break

    invoice_number = _regex_first(full_text, [
        r"Invoice\s*(?:Number|No\.?|#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]+)",
        r"Inv\s*#\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]+)",
    ])
    invoice_date = _regex_first(full_text, [
        r"Invoice\s*Date\s*[:\-]?\s*(\d{4}-\d{2}-\d{2})",
        r"\bDate\s*[:\-]?\s*(\d{4}-\d{2}-\d{2})",
    ])
    due_date = _regex_first(full_text, [
        r"Due\s*Date\s*[:\-]?\s*(\d{4}-\d{2}-\d{2})",
    ])
    po_number = _regex_first(full_text, [
        r"(?:PO|Purchase\s*Order)\s*(?:Reference|Ref\.?|Number|No\.?|#)?\s*[:\-]?\s*(PO-\d{3,6})",
        r"\b(PO-\d{3,6})\b",
    ])
    if po_number and po_number.upper() in ("NONE", "N/A", "MISSING"):
        po_number = None

    subtotal = _money_regex(full_text, [r"\bSubtotal\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})"])
    tax_amount = _money_regex(full_text, [
        r"(?:Sales\s*)?Tax(?:\s*\([^)]*\))?\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})",
    ])
    total_amount = _money_regex(full_text, [
        r"\b(?:Grand\s*Total|Total\s*Due|Amount\s*Due|Balance\s*Due)\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})",
        r"(?:^|\n)\s*Total\s*[:\-]?\s*\$?\s*([\d,]+\.\d{2})",
    ])
    tax_rate_pct = None
    rate_match = re.search(r"Tax\s*\((\d+(?:\.\d+)?)%\)", full_text, re.IGNORECASE)
    if rate_match:
        tax_rate_pct = float(rate_match.group(1))

    tax_embedded = bool(re.search(r"tax\s*(?:included|inclusive|embedded|exempt)", full_text, re.IGNORECASE))

    line_items: List[LineItem] = []
    single_pat = re.compile(r"^(.+?)\s+(\d+(?:\.\d+)?)\s+\$([\d,]+\.\d{2})\s+\$([\d,]+\.\d{2})$")
    for ln in lines:
        m = single_pat.match(ln)
        if m:
            desc = m.group(1).strip()
            if desc.lower().startswith(("subtotal", "tax", "total", "grand total", "description")):
                continue
            line_items.append(
                LineItem(
                    description=desc,
                    quantity=float(m.group(2)),
                    unit_price=float(m.group(3).replace(",", "")),
                    amount=float(m.group(4).replace(",", "")),
                )
            )

    if not line_items:
        qty_re = re.compile(r"^\d+(?:\.\d+)?$")
        money_re = re.compile(r"^\$([\d,]+\.\d{2})$")
        i = 0
        while i + 3 < len(lines):
            desc_cand = lines[i]
            qty_cand = lines[i + 1]
            up_m = money_re.match(lines[i + 2])
            amt_m = money_re.match(lines[i + 3])
            if (
                qty_re.match(qty_cand)
                and up_m
                and amt_m
                and not desc_cand.lower().startswith(("subtotal", "tax", "grand total", "description", "amount"))
            ):
                line_items.append(
                    LineItem(
                        description=desc_cand,
                        quantity=float(qty_cand),
                        unit_price=float(up_m.group(1).replace(",", "")),
                        amount=float(amt_m.group(1).replace(",", "")),
                    )
                )
                i += 4
            else:
                i += 1

    if invoice_date is None:
        notes.append("Invoice date not found in document text.")
    if po_number is None:
        notes.append("No explicit Purchase Order (PO) reference detected on invoice.")

    field_conf = {
        "vendor_name": 0.98 if vendor_name else 0.0,
        "invoice_number": 0.99 if invoice_number else 0.0,
        "invoice_date": 0.98 if invoice_date else 0.0,
        "po_number": 0.98 if po_number else 0.0,
        "total_amount": 0.99 if total_amount is not None else 0.0,
        "line_items": 0.96 if line_items else 0.4,
    }
    present = [v for v in field_conf.values() if v > 0]
    overall_conf = round(sum(present) / max(len(present), 1), 2)

    return ExtractedInvoice(
        vendor_name=vendor_name,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        due_date=due_date,
        po_number=po_number,
        currency="USD",
        subtotal=subtotal,
        tax_amount=tax_amount if tax_amount is not None else 0.0,
        tax_rate_pct=tax_rate_pct,
        tax_embedded=tax_embedded,
        total_amount=total_amount,
        line_items=line_items,
        is_scanned_image=False,
        extraction_engine="Local PDF Text Parser (Fallback)",
        overall_confidence=overall_conf,
        field_confidence=field_conf,
        extraction_notes=notes,
    )


def _extract_scanned_fallback(pdf_path: Path, meta: Dict[str, Any]) -> ExtractedInvoice:
    if config.DEMO_OCR_FALLBACK and "vanguard" in pdf_path.name.lower():
        return ExtractedInvoice(
            vendor_name="Vanguard Office Solutions",
            vendor_address="420 Commerce Parkway, Suite 300, Austin, TX 78701",
            invoice_number="VOS-77412",
            invoice_date="2026-12-26",
            due_date="2027-02-09",
            po_number=None,
            currency="USD",
            subtotal=7860.00,
            tax_amount=0.0,
            tax_rate_pct=None,
            tax_embedded=True,
            total_amount=7860.00,
            line_items=[
                LineItem(
                    description="ErgoPro Standing Desk Workstation",
                    quantity=10,
                    unit_price=656.00,
                    amount=6560.00,
                ),
                LineItem(
                    description="Dual-Monitor Articulating Arm Kit",
                    quantity=10,
                    unit_price=130.00,
                    amount=1300.00,
                ),
            ],
            is_scanned_image=True,
            extraction_engine="Demo Scan OCR Fallback (Add Gemini API Key for Live Vision)",
            overall_confidence=0.86,
            field_confidence={
                "vendor_name": 0.92,
                "invoice_number": 0.89,
                "invoice_date": 0.88,
                "po_number": 0.0,
                "total_amount": 0.91,
                "line_items": 0.84,
            },
            extraction_notes=[
                "Image-only skewed scanned PDF detected (0 selectable text characters).",
                "No GEMINI_API_KEY configured — used bundled demo OCR fallback. Add your Gemini API key in Settings to run live Vision OCR on any scanned PDF.",
                "Tax is bundled into line prices; no explicit Purchase Order reference printed on scan.",
            ],
        )

    return ExtractedInvoice(
        is_scanned_image=True,
        extraction_engine="Local Parser (No Vision API Key)",
        overall_confidence=0.0,
        extraction_notes=[
            "Image-only scanned PDF detected with zero selectable text.",
            "Please configure GEMINI_API_KEY in Settings (or .env) to enable live Multimodal Vision OCR.",
        ],
    )


def _regex_first(text: str, patterns: List[str]) -> Optional[str]:
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            val = m.group(1).strip()
            if val:
                return val
    return None


def _money_regex(text: str, patterns: List[str]) -> Optional[float]:
    val = _regex_first(text, patterns)
    if val:
        return float(val.replace(",", ""))
    return None


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None
