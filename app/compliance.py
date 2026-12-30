"""Statutory invoice review: reads the facts a human auditor looks for and checks them against India / US rules.

Sources
- India: CGST Rules 2017, rules 36(2), 46, 48(4), 49 and 54(4); CGST Act s.16(4).
- US: no federal statute prescribes a commercial invoice format or a signature. Checks follow IRS recordkeeping
  guidance (payee, amount, date, description), Form W-9 (taxpayer ID) and FAR 32.905(b) as a content benchmark.

This supports a reviewer. It does not certify an invoice or replace advice from a CA / CPA.
"""

import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional

from pypdf import PdfReader

from app import config
from app.money import format_money
from app.schemas import ComplianceFacts, ExtractedInvoice, POMatchResult, RuleEvaluation, VendorMatchResult

try:
    import pypdfium2
    import pypdfium2.raw as pdfium_raw
except ImportError:
    pypdfium2 = None

GSTIN = r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]|99\d{2}[A-Z]{3}\d{5}OS[0-9A-Z]"
MONEY = r"(?:₹|Rs\.?|INR)?\s*(\d[\d,]*\.\d{2})"
BUYER_HEADING = r"bill(?:ed)?\s+to|billing\s+address|ship(?:ped)?\s+to|shipping\s+address|buyer|customer|recipient\s+name|consignee|passenger\s+name"
SELLER_HEADING = r"sold\s+by|seller|supplier|vendor|bill\s+from"

STATE_CODES = {
    "JAMMU AND KASHMIR": "01", "HIMACHAL PRADESH": "02", "PUNJAB": "03", "CHANDIGARH": "04", "UTTARAKHAND": "05",
    "HARYANA": "06", "DELHI": "07", "RAJASTHAN": "08", "UTTAR PRADESH": "09", "BIHAR": "10", "SIKKIM": "11",
    "ARUNACHAL PRADESH": "12", "NAGALAND": "13", "MANIPUR": "14", "MIZORAM": "15", "TRIPURA": "16",
    "MEGHALAYA": "17", "ASSAM": "18", "WEST BENGAL": "19", "JHARKHAND": "20", "ODISHA": "21", "CHHATTISGARH": "22",
    "MADHYA PRADESH": "23", "GUJARAT": "24", "MAHARASHTRA": "27", "KARNATAKA": "29", "GOA": "30",
    "LAKSHADWEEP": "31", "KERALA": "32", "TAMIL NADU": "33", "PUDUCHERRY": "34", "TELANGANA": "36",
    "ANDHRA PRADESH": "37", "LADAKH": "38",
}

AUTH_LABELS = {
    "digital_signature": "a digital signature",
    "irn": "a government e-invoice reference (IRN)",
    "signature_and_stamp": "a signature and company stamp",
    "signature_image": "a signature or stamp image",
    "company_stamp": "a company stamp",
    "electronic_remark": "a computer-generated invoice statement",
    "label_only": "an 'Authorised Signatory' line with no visible signature",
}


# ---------------------------------------------------------------- reading facts


def read_facts(text: str, pdf_path: Optional[Path] = None) -> ComplianceFacts:
    """Collect audit facts from the PDF text layer and structure (no AI involved)."""
    facts = ComplianceFacts(text_checked=len(text) >= 40)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    title = re.search(r"tax\s+invoice|bill\s+of\s+supply", text, re.IGNORECASE)
    facts.document_title = " ".join(title.group(0).split()).title() if title else None
    _assign_gstins(text, facts)
    facts.buyer_name = _buyer_name(lines)
    ein = re.search(r"\b(?:EIN|FEIN|Tax\s*ID|TIN)\s*(?:No\.?|Number|#)?\s*[:\-]?\s*(\d{2}-?\d{7})\b", text, re.IGNORECASE)
    facts.supplier_tax_id = ein.group(1) if ein else None
    facts.classification_codes = _classification_codes(text, lines)
    pos = re.search(r"place\s+of\s+supply\s*[:\-]?\s*([^\n]+)", text, re.IGNORECASE)
    facts.place_of_supply = pos.group(1).strip() if pos else None
    facts.reverse_charge_stated = bool(re.search(r"reverse\s+charge", text, re.IGNORECASE))
    facts.tax_heads = _tax_heads(lines)
    irn = re.search(r"\b[0-9a-f]{64}\b", text, re.IGNORECASE)
    facts.irn = irn.group(0) if irn else None
    facts.einvoice_exemption_declared = bool(
        re.search(r"not\s+required\s+to\s+prepare\s+an?\s+invoice\s+in\s+terms", text, re.IGNORECASE)
    )
    facts.is_ticket = bool(re.search(r"\bPNR\b|\bpassenger\s+name\b", text, re.IGNORECASE))
    paid = re.search(
        r"payment\s+transaction\s+id|not\s+a\s+demand\s+for\s+payment|paid\s+in\s+full|payment\s+received|^\s*paid\s*$",
        text, re.IGNORECASE | re.MULTILINE,
    )
    facts.already_paid_evidence = " ".join(paid.group(0).split()) if paid else None
    words = re.search(r"amount\s+in\s+words\s*[:\-]?\s*([^\n]+)", text, re.IGNORECASE)
    facts.amount_in_words = words.group(1).strip() if words else None
    facts.authentication = _authentication(text, facts, pdf_path)
    return facts


