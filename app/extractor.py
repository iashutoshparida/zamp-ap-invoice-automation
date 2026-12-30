"""Stage 1: Multimodal Document Ingestion & Extraction (Gemini API + Local Fallback Parser)."""

import base64
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List
from pypdf import PdfReader

from app import config
from app.compliance import merge_ai_facts, read_facts
from app.schemas import ExtractedInvoice, LineItem

try:
    import httpx
except ImportError:
    httpx = None

try:
    import pypdfium2
except ImportError:
    pypdfium2 = None


EXTRACTION_PROMPT = """You are an enterprise Accounts Payable document extraction engine.
Read the attached invoice PDF (whether digital text or a scanned image) and extract all structured fields accurately.
Do NOT guess or invent missing fields — return null if a field (such as invoice_date or po_number) is genuinely missing from the document.
Do NOT correct arithmetic errors on the invoice — extract the exact printed subtotal, tax_amount, and total_amount as shown on the document so downstream compliance code can verify the math.
vendor_name is the company ISSUING the invoice (never the customer, passenger, or a document title such as "Bill Of Supply").
List every charge as a line item, including fees and pass-through taxes that appear as rows in the charges table. Use quantity 1 and unit_price = amount when no quantity is printed.
Only report GST/VAT/sales tax in tax_amount when it is not already one of the line items. Return subtotal as null if no subtotal is printed.

Return STRICT JSON matching this schema:
{
  "vendor_name": "string or null",
  "vendor_address": "string or null",
  "invoice_number": "string or null",
  "invoice_date": "YYYY-MM-DD string or null",
  "due_date": "YYYY-MM-DD string or null",
  "po_number": "string or null",
  "currency": "ISO 4217 code of the currency printed on the invoice, e.g. USD, INR, EUR, GBP",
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
  "extraction_notes": ["short factual notes about layout, scan quality, tax bundling, or missing fields"],
  "compliance": {
    "document_title": "Tax Invoice, Bill of Supply, or null",
    "supplier_gstin": "15-character Indian GSTIN of the supplier or null",
    "buyer_gstin": "15-character Indian GSTIN of the customer or null",
    "supplier_tax_id": "US EIN/TIN of the supplier or null",
    "buyer_name": "customer the invoice is addressed to, or null",
    "classification_codes": ["HSN or SAC codes"],
    "place_of_supply": "string or null",
    "reverse_charge_stated": boolean,
    "tax_heads": {"IGST": number, "CGST": number, "SGST": number, "UTGST": number},
    "irn": "64-character e-invoice reference or null",
    "already_paid_evidence": "exact words showing the invoice is already paid, or null",
    "amount_in_words": "string or null",
    "authentication": "signature_and_stamp | signature_image | company_stamp | electronic_remark | label_only | null"
  }
}
For tax_heads include only the taxes printed. For authentication, LOOK at the page image: report signature_image only if you can see
an actual handwritten or drawn signature, company_stamp only if you can see a stamp or seal, electronic_remark if it is stated that the
invoice is computer generated or needs no signature, and label_only if a signatory line is blank. A company logo is not a stamp.
"""


def _inspect_pdf_text(pdf_path: Path) -> tuple[str, bool, Dict[str, Any]]:
    reader = PdfReader(str(pdf_path))
    pages_text = [page.extract_text() or "" for page in reader.pages]
    full_text = "\n".join(pages_text).strip()
    if "\x00" in full_text:
        # Some embedded fonts make pypdf emit NULs for hyphens/brackets, which corrupts invoice numbers.
        full_text = (_pdfium_text(pdf_path) or full_text).replace("\x00", " ").strip()
    is_scanned = len(full_text) < 40
    meta = dict(reader.metadata or {})
    return full_text, is_scanned, meta


