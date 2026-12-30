"""Regression tests for real-world layouts: non-USD currencies, varied dates, and non-PO vendors."""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import database
from app.extractor import _extract_local, _parse_date
from app.matching import match_purchase_order, match_vendor
from app.policy_engine import evaluate_all_rules
from app.reasoning import synthesize_decision
from app.schemas import ExtractedInvoice

SUBSCRIPTION = """AB12CD3E-0004 · ₹1,180.00 due November 24, 2026 Page 1 of 1
Invoice
Invoice number AB12CD3E-0004
Date of issue November 24, 2026
Date due November 30, 2026
Example Software, PBC
1 Example Street
Bill to
SOME CUSTOMER LIMITED
Description Qty Unit price Tax Amount
Example Pro
Nov 24–Dec 24, 2026
1 ₹1,000.00 18% ₹1,000.00
Subtotal ₹1,000.00
Total excluding tax ₹1,000.00
GST - India (18% on ₹1,000.00) ₹180.00
Total ₹1,180.00
Amount due ₹1,180.00"""

TRAVEL = """Bill Of Supply
(Original For Recipient) EXAMPLE AIRWAYS LIMITED
Address : Example Airport
Invoice Number : EX261200000001
Invoice Date : 13-12-2026
Flight No : 100 Flight Date : 14-12-2026
Amount In INR
Description SAC Code
Value Total Total Invoice Value
Air Ticket charges 996425 - - 9,000.00 9,000.00
Processing Fee 996425 - - 500.00 500.00
Airport Taxes-Pass Through - - - - 1,500.00
Grand Total 9,500.00 1,500.00 11,000.00 11,000.00"""

MARKETPLACE = """Tax Invoice/Bill of Supply/Cash Memo
(Original for Recipient)
*Example Marketplace Pvt. Ltd.
Invoice Number : IN-1001
Invoice Date : 21.03.2025
No Description Unit Price Qty Net Amount Tax Rate Tax Type Tax Amount Total Amount
1 Example Oil | 100% Natural |
Travel size (10ml)
HSN:33012990
₹100.00 2 ₹200.00 {tax_rows}
TOTAL: ₹36.00 ₹236.00
Sold By :
The Example Co
* 1 Example Road
Billing Address :
Someone"""


def _decide(inv: ExtractedInvoice):
    vendor = match_vendor(inv.vendor_name)
    po = match_purchase_order(inv, vendor)
    rules = evaluate_all_rules(inv, vendor, po)
    return synthesize_decision(inv, vendor, po, rules), {r.rule_id: r for r in rules}


def _parse(text: str) -> ExtractedInvoice:
    return _extract_local(Path("test.pdf"), text, False, {})


def run_all_assertions() -> None:
    original_db = database.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        database.DB_PATH = Path(tmp) / "test.db"
        try:
            database.init_db(force_reset=True)

            sub = _parse(SUBSCRIPTION)
            assert sub.vendor_name == "Example Software, PBC", sub.vendor_name
            assert sub.invoice_number == "AB12CD3E-0004"
            assert (sub.invoice_date, sub.due_date) == ("2026-11-24", "2026-11-30")
            assert (sub.currency, sub.subtotal, sub.tax_amount, sub.total_amount) == ("INR", 1000.0, 180.0, 1180.0)
            assert len(sub.line_items) == 1 and sub.line_items[0].description.startswith("Example Pro")

            travel = _parse(TRAVEL)
            assert travel.vendor_name == "EXAMPLE AIRWAYS LIMITED", travel.vendor_name
            assert travel.invoice_date == "2026-12-13"
            assert (travel.currency, travel.total_amount) == ("INR", 11000.0)
            assert [li.amount for li in travel.line_items] == [9000.0, 500.0, 1500.0]

            market = _parse(MARKETPLACE.format(tax_rows="18% IGST ₹36.00 ₹236.00"))
            split_gst = _parse(MARKETPLACE.format(tax_rows="9% CGST ₹18.00 ₹236.00\n9% SGST ₹18.00"))
            for inv in (market, split_gst):
                assert (inv.vendor_name, inv.invoice_date) == ("The Example Co", "2025-03-21"), inv.vendor_name
                assert (inv.tax_amount, inv.tax_rate_pct, inv.total_amount) == (36.0, 18.0, 236.0)
                assert len(inv.line_items) == 1 and inv.line_items[0].amount == 200.0
                assert inv.line_items[0].description == "Example Oil | 100% Natural | Travel size (10ml)"

            # Math must not be reported as verified when there is nothing to add up.
            unreadable = market.model_copy(update={"line_items": [], "subtotal": None})
            assert _decide(unreadable)[1]["R5_ARITHMETIC"].status == "WARN"

            # Sound invoices from unknown vendors go to a person: never auto-approved, not auto-rejected.
            for inv in (sub, travel, market, split_gst):
                decision, rules = _decide(inv)
                assert decision.decision == "FLAGGED_FOR_REVIEW", decision.headline
                assert rules["R1_VENDOR"].status == "FAIL" and "$" not in decision.plain_english_reasoning

            # The blocking controls still block.
            bad_math = sub.model_copy(update={"total_amount": 1500.0})
            assert _decide(bad_math)[0].decision == "REJECTED"
            fake_po = sub.model_copy(update={"po_number": "PO-9999"})
            assert _decide(fake_po)[0].decision == "REJECTED"

            conn = database.get_connection()
            conn.execute("UPDATE vendors SET status = 'INACTIVE' WHERE vendor_id = 'V-1001'")
            conn.commit()
            conn.close()
            inactive = sub.model_copy(update={"vendor_name": "CloudScale Infrastructure Inc."})
            assert _decide(inactive)[0].decision == "REJECTED"

            # A rupee invoice must not be measured against a dollar PO.
            mixed = sub.model_copy(update={"vendor_name": "Apex Logistics Group LLC", "po_number": "PO-1042"})
            decision, rules = _decide(mixed)
            assert decision.decision == "FLAGGED_FOR_REVIEW" and rules["R6_TOLERANCE"].details["currency_mismatch"]
        finally:
            database.DB_PATH = original_db

    assert _parse_date("03/04/2026", "USD") == ("2026-03-04", True)
    assert _parse_date("03/04/2026", "INR") == ("2026-04-03", True)
    assert _parse_date("24 Nov 2026", "INR") == ("2026-11-24", False)

    print("ALL REAL-WORLD INVOICE ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