def merge_ai_facts(facts: ComplianceFacts, ai: Dict[str, Any]) -> ComplianceFacts:
    """Fill gaps with what the vision model saw. Facts read directly from the PDF always win."""
    if not isinstance(ai, dict):
        return facts
    clean: Dict[str, Any] = {}
    for key, value in ai.items():
        if key not in ComplianceFacts.model_fields or key == "text_checked" or value in (None, "", [], {}):
            continue
        current = getattr(facts, key)
        if key == "authentication":
            # The model may only upgrade a missing signature, and only to a visual finding it can actually see.
            if current in (None, "label_only") and value in (
                "signature_and_stamp", "signature_image", "company_stamp", "electronic_remark", "label_only",
            ):
                clean[key] = value
        elif not current:
            clean[key] = value
    try:
        merged = ComplianceFacts(**{**facts.model_dump(), **clean})
    except ValueError:
        return facts
    for field in ("supplier_gstin", "buyer_gstin"):
        value = getattr(merged, field)
        if value:
            setattr(merged, field, re.sub(r"\s", "", value).upper())
    merged.text_checked = True
    return merged


def _assign_gstins(text: str, facts: ComplianceFacts) -> None:
    headings = [
        (m.start(), bool(re.match(BUYER_HEADING, m.group(0), re.IGNORECASE)))
        for m in re.finditer(rf"\b(?:{BUYER_HEADING}|{SELLER_HEADING})\b", text, re.IGNORECASE)
    ]
    for m in re.finditer(rf"\b(?:{GSTIN})\b", text):
        before = [is_buyer for position, is_buyer in headings if position < m.start()]
        if before and before[-1]:
            facts.buyer_gstin = facts.buyer_gstin or m.group(0)
        else:
            facts.supplier_gstin = facts.supplier_gstin or m.group(0)


def _buyer_name(lines: List[str]) -> Optional[str]:
    for i, ln in enumerate(lines):
        m = re.match(
            r"(?:bill(?:ed)?\s+to|billing\s+address|buyer(?:\s+name)?|customer\s+name|recipient\s+name|passenger\s+name)\s*:?\s*(.*)$",
            ln, re.IGNORECASE,
        )
        if m:
            name = m.group(1).strip(" :") or (lines[i + 1] if i + 1 < len(lines) else "")
            if name:
                return name
    return None


def _classification_codes(text: str, lines: List[str]) -> List[str]:
    if not re.search(r"\b(?:HSN|SAC)\b", text, re.IGNORECASE):
        return []
    codes = re.findall(r"\b(?:HSN|SAC)(?:\s*/\s*SAC)?(?:\s*Code)?\s*[:\-]?\s*(\d{4,8})\b", text, re.IGNORECASE)
    if not codes:
        for ln in lines:
            if re.search(r"\d\.\d{2}$", ln):
                codes += re.findall(r"(?<=\s)(\d{4}|\d{6}|\d{8})(?=\s)", ln)
    return sorted(set(codes))


def _tax_heads(lines: List[str]) -> Dict[str, float]:
    heads: Dict[str, float] = {}
    for ln in lines:
        for m in re.finditer(rf"\b\d+(?:\.\d+)?%\s+(IGST|CGST|SGST|UTGST)\s+{MONEY}", ln, re.IGNORECASE):
            head = m.group(1).upper()
            heads[head] = round(heads.get(head, 0.0) + float(m.group(2).replace(",", "")), 2)
    if heads:
        return heads
    for ln in lines:
        m = re.match(rf"(IGST|CGST|SGST|UTGST|GST)\b.*?{MONEY}$", ln, re.IGNORECASE)
        if m:
            heads.setdefault(m.group(1).upper(), float(re.findall(MONEY, ln)[-1].replace(",", "")))
    return heads