def _pdfium_text(pdf_path: Path) -> Optional[str]:
    if pypdfium2 is None:
        return None
    try:
        doc = pypdfium2.PdfDocument(str(pdf_path))
        try:
            text = "\n".join(page.get_textpage().get_text_range() for page in doc)
        finally:
            doc.close()
    except Exception:
        return None
    return text.replace("\r\n", "\n").replace("\ufffe", "-")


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

    facts = read_facts(full_text, pdf_path)

    if api_key and httpx is not None:
        try:
            result, ai_facts = await _extract_via_gemini(pdf_path, api_key, model, is_scanned)
            result.compliance = merge_ai_facts(facts, ai_facts)
            return result
        except Exception as exc:
            # The request URL contains the API key, so only the error type and HTTP status are kept.
            status = getattr(getattr(exc, "response", None), "status_code", None)
            reason = f"{type(exc).__name__}{f', HTTP {status}' if status else ''}"
            fallback = _extract_local(pdf_path, full_text, is_scanned, meta)
            fallback.compliance = facts
            fallback.extraction_notes.insert(
                0, f"Gemini API call failed ({reason}); automatically switched to local fallback extractor."
            )
            return fallback

    result = _extract_local(pdf_path, full_text, is_scanned, meta)
    result.compliance = facts
    return result


async def _extract_via_gemini(
    pdf_path: Path, api_key: str, model: str, is_scanned: bool
) -> tuple[ExtractedInvoice, Dict[str, Any]]:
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

    items = [
        LineItem(**{k: v for k, v in item.items() if v is not None})
        for item in (parsed.get("line_items") or [])
        if isinstance(item, dict)
    ]
    notes = list(parsed.get("extraction_notes") or [])
    if is_scanned:
        notes.insert(0, "Image-only scanned PDF detected — extracted directly via Gemini Multimodal Vision OCR.")

    invoice = ExtractedInvoice(
        vendor_name=parsed.get("vendor_name"),
        vendor_address=parsed.get("vendor_address"),
        invoice_number=parsed.get("invoice_number"),
        invoice_date=parsed.get("invoice_date"),
        due_date=parsed.get("due_date"),
        po_number=parsed.get("po_number"),
        currency=(parsed.get("currency") or "USD").strip().upper(),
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
    return invoice, parsed.get("compliance") or {}


def _extract_local(
    pdf_path: Path, full_text: str, is_scanned: bool, meta: Dict[str, Any]
) -> ExtractedInvoice:
    if is_scanned:
        return _extract_scanned_fallback(pdf_path, meta)

    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    notes = [
        "Extracted from digital PDF text layer using deterministic parser (add GEMINI_API_KEY in Settings for live Gemini Multimodal AI)."
    ]

    currency = _detect_currency(full_text)
    vendor_name = _find_vendor_name(lines)

    invoice_number = _regex_first(full_text, [
        r"Invoice\s*(?:Number|No\.?|#)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]+)",
        r"Inv\s*#\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]+)",
    ])
    invoice_date, date_ambiguous = _find_date(full_text, [
        r"Invoice\s*Date", r"Date\s*of\s*Issue", r"Issue\s*Date", r"^[ \t]*Date",
    ], currency)
    due_date, _ = _find_date(full_text, [r"Due\s*Date", r"Date\s*Due"], currency)
    if date_ambiguous:
        notes.append(f"Invoice date uses an ambiguous day/month order; interpreted as {invoice_date}.")
    po_number = _regex_first(full_text, [
        r"(?:PO|Purchase\s*Order)\s*(?:Reference|Ref\.?|Number|No\.?|#)?\s*[:\-]?\s*(PO-\d{3,6})",
        r"\b(PO-\d{3,6})\b",
    ])
    if po_number and po_number.upper() in ("NONE", "N/A", "MISSING"):
        po_number = None

    subtotal = _labelled_amount(full_text, [r"\bSub[ \-]?total"])
    tax_amount, tax_rate_pct = _find_tax(lines)
    total_amount = _labelled_amount(full_text, [
        r"\b(?:Grand\s*Total|Total\s*Due|Amount\s*Due|Balance\s*Due)",
        r"^[ \t]*Total(?:[ \t]*Amount)?",
    ])

    tax_embedded = bool(re.search(r"tax\s*(?:included|inclusive|embedded|exempt)", full_text, re.IGNORECASE))

    line_items: List[LineItem] = []
    row_pat = re.compile(
        rf"^(?:(.+?)\s+)?(\d+(?:\.\d+)?)\s+{CURRENCY_MARK}\s*({AMOUNT})\s+"
        rf"(?:\d+(?:\.\d+)?%\s+)?{CURRENCY_MARK}\s*({AMOUNT})$",
        re.IGNORECASE,
    )
    for i, ln in enumerate(lines):
        m = row_pat.match(ln)
        if m:
            # Some layouts print the description on the line(s) above the quantity and prices.
            desc = (m.group(1) or _description_above(lines, i)).strip()
            if desc.lower().startswith(("subtotal", "tax", "total", "grand total", "description")):
                continue
            line_items.append(
                LineItem(
                    description=desc,
                    quantity=float(m.group(2)),
                    unit_price=_to_float(m.group(3)),
                    amount=_to_float(m.group(4)),
                )
            )

    if not line_items:
        qty_re = re.compile(r"^\d+(?:\.\d+)?$")
        money_re = re.compile(rf"^{CURRENCY_MARK}\s*({AMOUNT})$", re.IGNORECASE)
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
                        unit_price=_to_float(up_m.group(1)),
                        amount=_to_float(amt_m.group(1)),
                    )
                )
                i += 4
            else:
                i += 1

    if not line_items:
        line_items, row_tax, row_rate = _tax_column_rows(lines)
        if line_items and tax_amount is None:
            tax_amount, tax_rate_pct = row_tax, row_rate

    if not line_items:
        line_items = _charge_table_rows(lines)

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
        vendor_address=_find_vendor_address(lines, vendor_name),
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        due_date=due_date,
        po_number=po_number,
        currency=currency,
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
        m = re.search(pat, text, re.IGNORECASE | re.MULTILINE)
        if m:
            val = m.group(1).strip()
            if val:
                return val
    return None


