"""Stage 4: Plain-English Decision Synthesis & Auto-Drafted Vendor Communication."""

from typing import List
from app.money import format_money
from app.schemas import (
    ExtractedInvoice,
    VendorMatchResult,
    POMatchResult,
    RuleEvaluation,
    DecisionOutput,
)


def synthesize_decision(
    extracted: ExtractedInvoice,
    vendor_match: VendorMatchResult,
    po_match: POMatchResult,
    rules: List[RuleEvaluation],
) -> DecisionOutput:
    blocking_fails = [r for r in rules if r.status == "FAIL" and r.severity == "BLOCKING"]
    all_fails = [r for r in rules if r.status == "FAIL"]
    # A skipped check is a side effect of another finding, so it is not reported or scored twice.
    warnings = [r for r in rules if r.status == "WARN" and not r.details.get("skipped")]
    cur = extracted.currency

    rule_map = {r.rule_id: r for r in rules}
    vendor_display = vendor_match.canonical_name or extracted.vendor_name or "Unknown Vendor"
    inv_num = extracted.invoice_number or "Unnumbered Invoice"
    amt_str = f"{format_money(extracted.total_amount, cur)}" if extracted.total_amount is not None else "an unspecified amount"

    risk_score = 0
    for r in rules:
        if r.status == "FAIL":
            risk_score += 35 if r.rule_id in ("R1_VENDOR", "R3_DUPLICATE") else 25
        elif r in warnings:
            # Paperwork gaps matter less than money or identity problems.
            risk_score += 10 if r.rule_id in ("R7_AUTHENTICATION", "R8_STATUTORY", "R9_RED_FLAGS") else 20
    if extracted.is_scanned_image:
        risk_score += 5
    risk_score = min(100, max(2, risk_score))

    if blocking_fails:
        reasons_bullets = [f"• {r.rule_name}: {r.summary}" for r in all_fails]

        if rule_map["R3_DUPLICATE"].status == "FAIL":
            dup = rule_map["R3_DUPLICATE"].details
            headline = f"Rejected — Potential Duplicate Billing ({inv_num} vs {dup.get('original_invoice_number')})"
            plain_reason = (
                f"We blocked payment for {vendor_display} ({inv_num}, {amt_str}) because it appears to be a duplicate "
                f"of invoice {dup.get('original_invoice_number')} for {format_money(dup.get('original_amount'), cur)}, which was "
                f"already processed in {dup.get('original_run_id')} on {dup.get('original_date')}. "
                f"Stopping this automatically prevents a {amt_str} double payment."
            )
            action = "Do not schedule payment. Send the drafted rejection notice below to confirm whether this was an accidental re-send."
        else:
            issue_names = ", ".join(r.rule_name for r in all_fails)
            headline = f"Rejected — {len(all_fails)} Compliance Failure{'s' if len(all_fails) != 1 else ''}"
            plain_reason = (
                f"Invoice {inv_num} from {vendor_display} ({amt_str}) failed mandatory AP controls ({issue_names}) "
                f"and cannot enter the payment queue:\n" + "\n".join(reasons_bullets)
            )
            action = "Hold invoice and send the itemized rejection email below so the vendor can remediate and re-submit."

        email_subject = f"Action Required: Invoice {inv_num} Cannot Be Processed"
        email_lines = [
            f"Hi {vendor_display} Billing Team,",
            "",
            f"We received your invoice {inv_num} ({amt_str}), however our Accounts Payable verification flagged the following issue(s) that must be resolved before we can schedule payment:",
            "",
            *reasons_bullets,
            "",
            "Please submit a corrected invoice (or complete vendor onboarding documentation if applicable) referencing a valid Purchase Order number so we can expedite payment.",
            "",
            "Best regards,",
            "Accounts Payable Operations",
        ]
        return DecisionOutput(
            decision="REJECTED",
            headline=headline,
            plain_english_reasoning=plain_reason,
            recommended_action=action,
            vendor_email_subject=email_subject,
            vendor_email_body="\n".join(email_lines),
            risk_score=risk_score,
        )

    if all_fails:
        # Only an unknown vendor and/or missing PO: the invoice itself is sound, so a person decides.
        findings = all_fails + warnings
        bullets = [f"• {r.rule_name}: {r.summary}" for r in findings]
        gaps = []
        if rule_map["R1_VENDOR"].status == "FAIL":
            gaps.append("Vendor Not Onboarded")
        if rule_map["R4_PO_MATCH"].status == "FAIL":
            gaps.append("No Purchase Order")
        math_note = "its arithmetic checks out, " if rule_map["R5_ARITHMETIC"].status == "PASS" else ""
        return DecisionOutput(
            decision="FLAGGED_FOR_REVIEW",
            headline=f"Flagged for Review — {' & '.join(gaps)}",
            plain_english_reasoning=(
                f"Invoice {inv_num} from {vendor_display} ({amt_str}) was read successfully, {math_note}"
                f"and it is not a duplicate. It cannot be paid automatically until someone resolves:\n" + "\n".join(bullets)
            ),
            recommended_action=(
                "Confirm the purchase is legitimate with whoever ordered it. Then onboard the vendor or raise a PO as needed, "
                "or approve it as a one-off non-PO expense with an audit note."
            ),
            vendor_email_subject=f"Information Needed: Invoice {inv_num}",
            vendor_email_body="\n".join([
                f"Hi {vendor_display} Billing Team,",
                "",
                f"We received your invoice {inv_num} ({amt_str}) and it is on hold pending the following:",
                "",
                *bullets,
                "",
                "Please send the Purchase Order number or the name of your contact at our company who placed the order, "
                "along with your vendor onboarding details if you have not billed us before.",
                "",
                "Best regards,",
                "Accounts Payable Operations",
            ]),
            risk_score=risk_score,
        )

    if warnings:
        warn_bullets = [f"• {r.rule_name}: {r.summary}" for r in warnings]
        tol_rule = rule_map["R6_TOLERANCE"]
        po_rule = rule_map["R4_PO_MATCH"]
        tol_details = tol_rule.details or {}

        if tol_rule.status == "WARN" and tol_details.get("is_split_po"):
            over_usd = tol_details.get("overage_usd", 0)
            headline = (
                f"Flagged for Review — Split-PO Overrun (+{format_money(over_usd, cur)} / "
                f"+{tol_details.get('overage_pct', 0):.1f}% over {po_match.po_number})"
            )
            plain_reason = (
                f"Although {inv_num} ({amt_str}) is smaller than {po_match.po_number}'s {format_money(po_match.po_total, cur)} ceiling on its own, "
                f"we already approved {format_money(po_match.prior_invoiced, cur)} on this PO previously. Approving this bill would push cumulative spend "
                f"to {format_money(tol_details.get('cumulative_total', 0), cur)} ({tol_details.get('utilization_pct', 0):.1f}% of PO), exceeding our 2% / $50 tolerance."
            )
            action = f"Review with the budget owner to either approve a PO amendment for +{format_money(over_usd, cur)} or request a revised invoice from the vendor."
        elif po_rule.status == "WARN" and tol_rule.status == "WARN":
            headline = f"Flagged for Review — Scanned Invoice Missing PO + Price Variance (+{tol_details.get('overage_pct', 0):.1f}%)"
            plain_reason = (
                f"This scanned invoice ({inv_num}, {amt_str}) arrived without a PO number. Our matching engine linked it to "
                f"{po_match.po_number} ({int(po_match.match_confidence * 100)}% confidence) based on vendor and line items, and immediately caught "
                f"a price increase exceeding our 2% tolerance threshold:\n" + "\n".join(warn_bullets)
            )
            action = "Confirm the inferred PO match and dispute the unit-price variance with the vendor using the drafted email below."
        else:
            headline = f"Flagged for Review — {len(warnings)} Policy Exception(s) Detected"
            plain_reason = (
                f"Invoice {inv_num} from {vendor_display} ({amt_str}) passed core vendor and duplicate checks, "
                f"but requires quick AP sign-off for:\n" + "\n".join(warn_bullets)
            )
            action = "Review the exception details and either approve with an audit note or request clarification from the vendor."

        email_subject = f"Clarification Needed: Invoice {inv_num} ({po_match.po_number or 'Missing PO Reference'})"
        email_lines = [
            f"Hi {vendor_display} Billing Team,",
            "",
            f"We are reviewing invoice {inv_num} ({amt_str}) and paused processing due to the following discrepancy against our Purchase Order records:",
            "",
            *warn_bullets,
            "",
            "Could you please confirm the pricing/PO balance or issue an updated invoice (or credit memo) so we can clear this for payment?",
            "",
            "Best regards,",
            "Accounts Payable Operations",
        ]
        return DecisionOutput(
            decision="FLAGGED_FOR_REVIEW",
            headline=headline,
            plain_english_reasoning=plain_reason,
            recommended_action=action,
            vendor_email_subject=email_subject,
            vendor_email_body="\n".join(email_lines),
            risk_score=risk_score,
        )

    return DecisionOutput(
        decision="AUTO_APPROVED",
        headline=f"Auto-Approved — Clean 3-Way Policy Match ({po_match.po_number})",
        plain_english_reasoning=(
            f"Invoice {inv_num} from approved vendor {vendor_display} ({amt_str}) matched {po_match.po_number} cleanly "
            f"with verified arithmetic, zero duplicates, and spend within the authorized PO ceiling. "
            f"No human intervention required."
        ),
        recommended_action=f"Automatically queued for payment under vendor terms; {po_match.po_number} remaining balance updated.",
        risk_score=risk_score,
    )