def _authentication(text: str, facts: ComplianceFacts, pdf_path: Optional[Path]) -> Optional[str]:
    if (pdf_path and _has_digital_signature(pdf_path)) or re.search(r"digitally\s+signed\s+by", text, re.IGNORECASE):
        return "digital_signature"
    if facts.irn:
        return "irn"
    if pdf_path and _has_signature_image(pdf_path):
        return "signature_image"
    if re.search(
        r"(?:computer|system|software|electronically|digitally)[\s\-]*(?:generated|issued|produced)"
        r"|(?:no|not\s+requir\w*|does\s*n[o']t\s+(?:require|need)|without)\s+(?:any\s+|a\s+)?(?:physical\s+|manual\s+)?signature"
        r"|signature\s+(?:is\s+)?not\s+(?:required|needed|necessary)",
        text, re.IGNORECASE,
    ):
        return "electronic_remark"
    if re.search(r"authori[sz]ed\s+signat", text, re.IGNORECASE):
        return "label_only"
    return None


def _has_digital_signature(pdf_path: Path) -> bool:
    """True when the PDF carries a filled signature field. The certificate itself is not validated here."""
    try:
        fields = PdfReader(str(pdf_path)).get_fields() or {}
        return any(f.get("/FT") == "/Sig" and f.get("/V") for f in fields.values())
    except Exception:
        return False


def _has_signature_image(pdf_path: Path) -> bool:
    """Look for a small image placed right beside an 'Authorised Signatory' style label."""
    if pypdfium2 is None:
        return False
    try:
        doc = pypdfium2.PdfDocument(str(pdf_path))
    except Exception:
        return False
    try:
        for page in doc:
            images = []
            for obj in page.get_objects(max_depth=5):
                if obj.type == pdfium_raw.FPDF_PAGEOBJ_IMAGE:
                    left, bottom, right, top = (obj.get_bounds if hasattr(obj, "get_bounds") else obj.get_pos)()
                    if 15 <= right - left <= 260 and 8 <= top - bottom <= 160:
                        images.append((left, bottom, right, top))
            if not images:
                continue
            textpage = page.get_textpage()
            for label in ("authorised signat", "authorized signat", "for and on behalf"):
                search = textpage.search(label, match_case=False)
                match = search.get_next()
                while match:
                    x, y, _, _ = textpage.get_charbox(match[0])
                    for left, bottom, right, top in images:
                        if left - 90 <= x <= right + 90 and bottom - 70 <= y <= top + 70:
                            return True
                    match = search.get_next()
        return False
    except Exception:
        return False
    finally:
        doc.close()


# ---------------------------------------------------------------- helpers


def gstin_is_valid(gstin: str) -> bool:
    """Check the GSTIN layout and its base-36 check digit. Does not prove the registration is active."""
    if not re.fullmatch(GSTIN, gstin or ""):
        return False
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    total = 0
    for i, char in enumerate(gstin[:14]):
        product = alphabet.index(char) * (1 if i % 2 == 0 else 2)
        total += product // 36 + product % 36
    return alphabet[(36 - total % 36) % 36] == gstin[14]


def itc_deadline(invoice_date: date) -> date:
    """30 November after the financial year (April-March) of the invoice ends: CGST Act s.16(4)."""
    fy_end_year = invoice_date.year + (1 if invoice_date.month >= 4 else 0)
    return date(fy_end_year, 11, 30)