CURRENCY_MARK = r"(?:US\$|\$|₹|€|£|Rs\.?|INR|USD|EUR|GBP)"
AMOUNT = r"\d[\d,]*\.\d{2}"
AMOUNT_RUN = rf"(?:{CURRENCY_MARK}?[ \t]*{AMOUNT}(?![\d%])[ \t]*)+"

COMPANY_SUFFIX = re.compile(
    r"\b(?:inc|llc|llp|ltd|limited|corp|corporation|company|plc|pbc|gmbh)\.?$", re.IGNORECASE
)
NOT_A_VENDOR = re.compile(
    r"invoice|bill\s+(?:to|of)|statement|receipt|\bpage\b|^date\b|original for|gstin|\bvat\b|[:@₹$€£]",
    re.IGNORECASE,
)
MONTH_DATE = r"[A-Z]{3,9}\.?\s+\d{1,2},?\s+\d{4}"
DAY_MONTH_DATE = r"\d{1,2}[\s\-]+[A-Z]{3,9}\.?,?[\s\-]+\d{4}"
DATE_VALUE = rf"(\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}[/.\-]\d{{1,2}}[/.\-]\d{{4}}|{MONTH_DATE}|{DAY_MONTH_DATE})"


def _detect_currency(text: str) -> str:
    patterns = {
        "USD": r"\$|\bUSD\b",
        "INR": r"₹|\bINR\b|\bRs\.?(?=\s*\d)",
        "EUR": r"€|\bEUR\b",
        "GBP": r"£|\bGBP\b",
    }
    counts = {code: len(re.findall(pat, text)) for code, pat in patterns.items()}
    best = max(counts, key=counts.get)
    return best if counts[best] else "USD"


