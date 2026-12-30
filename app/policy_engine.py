"""Stage 3: Deterministic Policy & Compliance Engine (Pure Python — Zero LLM Math)."""

import re
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import List, Dict, Any, Optional

from app.config import POLICY_CONFIG
from app.database import list_runs
from app.schemas import (
    ExtractedInvoice,
    VendorMatchResult,
    POMatchResult,
    RuleEvaluation,
)


def _normalize_inv_stem(inv_num: Optional[str]) -> str:
    if not inv_num:
        return ""
    s = inv_num.upper().strip()
    s = re.sub(r"[-_/]?(?:REV|R|V|COPY|DUP|RESEND)\d*$", "", s)
    s = re.sub(r"[-_/][A-Z]$", "", s)
    return re.sub(r"[^A-Z0-9]", "", s)


def evaluate_all_rules(
    extracted: ExtractedInvoice,
    vendor_match: VendorMatchResult,
    po_match: POMatchResult,
) -> List[RuleEvaluation]:
    return [
        _rule_approved_vendor(extracted, vendor_match),
        _rule_mandatory_fields(extracted),
        _rule_duplicate_detection(extracted, vendor_match),
        _rule_po_matching(extracted, po_match),
        _rule_arithmetic_integrity(extracted),
        _rule_po_balance_and_tolerance(extracted, po_match),
    ]


def _rule_approved_vendor(
    extracted: ExtractedInvoice, vendor_match: VendorMatchResult
) -> RuleEvaluation:
    if vendor_match.matched and vendor_match.status == "ACTIVE":
        method_label = (
            "exact match"
            if vendor_match.match_method == "exact"
            else f"fuzzy match ({int(vendor_match.similarity_score * 100)}% similarity)"
        )
        return RuleEvaluation(
            rule_id="R1_VENDOR",
            rule_name="Approved Vendor Check",
            status="PASS",
            severity="INFO",
            summary=f"Verified active vendor {vendor_match.canonical_name} ({vendor_match.vendor_id}) via {method_label}.",
            details={
                "extracted_vendor": extracted.vendor_name,
                "canonical_vendor": vendor_match.canonical_name,
                "vendor_id": vendor_match.vendor_id,
                "similarity": vendor_match.similarity_score,
            },
        )

    return RuleEvaluation(
        rule_id="R1_VENDOR",
        rule_name="Approved Vendor Check",
        status="FAIL",
        severity="BLOCKING",
        summary=f"Vendor '{extracted.vendor_name or 'Unknown'}' is NOT in the approved active vendor master list.",
        details={
            "extracted_vendor": extracted.vendor_name,
            "closest_similarity": vendor_match.similarity_score,
        },
    )


def _rule_mandatory_fields(extracted: ExtractedInvoice) -> RuleEvaluation:
    missing = []
    if not extracted.vendor_name:
        missing.append("Vendor Name")
    if not extracted.invoice_number:
        missing.append("Invoice Number")
    if not extracted.invoice_date:
        missing.append("Invoice Date")
    if extracted.total_amount is None or extracted.total_amount <= 0:
        missing.append("Grand Total Amount")

    if not missing:
        if extracted.overall_confidence < POLICY_CONFIG["auto_approve_min_confidence"]:
            return RuleEvaluation(
                rule_id="R2_FIELDS",
                rule_name="Mandatory Fields & Confidence",
                status="WARN",
                severity="REVIEW",
                summary=(
                    f"All mandatory fields extracted, but overall extraction confidence "
                    f"({int(extracted.overall_confidence * 100)}%) is below auto-approval floor "
                    f"({int(POLICY_CONFIG['auto_approve_min_confidence'] * 100)}%)."
                ),
                details={"missing_fields": [], "confidence": extracted.overall_confidence},
            )
        return RuleEvaluation(
            rule_id="R2_FIELDS",
            rule_name="Mandatory Fields & Confidence",
            status="PASS",
            severity="INFO",
            summary=f"All mandatory fields present with {int(extracted.overall_confidence * 100)}% extraction confidence.",
            details={"missing_fields": [], "confidence": extracted.overall_confidence},
        )

    return RuleEvaluation(
        rule_id="R2_FIELDS",
        rule_name="Mandatory Fields & Confidence",
        status="FAIL",
        severity="BLOCKING",
        summary=f"Missing critical invoice field(s): {', '.join(missing)}.",
        details={"missing_fields": missing, "confidence": extracted.overall_confidence},
    )


