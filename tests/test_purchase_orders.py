"""Tests for creating, cancelling and matching purchase orders. All data is made up."""

import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import database
from app.compliance import gstin_is_valid, read_facts
from app.extractor import _extract_local
from app.main import app
from app.matching import match_purchase_order, match_vendor
from app.policy_engine import evaluate_all_rules
from app.reasoning import synthesize_decision


def _gstin(first14: str) -> str:
    return next(first14 + c for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" if gstin_is_valid(first14 + c))


def _decide(po_line: str, price: float = 500.0):
    net = price * 2
    text = f"""Tax Invoice
Example Traders Limited
1 Example Road, New Delhi 110001
GSTIN: {_gstin("07AAAAA0000A1Z")}
Invoice Number: EX/26/001
Invoice Date: {date.today().isoformat()}
{po_line}
Bill to
Sample Buyer Limited
GSTIN: {_gstin("08BBBBB1111B1Z")}
Place of supply: RAJASTHAN
HSN: 33012990
Description Qty Unit Price Amount
Example goods 2 ₹{price:,.2f} ₹{net:,.2f}
Subtotal ₹{net:,.2f}
IGST 18% ₹{net * 0.18:,.2f}
Grand Total ₹{net * 1.18:,.2f}
Tax payable under reverse charge: No
This is a computer generated invoice"""
    inv = _extract_local(Path("test.pdf"), text, False, {})
    inv.compliance = read_facts(text)
    vendor = match_vendor(inv.vendor_name)
    po = match_purchase_order(inv, vendor)
    return synthesize_decision(inv, vendor, po, evaluate_all_rules(inv, vendor, po)), po


def run_all_assertions() -> None:
    original_db = database.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        database.DB_PATH = Path(tmp) / "test.db"
        try:
            with TestClient(app) as client:
                vendor_id = client.post("/api/vendors", json={"name": "Example Traders Limited"}).json()["vendor_id"]
                body = {
                    "vendor_id": vendor_id, "currency": "INR", "po_total": 1180,
                    "line_items": [{"description": "Example goods", "quantity": 2, "unit_price": 500}],
                }
                create = lambda **kw: client.post("/api/purchase-orders", json={**body, **kw})

                po = create().json()
                assert (po["po_number"], po["status"], po["po_total"]) == ("PO-1051", "OPEN", 1180.0), po
                assert po["line_items"][0]["amount"] == 1000.0

                # Bad input is refused.
                assert create(po_number="PO-1051").status_code == 409
                assert create(po_number="ABC").status_code == 400
                assert create(po_total=900).status_code == 400
                assert create(vendor_id="V-9999").status_code == 400
                assert create(line_items=[]).status_code == 422
                assert create(po_total=0).status_code == 422

                # Vendor + PO + clean invoice is the full path to auto-approval.
                assert _decide("PO Reference: PO-1051")[0].decision == "AUTO_APPROVED"
                # Without the number printed, the PO is found but a person confirms it.
                decision, match = _decide("")
                assert (decision.decision, match.po_number, match.match_method) == ("FLAGGED_FOR_REVIEW", "PO-1051", "inferred")
                # Over the agreed price, another vendor's PO, and a cancelled PO are all stopped.
                assert _decide("PO Reference: PO-1051", price=600.0)[0].decision == "FLAGGED_FOR_REVIEW"
                decision, match = _decide("PO Reference: PO-1042")
                assert decision.decision == "REJECTED" and "different vendor" in match.notes

                database.update_po_invoiced_amount("PO-1051", 500)
                assert client.post("/api/purchase-orders/PO-1051/cancel").status_code == 409
                client.post("/api/reset-demo")
                po = database.get_purchase_order("PO-1051")
                assert (po["prior_invoiced"], po["status"]) == (0.0, "OPEN")

                assert client.post("/api/purchase-orders/PO-1051/cancel").json()["status"] == "CANCELLED"
                assert _decide("PO Reference: PO-1051")[0].decision == "REJECTED"
                assert client.post("/api/purchase-orders/PO-9999/cancel").status_code == 404
        finally:
            database.DB_PATH = original_db

    print("ALL PURCHASE ORDER ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