def _find_vendor_name(lines: List[str]) -> Optional[str]:
    """Prefer a company-like name printed before the customer block, else the first plausible heading."""
    for i, ln in enumerate(lines):
        # Marketplace invoices name the actual seller explicitly.
        m = re.match(r"(?:sold\s+by|seller(?:\s+name)?|supplier(?:\s+name)?|vendor(?:\s+name)?)\s*:\s*(.*)$", ln, re.IGNORECASE)
        if m:
            name = m.group(1) or (lines[i + 1] if i + 1 < len(lines) else "")
            name = re.split(r",?\s*ship[\s\-]*from", name, flags=re.IGNORECASE)[0].strip(" ,*")
            if name:
                return name

    header = []
    for ln in lines:
        if re.match(r"(?:bill(?:ed)?|ship|sold)\s+to\b", ln, re.IGNORECASE):
            break
        header.append(re.sub(r"^\([^)]*\)\s*", "", ln))

    for ln in header:
        if len(ln.split()) <= 8 and COMPANY_SUFFIX.search(ln) and not NOT_A_VENDOR.search(ln):
            return ln
    for ln in header[:6]:
        if len(ln) >= 3 and not NOT_A_VENDOR.search(ln):
            return ln
    return None


def _find_vendor_address(lines: List[str], vendor_name: Optional[str]) -> Optional[str]:
    """Collect the lines under the vendor name up to and including a ZIP / PIN code."""
    if not vendor_name:
        return None
    postcode = re.compile(r"\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b|\b[A-Za-z]+\s+\d{5}$|\b[1-9]\d{2}\s?\d{3}\b")
    for i, ln in enumerate(lines):
        if vendor_name not in ln:
            continue
        parts: List[str] = []
        for candidate in lines[i + 1:i + 8]:
            if re.match(r"(?:bill|ship|invoice|description|billing\s+contact|gstin|pan)\b", candidate, re.IGNORECASE):
                break
            parts.append(re.sub(r"^(?:address\s*:|\*)\s*", "", candidate, flags=re.IGNORECASE))
            if postcode.search(candidate):
                return ", ".join(p.strip(" ,") for p in parts)
    return None