def _rule_duplicate_detection(
    extracted: ExtractedInvoice, vendor_match: VendorMatchResult
) -> RuleEvaluation:
    past_runs = list_runs()
    cur_inv = (extracted.invoice_number or "").strip().upper()
    cur_stem = _normalize_inv_stem(cur_inv)
    cur_amt = extracted.total_amount
    window_cutoff = datetime.utcnow() - timedelta(days=POLICY_CONFIG["duplicate_window_days"])

    for r in past_runs:
        if r["final_status"] in ("REJECTED", "REJECTED_BY_HUMAN"):
            continue

        same_vendor = (
            (vendor_match.vendor_id and r.get("vendor_id") == vendor_match.vendor_id)
            or (
                extracted.vendor_name
                and r.get("vendor_name")
                and SequenceMatcher(
                    None, extracted.vendor_name.lower(), r["vendor_name"].lower()
                ).ratio()
                > 0.85
            )
        )
        if not same_vendor:
            continue

        prev_inv = (r.get("invoice_number") or "").strip().upper()
        prev_stem = _normalize_inv_stem(prev_inv)
        prev_amt = r.get("total_amount")

        if cur_inv and prev_inv and cur_inv == prev_inv:
            return RuleEvaluation(
                rule_id="R3_DUPLICATE",
                rule_name="Duplicate & Near-Duplicate Check",
                status="FAIL",
                severity="BLOCKING",
                summary=f"Exact duplicate detected: invoice {cur_inv} was already processed in run {r['run_id']} ({r['created_at'][:10]}).",
                details={
                    "duplicate_type": "exact",
                    "original_run_id": r["run_id"],
                    "original_invoice_number": prev_inv,
                    "original_date": r.get("invoice_date"),
                    "original_amount": prev_amt,
                },
            )

        try:
            run_dt = datetime.fromisoformat(r["created_at"].replace("Z", ""))
        except ValueError:
            run_dt = datetime.utcnow()

        same_amount = (
            cur_amt is not None and prev_amt is not None and abs(cur_amt - prev_amt) <= 0.01
        )
        if cur_stem and prev_stem and cur_stem == prev_stem and same_amount and run_dt >= window_cutoff:
            return RuleEvaluation(
                rule_id="R3_DUPLICATE",
                rule_name="Duplicate & Near-Duplicate Check",
                status="FAIL",
                severity="BLOCKING",
                summary=(
                    f"Near-duplicate double billing detected: '{cur_inv}' matches prior invoice "
                    f"'{prev_inv}' (${prev_amt:,.2f}, processed {r['created_at'][:10]}, {r['run_id']}) "
                    f"with identical vendor and amount."
                ),
                details={
                    "duplicate_type": "near_duplicate",
                    "original_run_id": r["run_id"],
                    "original_invoice_number": prev_inv,
                    "current_invoice_number": cur_inv,
                    "normalized_stem": cur_stem,
                    "original_date": r.get("invoice_date"),
                    "original_amount": prev_amt,
                },
            )

    return RuleEvaluation(
        rule_id="R3_DUPLICATE",
        rule_name="Duplicate & Near-Duplicate Check",
        status="PASS",
        severity="INFO",
        summary=f"No exact or near-duplicate invoices found within the {POLICY_CONFIG['duplicate_window_days']}-day lookback window.",
        details={"checked_runs": len(past_runs)},
    )


def _rule_po_matching(
    extracted: ExtractedInvoice, po_match: POMatchResult
) -> RuleEvaluation:
    if po_match.matched and po_match.match_method == "explicit":
        return RuleEvaluation(
            rule_id="R4_PO_MATCH",
            rule_name="Purchase Order Match",
            status="PASS",
            severity="INFO",
            summary=f"Explicitly matched {po_match.po_number} (PO ceiling: ${po_match.po_total:,.2f}).",
            details={
                "po_number": po_match.po_number,
                "match_method": "explicit",
                "po_total": po_match.po_total,
            },
        )

    if po_match.matched and po_match.match_method == "inferred":
        return RuleEvaluation(
            rule_id="R4_PO_MATCH",
            rule_name="Purchase Order Match",
            status="WARN",
            severity="REVIEW",
            summary=(
                f"PO reference missing on invoice; inferred {po_match.po_number} "
                f"({int(po_match.match_confidence * 100)}% match via line items & amount). Requires human confirmation."
            ),
            details={
                "po_number": po_match.po_number,
                "match_method": "inferred",
                "match_confidence": po_match.match_confidence,
                "po_total": po_match.po_total,
            },
        )

    return RuleEvaluation(
        rule_id="R4_PO_MATCH",
        rule_name="Purchase Order Match",
        status="FAIL",
        severity="BLOCKING",
        summary=po_match.notes or "No matching Purchase Order found in procurement system.",
        details={"extracted_po": extracted.po_number, "match_method": "none"},
    )


