"""End-to-End 5-Stage Async Pipeline with Real-Time SSE Progress Events."""

import asyncio
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import AsyncGenerator, Dict, Any, Optional

from app.extractor import extract_invoice
from app.matching import match_vendor, match_purchase_order
from app.policy_engine import evaluate_all_rules
from app.reasoning import synthesize_decision
from app.money import format_money
from app.database import save_run, update_po_invoiced_amount


async def run_invoice_pipeline_stream(
    pdf_path: Path,
    original_filename: str,
    api_key_override: Optional[str] = None,
    model_override: Optional[str] = None,
    visual_pacing: bool = True,
) -> AsyncGenerator[Dict[str, Any], None]:
    run_id = f"RUN-{datetime.utcnow().strftime('%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
    total_start = time.perf_counter()
    stage_timings: Dict[str, int] = {}

    yield {
        "event": "run_started",
        "run_id": run_id,
        "filename": original_filename,
        "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }

    # STAGE 1
    yield {
        "event": "stage_start",
        "stage": 1,
        "title": "Document Ingestion & Extraction",
        "subtitle": "Inspecting PDF layer & extracting structured fields (AI / OCR)",
    }
    t0 = time.perf_counter()
    extracted = await extract_invoice(
        pdf_path,
        api_key_override=api_key_override,
        model_override=model_override,
    )
    if visual_pacing:
        await asyncio.sleep(0.35)
    stage_timings["stage_1_ms"] = int((time.perf_counter() - t0) * 1000)
    yield {
        "event": "stage_complete",
        "stage": 1,
        "duration_ms": stage_timings["stage_1_ms"],
        "summary": (
            f"{'Scanned image' if extracted.is_scanned_image else 'Digital PDF'} • "
            f"{extracted.vendor_name or 'Unknown Vendor'} • "
            f"{extracted.invoice_number or 'No Inv #'} • "
            f"{format_money(extracted.total_amount, extracted.currency) if extracted.total_amount is not None else 'No Total'} "
            f"({int(extracted.overall_confidence * 100)}% conf)"
        ),
        "data": extracted.model_dump(),
    }

    # STAGE 2
    yield {
        "event": "stage_start",
        "stage": 2,
        "title": "Vendor Normalization & PO Lookup",
        "subtitle": "Matching vendor master & locating explicit or inferred Purchase Order",
    }
    t0 = time.perf_counter()
    vendor_match = match_vendor(extracted.vendor_name)
    po_match = match_purchase_order(extracted, vendor_match)
    if visual_pacing:
        await asyncio.sleep(0.30)
    stage_timings["stage_2_ms"] = int((time.perf_counter() - t0) * 1000)
    yield {
        "event": "stage_complete",
        "stage": 2,
        "duration_ms": stage_timings["stage_2_ms"],
        "summary": (
            f"Vendor: {vendor_match.canonical_name if vendor_match.matched else 'NOT IN VENDOR MASTER'} "
            f"• PO: {po_match.po_number + ' (' + po_match.match_method + ')' if po_match.matched else 'NOT FOUND'}"
        ),
        "data": {"vendor": vendor_match.model_dump(), "po": po_match.model_dump()},
    }

    # STAGE 3
    yield {
        "event": "stage_start",
        "stage": 3,
        "title": "Deterministic Policy & Compliance Engine",
        "subtitle": "Running 9 pure-Python controls (duplicates, math, PO, signature & tax rules)",
    }
    t0 = time.perf_counter()
    rules = evaluate_all_rules(extracted, vendor_match, po_match)
    if visual_pacing:
        await asyncio.sleep(0.30)
    stage_timings["stage_3_ms"] = int((time.perf_counter() - t0) * 1000)
    pass_cnt = sum(1 for r in rules if r.status == "PASS")
    skip_cnt = sum(1 for r in rules if r.details.get("skipped"))
    warn_cnt = sum(1 for r in rules if r.status == "WARN") - skip_cnt
    fail_cnt = sum(1 for r in rules if r.status == "FAIL")
    yield {
        "event": "stage_complete",
        "stage": 3,
        "duration_ms": stage_timings["stage_3_ms"],
        "summary": f"{pass_cnt} Passed • {warn_cnt} Flagged • {fail_cnt} Failed" + (f" • {skip_cnt} Skipped" if skip_cnt else ""),
        "data": [r.model_dump() for r in rules],
    }

    # STAGE 4
    yield {
        "event": "stage_start",
        "stage": 4,
        "title": "Decision & Plain-English Reasoning",
        "subtitle": "Synthesizing executive verdict, risk score & vendor communication draft",
    }
    t0 = time.perf_counter()
    decision = synthesize_decision(extracted, vendor_match, po_match, rules)
    if visual_pacing:
        await asyncio.sleep(0.25)
    stage_timings["stage_4_ms"] = int((time.perf_counter() - t0) * 1000)
    yield {
        "event": "stage_complete",
        "stage": 4,
        "duration_ms": stage_timings["stage_4_ms"],
        "summary": f"{decision.decision.replace('_', ' ')} (Risk Score: {decision.risk_score}/100)",
        "data": decision.model_dump(),
    }

    # STAGE 5
    yield {
        "event": "stage_start",
        "stage": 5,
        "title": "Audit Trail & Ledger Persistence",
        "subtitle": "Committing immutable run record & updating PO balance if auto-approved",
    }
    t0 = time.perf_counter()
    total_ms = int((time.perf_counter() - total_start) * 1000)

    record = {
        "run_id": run_id,
        "created_at": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "filename": original_filename,
        "file_path": str(pdf_path),
        "vendor_name": vendor_match.canonical_name or extracted.vendor_name or "Unknown Vendor",
        "vendor_id": vendor_match.vendor_id,
        "invoice_number": extracted.invoice_number or "MISSING",
        "invoice_date": extracted.invoice_date or "MISSING",
        "po_number": po_match.po_number or extracted.po_number or "NONE",
        "total_amount": extracted.total_amount,
        "currency": extracted.currency,
        "decision": decision.decision,
        "final_status": decision.decision,
        "risk_score": decision.risk_score,
        "extraction_engine": extracted.extraction_engine,
        "overall_confidence": extracted.overall_confidence,
        "processing_time_ms": total_ms,
        "is_scanned": extracted.is_scanned_image,
        "extracted": extracted.model_dump(),
        "matching": {"vendor": vendor_match.model_dump(), "po": po_match.model_dump()},
        "rules": [r.model_dump() for r in rules],
        "decision_detail": decision.model_dump(),
        "stage_timings": stage_timings,
        "human_override": None,
    }
    save_run(record)

    po_updated_note = "PO balance unchanged (awaiting review/rejection)."
    if decision.decision == "AUTO_APPROVED" and po_match.matched and po_match.po_number and extracted.total_amount:
        update_po_invoiced_amount(po_match.po_number, extracted.total_amount)
        po_updated_note = f"Updated {po_match.po_number} invoiced balance (+{format_money(extracted.total_amount, extracted.currency)})."

    if visual_pacing:
        await asyncio.sleep(0.20)
    stage_timings["stage_5_ms"] = int((time.perf_counter() - t0) * 1000)
    record["stage_timings"] = stage_timings

    yield {
        "event": "stage_complete",
        "stage": 5,
        "duration_ms": stage_timings["stage_5_ms"],
        "summary": f"Logged {run_id} • {po_updated_note}",
        "data": {"run_id": run_id, "po_updated_note": po_updated_note},
    }

    yield {"event": "run_complete", "run": record}
