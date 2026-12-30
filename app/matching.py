"""Stage 2: Vendor Normalization, Fuzzy Matching, and Explicit/Inferred PO Lookup."""

import re
from difflib import SequenceMatcher
from typing import Dict, Any, Optional

from app.config import POLICY_CONFIG
from app.database import list_vendors, list_purchase_orders, get_purchase_order
from app.schemas import ExtractedInvoice, VendorMatchResult, POMatchResult, LineItem


LEGAL_SUFFIXES = re.compile(
    r"\b(inc\.?|llc\.?|ltd\.?|limited|pvt\.?|private|pbc|corp\.?|corporation|company|co\.?|group|plc)\b",
    re.IGNORECASE,
)


def normalize_company_name(name: Optional[str]) -> str:
    if not name:
        return ""
    cleaned = LEGAL_SUFFIXES.sub("", name.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def text_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def match_vendor(vendor_name: Optional[str]) -> VendorMatchResult:
    if not vendor_name:
        return VendorMatchResult(matched=False, match_method="none")

    vendors = list_vendors()
    norm_input = normalize_company_name(vendor_name)
    best_match: Optional[Dict[str, Any]] = None
    best_score = 0.0
    best_method = "none"

    for v in vendors:
        if v["name"].strip().lower() == vendor_name.strip().lower():
            return VendorMatchResult(
                matched=True,
                vendor_id=v["vendor_id"],
                canonical_name=v["name"],
                vendor_email=v["email"],
                tax_id=v["tax_id"] or None,
                status=v["status"],
                similarity_score=1.0,
                match_method="exact",
            )

        norm_v = normalize_company_name(v["name"])
        raw_sim = text_similarity(vendor_name, v["name"])
        norm_sim = text_similarity(norm_input, norm_v) if (norm_input and norm_v) else 0.0
        score = max(raw_sim, norm_sim)
        if score > best_score:
            best_score = score
            best_match = v
            best_method = "fuzzy"

    if best_match and best_score >= POLICY_CONFIG["vendor_fuzzy_threshold"]:
        return VendorMatchResult(
            matched=True,
            vendor_id=best_match["vendor_id"],
            canonical_name=best_match["name"],
            vendor_email=best_match["email"],
            tax_id=best_match["tax_id"] or None,
            status=best_match["status"],
            similarity_score=round(best_score, 3),
            match_method=best_method,
        )

    return VendorMatchResult(
        matched=False,
        similarity_score=round(best_score, 3),
        match_method="none",
    )


def match_purchase_order(
    extracted: ExtractedInvoice, vendor_match: VendorMatchResult
) -> POMatchResult:
    if extracted.po_number:
        po = get_purchase_order(extracted.po_number)
        problem = None
        if po and vendor_match.matched and po["vendor_id"] != vendor_match.vendor_id:
            problem = f"Invoice from {vendor_match.canonical_name} cites {po['po_number']}, which was issued to a different vendor."
        elif po and po["status"] == "CANCELLED":
            problem = f"Invoice cites {po['po_number']}, which has been cancelled."
        if problem:
            return POMatchResult(matched=False, po_number=po["po_number"], match_method="none", notes=problem)
        if po:
            return POMatchResult(
                matched=True,
                po_number=po["po_number"],
                match_method="explicit",
                match_confidence=1.0,
                po_total=po["po_total"],
                po_currency=po["currency"],
                prior_invoiced=po["prior_invoiced"],
                remaining_before=po["remaining_balance"],
                po_line_items=[LineItem(**li) for li in po["line_items"]],
                notes=f"Directly matched explicit reference {po['po_number']} in procurement ledger.",
            )
        return POMatchResult(
            matched=False,
            po_number=extracted.po_number,
            match_method="none",
            notes=f"Invoice referenced {extracted.po_number}, which does not exist in the procurement system.",
        )

    if not vendor_match.matched or not vendor_match.vendor_id:
        return POMatchResult(
            matched=False,
            match_method="none",
            notes="No PO number on invoice, and the vendor is not in the vendor master, so a PO could not be inferred.",
        )

    candidate_pos = [
        po
        for po in list_purchase_orders()
        if po["vendor_id"] == vendor_match.vendor_id
        and po["status"] in ("OPEN", "PARTIALLY_INVOICED")
        and po["currency"] == extracted.currency
    ]
    if not candidate_pos:
        return POMatchResult(
            matched=False,
            match_method="none",
            notes=f"No open {extracted.currency} Purchase Orders found for vendor {vendor_match.canonical_name}.",
        )

    best_po = None
    best_score = 0.0
    for po in candidate_pos:
        score = _score_po_inference(extracted, po)
        if score > best_score:
            best_score = score
            best_po = po

    if best_po and best_score >= POLICY_CONFIG["po_infer_threshold"]:
        return POMatchResult(
            matched=True,
            po_number=best_po["po_number"],
            match_method="inferred",
            match_confidence=round(best_score, 3),
            po_total=best_po["po_total"],
            po_currency=best_po["currency"],
            prior_invoiced=best_po["prior_invoiced"],
            remaining_before=best_po["remaining_balance"],
            po_line_items=[LineItem(**li) for li in best_po["line_items"]],
            notes=(
                f"PO number was missing on the invoice. Inferred {best_po['po_number']} "
                f"({int(best_score * 100)}% confidence) by matching vendor + line-item descriptions + amount proximity."
            ),
        )

    return POMatchResult(
        matched=False,
        match_method="none",
        notes="No explicit PO printed and open POs for this vendor did not match line items closely enough.",
    )


def _score_po_inference(extracted: ExtractedInvoice, po: Dict[str, Any]) -> float:
    inv_descs = [li.description for li in extracted.line_items]
    po_descs = [li["description"] for li in po["line_items"]]

    if inv_descs and po_descs:
        item_scores = [max(text_similarity(idesc, pdesc) for pdesc in po_descs) for idesc in inv_descs]
        line_score = sum(item_scores) / len(item_scores)
    else:
        line_score = 0.0

    inv_total = extracted.total_amount or 0.0
    po_ref = po["remaining_balance"] or po["po_total"]
    if inv_total > 0 and po_ref > 0:
        ratio_diff = abs(inv_total - po_ref) / po_ref
        amt_score = max(0.0, 1.0 - min(ratio_diff, 1.0))
    else:
        amt_score = 0.0

    return round(0.70 * line_score + 0.30 * amt_score, 3)