def _rule_arithmetic_integrity(extracted: ExtractedInvoice) -> RuleEvaluation:
    if extracted.total_amount is None:
        return RuleEvaluation(
            rule_id="R5_ARITHMETIC",
            rule_name="Arithmetic & Tax Integrity",
            status="FAIL",
            severity="BLOCKING",
            summary="Cannot verify arithmetic because invoice grand total is missing.",
            details={},
        )

    line_sum = round(sum(li.amount for li in extracted.line_items), 2) if extracted.line_items else None
    tax = round(extracted.tax_amount or 0.0, 2)
    printed_subtotal = round(extracted.subtotal, 2) if extracted.subtotal is not None else line_sum
    expected_total = round((printed_subtotal or 0.0) + tax, 2) if printed_subtotal is not None else extracted.total_amount
    diff = round(extracted.total_amount - expected_total, 2)

    bad_lines = []
    for li in extracted.line_items:
        calc_line = round(li.quantity * li.unit_price, 2)
        if abs(calc_line - li.amount) > POLICY_CONFIG["math_rounding_tolerance"]:
            bad_lines.append({
                "description": li.description,
                "expected": calc_line,
                "printed": li.amount,
            })

    if abs(diff) > POLICY_CONFIG["math_rounding_tolerance"] or bad_lines:
        return RuleEvaluation(
            rule_id="R5_ARITHMETIC",
            rule_name="Arithmetic & Tax Integrity",
            status="FAIL",
            severity="BLOCKING",
            summary=(
                f"Arithmetic mismatch: printed total is ${extracted.total_amount:,.2f}, "
                f"but subtotal (${printed_subtotal or 0:,.2f}) + tax (${tax:,.2f}) = ${expected_total:,.2f} "
                f"(discrepancy: ${diff:+,.2f})."
            ),
            details={
                "line_sum": line_sum,
                "printed_subtotal": printed_subtotal,
                "tax_amount": tax,
                "expected_total": expected_total,
                "printed_total": extracted.total_amount,
                "discrepancy": diff,
                "bad_lines": bad_lines,
            },
        )

    tax_note = "tax bundled in line prices" if extracted.tax_embedded else f"tax ${tax:,.2f}"
    return RuleEvaluation(
        rule_id="R5_ARITHMETIC",
        rule_name="Arithmetic & Tax Integrity",
        status="PASS",
        severity="INFO",
        summary=f"Deterministic math verified: line items + {tax_note} = ${extracted.total_amount:,.2f}.",
        details={
            "line_sum": line_sum,
            "tax_amount": tax,
            "printed_total": extracted.total_amount,
            "discrepancy": diff,
        },
    )


