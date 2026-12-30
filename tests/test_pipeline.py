"""Automated end-to-end verification tests for all 5 invoice scenarios (Happy Path + 4 Edge Cases)."""

import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database import init_db, get_purchase_order
from app.pipeline import run_invoice_pipeline_stream

SAMPLES = ROOT / "sample_invoices"


async def _run_pdf(filename: str) -> dict:
    final = None
    async for evt in run_invoice_pipeline_stream(SAMPLES / filename, filename, visual_pacing=False):
        if evt["event"] == "run_complete":
            final = evt["run"]
    assert final is not None, f"Pipeline produced no completion event for {filename}"
    return final


def run_all_assertions() -> None:
    init_db(force_reset=True)

    # 1. Happy Path
    r1 = asyncio.run(_run_pdf("01_happy_path_cloudscale.pdf"))
    assert r1["decision"] == "AUTO_APPROVED", r1["decision"]
    assert r1["po_number"] == "PO-1041"
    assert abs(r1["total_amount"] - 12420.00) < 0.01
    po1041 = get_purchase_order("PO-1041")
    assert po1041["status"] == "CLOSED" and abs(po1041["prior_invoiced"] - 12420.00) < 0.01

    # 2. Edge 1: Split-PO Overrun
    r2 = asyncio.run(_run_pdf("02_edge_split_po_overrun_apex.pdf"))
    assert r2["decision"] == "FLAGGED_FOR_REVIEW", r2["decision"]
    tol2 = next(r for r in r2["rules"] if r["rule_id"] == "R6_TOLERANCE")
    assert tol2["status"] == "WARN" and tol2["details"]["is_split_po"] is True
    assert abs(tol2["details"]["overage_usd"] - 700.00) < 0.01

    # 3. Edge 2: Scanned PDF + Missing PO + Price Creep
    r3 = asyncio.run(_run_pdf("03_edge_scanned_missing_po_price_creep_vanguard.pdf"))
    assert r3["decision"] == "FLAGGED_FOR_REVIEW", r3["decision"]
    assert r3["is_scanned"] is True
    assert r3["matching"]["po"]["match_method"] == "inferred"
    assert r3["po_number"] == "PO-1045"
    tol3 = next(r for r in r3["rules"] if r["rule_id"] == "R6_TOLERANCE")
    assert len(tol3["details"]["price_variances"]) == 1

    # 4. Edge 3: Near-Duplicate Double Billing
    r4 = asyncio.run(_run_pdf("04_edge_near_duplicate_meridian.pdf"))
    assert r4["decision"] == "REJECTED", r4["decision"]
    dup4 = next(r for r in r4["rules"] if r["rule_id"] == "R3_DUPLICATE")
    assert dup4["status"] == "FAIL" and dup4["details"]["duplicate_type"] == "near_duplicate"

    # 5. Edge 4: Unapproved Vendor + Missing Date + Math Error
    r5 = asyncio.run(_run_pdf("05_edge_missing_data_unapproved_novatech.pdf"))
    assert r5["decision"] == "REJECTED", r5["decision"]
    statuses = {r["rule_id"]: r["status"] for r in r5["rules"]}
    assert statuses["R1_VENDOR"] == "FAIL"
    assert statuses["R2_FIELDS"] == "FAIL"
    assert statuses["R5_ARITHMETIC"] == "FAIL"

    print("ALL 5 END-TO-END SCENARIO ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