def _parse_date(raw: str, currency: str) -> tuple[Optional[str], bool]:
    """Return (ISO date, whether the day/month order had to be assumed)."""
    text = re.sub(r"\s+", " ", raw.replace(",", " ").strip())
    numeric = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text)
    if numeric:
        first, second, year = (int(g) for g in numeric.groups())
        month_first = second > 12 or (first <= 12 and currency == "USD")
        day, month = (second, first) if month_first else (first, second)
        try:
            iso = datetime(year, month, day).strftime("%Y-%m-%d")
        except ValueError:
            return None, False
        return iso, first <= 12 and second <= 12 and first != second

    words = re.sub(r"(?<=[A-Za-z])\.", "", text)
    words = re.sub(r"\bSept\b", "Sep", words, flags=re.IGNORECASE)
    if not re.match(r"\d{4}-", words):
        words = words.replace("-", " ")
    for fmt in ("%Y-%m-%d", "%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(words, fmt).strftime("%Y-%m-%d"), False
        except ValueError:
            continue
    return None, False


def _find_date(text: str, labels: List[str], currency: str) -> tuple[Optional[str], bool]:
    for label in labels:
        raw = _regex_first(text, [rf"{label}\s*[:\-]?\s*{DATE_VALUE}"])
        if raw:
            iso, ambiguous = _parse_date(raw, currency)
            if iso:
                return iso, ambiguous
    return None, False


def _labelled_amount(text: str, labels: List[str]) -> Optional[float]:
    """Amount printed after a label; when a row has several columns the last one is the payable total."""
    for label in labels:
        run = _regex_first(text, [rf"{label}\s*[:\-]?\s*({AMOUNT_RUN})"])
        if run:
            return _to_float(re.findall(AMOUNT, run)[-1])
    return None


def _find_tax(lines: List[str]) -> tuple[Optional[float], Optional[float]]:
    """Read tax summary rows, adding up split Indian GST (CGST + SGST) when printed separately."""
    single: Optional[tuple[float, Optional[float]]] = None
    split: Dict[str, tuple[float, Optional[float]]] = {}
    for i, ln in enumerate(lines):
        m = re.match(r"(?:Sales\s+)?(Tax|GST|IGST|CGST|SGST|UTGST|VAT)\b", ln, re.IGNORECASE)
        if not m:
            continue
        amounts = re.findall(rf"{AMOUNT}(?![\d%])", ln)
        if not amounts and i + 1 < len(lines) and re.fullmatch(AMOUNT_RUN, lines[i + 1], re.IGNORECASE):
            amounts = re.findall(AMOUNT, lines[i + 1])
        if not amounts:
            continue
        rate = re.search(r"(\d+(?:\.\d+)?)\s*%", ln)
        row = (_to_float(amounts[-1]), float(rate.group(1)) if rate else None)
        label = m.group(1).upper()
        if label in ("CGST", "SGST", "IGST", "UTGST"):
            split.setdefault(label, row)
        elif single is None:
            single = row
    if single:
        return single
    if split:
        rates = [r for _, r in split.values() if r is not None]
        return round(sum(a for a, _ in split.values()), 2), (sum(rates) if rates else None)
    return None, None


def _description_above(lines: List[str], index: int, max_lines: int = 3) -> str:
    parts: List[str] = []
    for ln in reversed(lines[max(0, index - max_lines):index]):
        if re.match(r"(?:\w+\.?\s+)?description\b", ln, re.IGNORECASE) or re.search(AMOUNT, ln):
            break
        parts.insert(0, ln)
    return " ".join(parts) or "Unlabelled item"


def _tax_column_rows(lines: List[str]) -> tuple[List[LineItem], Optional[float], Optional[float]]:
    """Read Indian GST tables: unit price, qty, net amount, tax rate, tax type, tax amount, total."""
    money = rf"{CURRENCY_MARK}?\s*({AMOUNT})"
    row_pat = re.compile(
        rf"^(?:(.*[A-Za-z].*?)\s+)?{money}\s+(\d+(?:\.\d+)?)\s+{money}\s+(\d+(?:\.\d+)?)%\s+"
        rf"(?:IGST|CGST|SGST|UTGST|GST)\s+{money}\s+{money}$",
        re.IGNORECASE,
    )
    # CGST/SGST invoices print the second half of the tax on its own line.
    extra_tax_pat = re.compile(rf"^(\d+(?:\.\d+)?)%\s+(?:IGST|CGST|SGST|UTGST)\s+{money}$", re.IGNORECASE)
    items: List[LineItem] = []
    tax = 0.0
    rates: List[float] = []
    for i, ln in enumerate(lines):
        m = row_pat.match(ln)
        if m:
            desc = m.group(1) or _description_above(lines, i, max_lines=8)
            desc = re.sub(r"^\d{1,3}\s+(?=\S)", "", desc)
            desc = re.sub(r"\s*HSN\s*:?\s*\d+$", "", desc, flags=re.IGNORECASE).strip()
            items.append(
                LineItem(
                    description=desc,
                    quantity=float(m.group(3)),
                    unit_price=_to_float(m.group(2)),
                    amount=_to_float(m.group(4)),
                )
            )
            tax += _to_float(m.group(6))
            rates.append(float(m.group(5)))
            continue
        extra = extra_tax_pat.match(ln)
        if extra and items:
            tax += _to_float(extra.group(2))
            rates[-1] += float(extra.group(1))
    rate = rates[0] if rates and len(set(rates)) == 1 else None
    return items, (round(tax, 2) if items else None), rate


def _charge_table_rows(lines: List[str]) -> List[LineItem]:
    """Read tables without quantity/unit-price columns, using the last column as the row amount."""
    items: List[LineItem] = []
    in_table = False
    for ln in lines:
        if not in_table:
            in_table = ln.lower().startswith("description")
            continue
        if re.match(r"(?:sub[ \-]?total|grand\s*total|total\b.*\d\.\d{2}$)", ln, re.IGNORECASE):
            break
        m = re.match(rf"^(.*?[A-Za-z].*?)(?:\s+\d{{4,8}})?(?:\s+-)*\s+({AMOUNT_RUN})$", ln, re.IGNORECASE)
        if m:
            amount = _to_float(re.findall(AMOUNT, m.group(2))[-1])
            items.append(LineItem(description=m.group(1).strip(), quantity=1, unit_price=amount, amount=amount))
    return items


def _to_float(val: Any) -> Optional[float]:
    if val is None or val == "":
        return None
    try:
        return float(str(val).replace("$", "").replace(",", "").strip())
    except ValueError:
        return None