def _rule_po_balance_and_tolerance(
    extracted: ExtractedInvoice, po_match: POMatchResult
) -> RuleEvaluation:
    if not po_match.matched or extracted.total_amount is None:
        return RuleEvaluation(
            rule_id="R6_TOLERANCE",
            rule_name="PO Balance, Split-Billing & Price Tolerance",
            status="FAIL" if not po_match.matched else "WARN",
            severity="REVIEW",
            summary="Skipped PO tolerance validation because no valid Purchase Order was matched.",
            details={},
        )

    prior = round(po_match.prior_invoiced, 2)
    current = round(extracted.total_amount, 2)
    cumulative = round(prior + current, 2)
    po_total = round(po_match.po_total, 2)
    overage_usd = round(cumulative - po_total, 2)
    overage_pct = round((overage_usd / po_total) * 100.0, 2) if po_total > 0 else 0.0
    utilization_pct = round((cumulative / po_total) * 100.0, 1) if po_total > 0 else 0.0

    max_allowed_overage = min(po_total * (POLICY_CONFIG["po_tolerance_pct"] / 100.0), POLICY_CONFIG["po_tolerance_abs"])
    price_variances = _check_unit_price_creep(extracted, po_match)

    details = {
        "po_total": po_total,
        "prior_invoiced": prior,
        "current_invoice": current,
        "cumulative_total": cumulative,
        "overage_usd": overage_usd,
        "overage_pct": overage_pct,
        "utilization_pct": utilization_pct,
        "max_allowed_overage_usd": round(max_allowed_overage, 2),
        "is_split_po": prior > 0,
        "price_variances": price_variances,
    }

    if overage_usd > max_allowed_overage:
        if prior > 0:
            summary = (
                f"Split-PO Overrun: Prior invoiced ${prior:,.2f} + current ${current:,.2f} = "
                f"${cumulative:,.2f} vs. {po_match.po_number} ceiling of ${po_total:,.2f} "
                f"(+${overage_usd:,.2f} / +{overage_pct:.1f}% over limit, exceeds ±{POLICY_CONFIG['po_tolerance_pct']}% / ${POLICY_CONFIG['po_tolerance_abs']:.0f} tolerance)."
            )
        elif price_variances:
            top = price_variances[0]
            summary = (
                f"Price Creep & PO Overrun: Total ${current:,.2f} exceeds {po_match.po_number} (${po_total:,.2f}) by "
                f"+${overage_usd:,.2f} (+{overage_pct:.1f}%). '{top['description']}' billed at "
                f"${top['invoice_unit_price']:,.2f} vs. PO rate ${top['po_unit_price']:,.2f} (+{top['variance_pct']:.1f}%)."
            )
        else:
            summary = (
                f"Exceeds PO ceiling by +${overage_usd:,.2f} (+{overage_pct:.1f}%), above policy tolerance "
                f"(max +${max_allowed_overage:,.2f})."
            )
        return RuleEvaluation(
            rule_id="R6_TOLERANCE",
            rule_name="PO Balance, Split-Billing & Price Tolerance",
            status="WARN",
            severity="REVIEW",
            summary=summary,
            details=details,
        )

    if price_variances:
        top = price_variances[0]
        return RuleEvaluation(
            rule_id="R6_TOLERANCE",
            rule_name="PO Balance, Split-Billing & Price Tolerance",
            status="WARN",
            severity="REVIEW",
            summary=(
                f"Unit-price variance detected on '{top['description']}': billed at "
                f"${top['invoice_unit_price']:,.2f} vs. contracted ${top['po_unit_price']:,.2f} (+{top['variance_pct']:.1f}%)."
            ),
            details=details,
        )

    if overage_usd > 0.01:
        return RuleEvaluation(
            rule_id="R6_TOLERANCE",
            rule_name="PO Balance, Split-Billing & Price Tolerance",
            status="PASS",
            severity="INFO",
            summary=(
                f"Minor overage of +${overage_usd:,.2f} (+{overage_pct:.2f}%) is within policy auto-approve tolerance "
                f"(≤ ${max_allowed_overage:,.2f})."
            ),
            details=details,
        )

    split_label = f"Split-PO cumulative ${cumulative:,.2f}" if prior > 0 else f"${current:,.2f}"
    return RuleEvaluation(
        rule_id="R6_TOLERANCE",
        rule_name="PO Balance, Split-Billing & Price Tolerance",
        status="PASS",
        severity="INFO",
        summary=f"Within PO budget: {split_label} / ${po_total:,.2f} ({utilization_pct:.1f}% PO utilization).",
        details=details,
    )


def _check_unit_price_creep(
    extracted: ExtractedInvoice, po_match: POMatchResult
) -> List[Dict[str, Any]]:
    variances = []
    if not extracted.line_items or not po_match.po_line_items:
        return variances

    for inv_li in extracted.line_items:
        best_po_li = None
        best_sim = 0.0
        for po_li in po_match.po_line_items:
            sim = SequenceMatcher(None, inv_li.description.lower(), po_li.description.lower()).ratio()
            if sim > best_sim:
                best_sim = sim
                best_po_li = po_li

        if best_po_li and best_sim >= 0.65 and best_po_li.unit_price > 0:
            pct_diff = ((inv_li.unit_price - best_po_li.unit_price) / best_po_li.unit_price) * 100.0
            if pct_diff > POLICY_CONFIG["unit_price_tolerance_pct"]:
                variances.append({
                    "description": inv_li.description,
                    "po_unit_price": best_po_li.unit_price,
                    "invoice_unit_price": inv_li.unit_price,
                    "variance_usd": round(inv_li.unit_price - best_po_li.unit_price, 2),
                    "variance_pct": round(pct_diff, 2),
                })
    return variances