def words_to_number(words: str) -> Optional[int]:
    """Convert e.g. 'Rupees Two Lakh Three Hundred Ninety only' to 200390. None if not understood or has paise/cents."""
    units = {w: i for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen".split())}
    tens = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
    scales = {"thousand": 10**3, "lakh": 10**5, "lakhs": 10**5, "lac": 10**5, "million": 10**6, "crore": 10**7, "crores": 10**7}
    total = current = 0
    seen = False
    for word in re.findall(r"[a-z]+", words.lower()):
        if word in units:
            current += units[word]
        elif word in tens:
            current += tens[word]
        elif word == "hundred":
            current *= 100
        elif word in scales:
            total += current * scales[word]
            current = 0
        elif word in ("and", "only", "rupees", "rupee", "inr", "rs", "dollars", "usd"):
            continue
        else:
            return None
        seen = True
    return total + current if seen else None


def _parse_iso(value: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime(value or "", "%Y-%m-%d").date()
    except ValueError:
        return None


def _state_code(place: Optional[str]) -> Optional[str]:
    if not place:
        return None
    upper = place.upper().replace("&", "AND")
    for name, code in STATE_CODES.items():
        if name in upper:
            return code
    m = re.search(r"\b(\d{2})\b", place)
    return m.group(1) if m and m.group(1) in STATE_CODES.values() else None


def detect_jurisdiction(extracted: ExtractedInvoice) -> str:
    facts = extracted.compliance
    if facts.supplier_gstin or facts.tax_heads or extracted.currency == "INR":
        return "IN"
    return "US" if extracted.currency == "USD" else "OTHER"


# ---------------------------------------------------------------- rules


def evaluate_compliance_rules(
    extracted: ExtractedInvoice, vendor_match: VendorMatchResult, po_match: POMatchResult
) -> List[RuleEvaluation]:
    return [
        _rule_authentication(extracted),
        _rule_statutory_contents(extracted, vendor_match),
        _rule_audit_red_flags(extracted, po_match),
    ]


def _result(rule_id: str, name: str, ok: bool, summary: str, details: Dict[str, Any]) -> RuleEvaluation:
    return RuleEvaluation(
        rule_id=rule_id, rule_name=name, status="PASS" if ok else "WARN",
        severity="INFO" if ok else "REVIEW", summary=summary, details=details,
    )


def _rule_authentication(extracted: ExtractedInvoice) -> RuleEvaluation:
    name = "Signature, Stamp or Digital Authentication"
    method = extracted.compliance.authentication
    found = AUTH_LABELS.get(method or "", "")
    details = {"method": method or "none"}

    if detect_jurisdiction(extracted) != "IN":
        note = f" Found {found}." if found else ""
        return _result("R7_AUTHENTICATION", name, True,
                       f"No signature needed: neither US invoice guidance nor FAR 32.905 asks the supplier to sign.{note}", details)

    if method == "digital_signature":
        return _result("R7_AUTHENTICATION", name, True,
                       "Digitally signed, as Rule 46(q) allows. Check the certificate in a PDF reader; it is not validated here.", details)
    if method == "irn":
        return _result("R7_AUTHENTICATION", name, True,
                       "Carries an e-invoice reference (IRN). Confirm it on the government e-invoice portal.", details)
    if method in ("signature_image", "company_stamp", "signature_and_stamp"):
        return _result("R7_AUTHENTICATION", name, True,
                       f"Found {found} (Rule 46(q)). Whether it is genuine cannot be judged from the file.", details)
    if method == "electronic_remark":
        return _result("R7_AUTHENTICATION", name, True,
                       "States it is computer generated, accepted under the electronic-invoice exception to Rule 46(q). "
                       "Tax professionals differ on whether this wording alone is enough, so ask your CA for high-value bills.", details)
    if method == "label_only":
        summary = "Has an 'Authorised Signatory' line, but no signature or stamp was detected beside it (Rule 46(q))."
    else:
        summary = "No signature, stamp, digital signature, IRN or computer-generated statement was found (Rule 46(q))."
    return _result("R7_AUTHENTICATION", name, False, summary + " Ask the supplier for an authenticated copy.", details)


def _rule_statutory_contents(extracted: ExtractedInvoice, vendor_match: VendorMatchResult) -> RuleEvaluation:
    jurisdiction = detect_jurisdiction(extracted)
    if jurisdiction == "OTHER":
        return _result("R8_STATUTORY", "Statutory Invoice Contents", False,
                       f"No checklist exists for {extracted.currency} invoices; only India and US rules are covered. Check local rules manually.",
                       {"jurisdiction": "OTHER", "checks": []})

    checks = _india_checks(extracted) if jurisdiction == "IN" else _us_checks(extracted, vendor_match)
    gaps = [c for c in checks if not c["ok"]]
    label = "India GST" if jurisdiction == "IN" else "US"
    if gaps:
        summary = f"{label} checklist: {len(checks) - len(gaps)} of {len(checks)} met. Needs attention: " + " ".join(c["note"] for c in gaps)
    else:
        summary = f"{label} checklist: all {len(checks)} applicable items met."
    return _result("R8_STATUTORY", f"Statutory Invoice Contents ({label})", not gaps, summary,
                   {"jurisdiction": jurisdiction, "checks": checks})


def _check(label: str, ok: bool, note: str, ref: str) -> Dict[str, Any]:
    return {"label": label, "ok": bool(ok), "note": "" if ok else note, "ref": ref}


def _india_checks(x: ExtractedInvoice) -> List[Dict[str, Any]]:
    f = x.compliance
    tax = x.tax_amount or sum(f.tax_heads.values())
    bill_of_supply = (f.document_title or "").lower() == "bill of supply" and not tax
    overseas = (f.supplier_gstin or "").startswith("99")
    number = x.invoice_number or ""
    invoice_day = _parse_iso(x.invoice_date)

    checks = [
        _check("Titled as a tax invoice or bill of supply", f.document_title, "Not titled 'Tax Invoice' or 'Bill of Supply'.", "CGST Act s.31"),
        _check("Supplier name and address", x.vendor_name and x.vendor_address, "Supplier name or address not found.", "Rule 46(a)"),
        _check("Supplier GSTIN present and valid", f.supplier_gstin and gstin_is_valid(f.supplier_gstin),
               f"Supplier GSTIN {f.supplier_gstin} fails its check digit, so it is mistyped or false."
               if f.supplier_gstin else "Supplier GSTIN not found.", "Rule 46(a)"),
        _check("Invoice number up to 16 characters", re.fullmatch(r"[A-Za-z0-9/\-]{1,16}", number),
               "Invoice number is missing, over 16 characters, or uses symbols other than - and /.", "Rule 46(b)"),
        _check("Date of issue", invoice_day, "Date of issue not found.", "Rule 46(c)"),
        _check("Recipient name", f.buyer_name, "Recipient name not found.", "Rule 46(d)-(f)"),
        _check("HSN / SAC code", f.classification_codes, "No HSN or SAC code found.", "Rule 46(g)"),
        _check("Description of goods or services", x.line_items, "No itemised description was readable.", "Rule 46(h)"),
        _check("Value of supply", x.total_amount, "Total value not found.", "Rule 46(j)-(k)"),
    ]
    if f.buyer_gstin and not gstin_is_valid(f.buyer_gstin):
        checks.append(_check("Recipient GSTIN valid", False, f"Recipient GSTIN {f.buyer_gstin} fails its check digit.", "Rule 46(d)"))
    if bill_of_supply:
        return checks

    checks += [
        _check("Tax rate and amount", x.tax_rate_pct is not None and tax, "Tax rate or tax amount not found.", "Rule 46(l)-(m)"),
        _check("Place of supply", f.place_of_supply, "Place of supply not stated.", "Rule 46(n)"),
        _check("Reverse charge stated", f.reverse_charge_stated, "Does not say whether reverse charge applies.", "Rule 46(p)"),
    ]
    taxable = x.subtotal if x.subtotal is not None else (sum(li.amount for li in x.line_items) or None)
    if tax and x.tax_rate_pct and taxable:
        expected = round(taxable * x.tax_rate_pct / 100, 2)
        checks.append(_check("Tax equals rate x taxable value", abs(expected - tax) <= 1.0,
                             f"{x.tax_rate_pct:g}% of {format_money(taxable, x.currency)} is {format_money(expected, x.currency)}, but {format_money(tax, x.currency)} was charged.",
                             "Rule 46(l)-(m)"))
    if tax and not overseas:
        checks.append(_tax_type_check(f))
    if tax:
        checks.append(_check("Recipient GSTIN (needed to claim tax credit)", f.buyer_gstin,
                             "No recipient GSTIN: fine for a consumer purchase, but the business cannot claim the GST as credit.", "Rule 36(2)"))
        if invoice_day:
            deadline = itc_deadline(invoice_day)
            checks.append(_check("Within the tax credit time limit", date.today() <= deadline,
                                 f"The deadline to claim GST credit was {deadline.isoformat()}.", "CGST Act s.16(4)"))
    return checks


def _tax_type_check(f: ComplianceFacts) -> Dict[str, Any]:
    label, ref = "Correct type of GST (IGST or CGST + SGST)", "Rule 46(l)"
    heads = set(f.tax_heads) - {"GST"}
    if not heads:
        return _check(label, False, "Does not say whether the tax is IGST or CGST + SGST.", ref)
    local = f.tax_heads.get("SGST", f.tax_heads.get("UTGST"))
    if "IGST" not in heads and (local is None or "CGST" not in heads or abs(f.tax_heads["CGST"] - local) > 0.05):
        return _check(label, False, "CGST and SGST should both be present and equal.", ref)
    place = _state_code(f.place_of_supply)
    if place and gstin_is_valid(f.supplier_gstin or ""):
        inter_state = f.supplier_gstin[:2] != place
        if inter_state != ("IGST" in heads):
            expected = "IGST" if inter_state else "CGST + SGST"
            return _check(label, False,
                          f"Supplier state {f.supplier_gstin[:2]} and place of supply {place} call for {expected}, but {' + '.join(sorted(heads))} was charged "
                          "(supplies to an SEZ are an exception).", ref)
    return _check(label, True, "", ref)


def _us_checks(x: ExtractedInvoice, vendor_match: VendorMatchResult) -> List[Dict[str, Any]]:
    f = x.compliance
    tax_id = f.supplier_tax_id or vendor_match.tax_id
    checks = [
        _check("Payee name and address", x.vendor_name and x.vendor_address, "Payee name or address not found.", "IRS records; FAR 32.905(b)(1)(i)"),
        _check("Invoice number and date", x.invoice_number and _parse_iso(x.invoice_date), "Invoice number or date not found.", "IRS records; FAR 32.905(b)(1)(ii)"),
        _check("Description, quantity and price", x.line_items, "No itemised description was readable, so the business purpose is unclear.", "IRS records; FAR 32.905(b)(1)(iv)"),
        _check("Amount", x.total_amount, "Amount not found.", "IRS records"),
        _check("Payee taxpayer ID on file", tax_id,
               "No taxpayer ID on the invoice or vendor record. Collect a Form W-9 before paying; 24% backup withholding can apply without one.", "IRS Form W-9"),
    ]
    if x.tax_amount and x.tax_rate_pct and x.subtotal:
        expected = round(x.subtotal * x.tax_rate_pct / 100, 2)
        checks.append(_check("Sales tax equals rate x subtotal", abs(expected - x.tax_amount) <= 1.0,
                             f"{x.tax_rate_pct:g}% of {format_money(x.subtotal, x.currency)} is {format_money(expected, x.currency)}, but {format_money(x.tax_amount, x.currency)} was charged.",
                             "Arithmetic"))
    return checks


def _rule_audit_red_flags(extracted: ExtractedInvoice, po_match: POMatchResult) -> RuleEvaluation:
    f = extracted.compliance
    flags: List[str] = []
    if f.already_paid_evidence:
        flags.append(f"Appears to be already paid ('{f.already_paid_evidence}'). Treat it as a reimbursement or receipt, not a bill to pay again.")

    issued = _parse_iso(extracted.invoice_date)
    today = datetime.utcnow().date()
    if issued and issued > today + timedelta(days=1):
        flags.append(f"Dated in the future ({extracted.invoice_date}).")
    # An invoice tied to a known PO is expected; an old one with no PO is more likely a stray or repeat claim.
    if issued and not po_match.matched and (today - issued).days > config.POLICY_CONFIG["stale_invoice_days"]:
        flags.append(f"Old invoice with no PO: issued {(today - issued).days} days ago.")
    due = _parse_iso(extracted.due_date)
    if issued and due and due < issued:
        flags.append("The due date is before the invoice date.")

    if f.amount_in_words and extracted.total_amount is not None:
        in_words = words_to_number(f.amount_in_words)
        if in_words is not None and abs(in_words - extracted.total_amount) >= 1:
            flags.append(f"The amount in words ({in_words:,}) does not match the total ({format_money(extracted.total_amount, extracted.currency)}).")

    if config.COMPANY_NAME and f.buyer_name:
        ratio = SequenceMatcher(None, config.COMPANY_NAME.lower(), f.buyer_name.lower()).ratio()
        if ratio < 0.7 and config.COMPANY_NAME.lower() not in f.buyer_name.lower():
            flags.append(f"Billed to '{f.buyer_name}', not {config.COMPANY_NAME}.")
    if config.COMPANY_GSTIN and f.buyer_gstin and f.buyer_gstin != config.COMPANY_GSTIN:
        flags.append(f"Recipient GSTIN {f.buyer_gstin} is not your company's.")

    summary = " ".join(flags) if flags else "No signs of prior payment, date problems or mismatched amounts."
    return _result("R9_RED_FLAGS", "Audit Red Flags", not flags, summary, {"flags": flags})
