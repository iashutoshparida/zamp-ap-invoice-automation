"""FastAPI application serving the live AP Invoice Automation Engine & Web UI."""

import io
import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Optional

import pypdfium2
from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import config
from app.database import (
    init_db,
    list_vendors,
    list_purchase_orders,
    list_runs,
    get_run,
    apply_human_override,
    get_dashboard_metrics,
    add_vendor,
    set_vendor_status,
    get_vendor,
    get_purchase_order,
    add_purchase_order,
    cancel_purchase_order,
)
from app.matching import normalize_company_name
from app.pipeline import run_invoice_pipeline_stream
from app.schemas import HumanOverrideRequest, POCreateRequest, SettingsUpdateRequest, VendorCreateRequest, VendorStatusRequest

app = FastAPI(
    title="VeriPay AP — AI Invoice Processing Engine",
    description="End-to-end automated Accounts Payable invoice processing from PDF to reasoned decision.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

RUNTIME_SETTINGS = {
    "gemini_api_key": config.GEMINI_API_KEY,
    "gemini_model": config.GEMINI_MODEL,
}

SAMPLE_SCENARIOS = [
    {
        "id": "01_happy_path",
        "filename": "01_happy_path_cloudscale.pdf",
        "label": "Happy Path — CloudScale",
        "tag": "Clean Digital PDF",
        "vendor": "CloudScale Infrastructure Inc.",
        "amount": 12420.00,
        "currency": "USD",
        "expected": "AUTO_APPROVED",
        "description": "Exact PO-1041 match ($12,420.00 incl. 8% tax), active vendor, zero variance.",
    },
    {
        "id": "02_split_po_overrun",
        "filename": "02_edge_split_po_overrun_apex.pdf",
        "label": "Edge 1 — Split-PO Overrun",
        "tag": "Cumulative Limit",
        "vendor": "Apex Logistics Group",
        "amount": 4200.00,
        "currency": "USD",
        "expected": "FLAGGED_FOR_REVIEW",
        "description": "Apex Logistics $4,200 + $6,500 prior = $10,700 vs $10,000 PO-1042 (+7.0% overrun).",
    },
    {
        "id": "03_scanned_price_creep",
        "filename": "03_edge_scanned_missing_po_price_creep_vanguard.pdf",
        "label": "Edge 2 — Scanned + Missing PO",
        "tag": "Image OCR + Price Creep",
        "vendor": "Vanguard Office Solutions",
        "amount": 7860.00,
        "currency": "USD",
        "expected": "FLAGGED_FOR_REVIEW",
        "description": "Skewed image-only scan, no PO printed, bundled tax, +5.8% unit-price hike on desks.",
    },
    {
        "id": "04_near_duplicate",
        "filename": "04_edge_near_duplicate_meridian.pdf",
        "label": "Edge 3 — Near-Duplicate Bill",
        "tag": "Fraud / Double-Pay",
        "vendor": "Meridian Data Systems Corp.",
        "amount": 4850.00,
        "currency": "USD",
        "expected": "REJECTED",
        "description": "Meridian Data re-sent INV-882 as INV-882-R ($4,850) 4 days after approval.",
    },
    {
        "id": "05_unapproved_missing",
        "filename": "05_edge_missing_data_unapproved_novatech.pdf",
        "label": "Edge 4 — Unapproved + Math Error",
        "tag": "Missing Fields + Math",
        "vendor": "NovaTech Consulting LLC",
        "amount": 5250.00,
        "currency": "USD",
        "expected": "REJECTED",
        "description": "Unapproved vendor NovaTech, missing invoice date & PO, +$228 arithmetic error.",
    },
]


@app.on_event("startup")
def startup_event():
    init_db(force_reset=False)


app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
def serve_index():
    index_path = config.STATIC_DIR / "index.html"
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "gemini_configured": bool(RUNTIME_SETTINGS["gemini_api_key"]),
        "gemini_model": RUNTIME_SETTINGS["gemini_model"],
    }


@app.get("/api/samples")
def get_samples():
    available = []
    for s in SAMPLE_SCENARIOS:
        p = config.SAMPLE_DIR / s["filename"]
        available.append({**s, "exists": p.exists(), "preview_url": f"/api/samples/{s['filename']}/pdf"})
    return {"samples": available}


def _page_image(pdf_path: Path, page: int) -> Response:
    """Draw one page as a PNG, so the preview looks the same in every browser, phones included."""
    try:
        doc = pypdfium2.PdfDocument(str(pdf_path))
    except (pypdfium2.PdfiumError, FileNotFoundError):
        raise HTTPException(status_code=404, detail="No preview is available for this PDF.")
    try:
        if not 1 <= page <= len(doc):
            raise HTTPException(status_code=404, detail="That page does not exist.")
        pdf_page = doc[page - 1]
        width, height = pdf_page.get_size()
        image = pdf_page.render(scale=min(2.5, 1200 / width, 4000 / height)).to_pil()
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        return Response(buffer.getvalue(), media_type="image/png", headers={"X-Page-Count": str(len(doc))})
    finally:
        doc.close()


# These two are async on purpose: PDFium is not thread-safe, and the pipeline also uses it on the event loop.
@app.get("/api/samples/{filename}/pages/{page}")
async def sample_page(filename: str, page: int):
    return _page_image(config.SAMPLE_DIR / Path(filename).name, page)


@app.get("/api/uploads/{token}/pages/{page}")
async def uploaded_page(token: str, page: int):
    return _page_image(config.UPLOAD_DIR / Path(token).name, page)


@app.get("/api/samples/{filename}/pdf")
def preview_sample_pdf(filename: str):
    safe_name = Path(filename).name
    p = config.SAMPLE_DIR / safe_name
    if not p.exists():
        raise HTTPException(status_code=404, detail="Sample PDF not found")
    return FileResponse(str(p), media_type="application/pdf")


@app.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")
    token = f"{uuid.uuid4().hex[:10]}_{Path(file.filename).name}"
    dest = config.UPLOAD_DIR / token
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    return {
        "file_token": token,
        "filename": file.filename,
        "preview_url": f"/api/uploads/{token}/pdf",
    }


@app.get("/api/uploads/{token}/pdf")
def preview_uploaded_pdf(token: str):
    safe_token = Path(token).name
    p = config.UPLOAD_DIR / safe_token
    if not p.exists():
        raise HTTPException(status_code=404, detail="Uploaded PDF not found")
    return FileResponse(str(p), media_type="application/pdf")


@app.get("/api/runs/{run_id}/pdf")
def preview_run_pdf(run_id: str):
    run = get_run(run_id)
    if not run or not run.get("file_path"):
        raise HTTPException(status_code=404, detail="No PDF archived for this run")
    p = Path(run["file_path"])
    if not p.exists():
        raise HTTPException(status_code=404, detail="PDF file not found on disk")
    return FileResponse(str(p), media_type="application/pdf")


@app.get("/api/process/stream")
async def stream_process_invoice(
    sample_filename: Optional[str] = Query(default=None),
    upload_token: Optional[str] = Query(default=None),
):
    if sample_filename:
        safe = Path(sample_filename).name
        pdf_path = config.SAMPLE_DIR / safe
        original_name = safe
    elif upload_token:
        safe = Path(upload_token).name
        pdf_path = config.UPLOAD_DIR / safe
        original_name = safe.split("_", 1)[1] if "_" in safe else safe
    else:
        raise HTTPException(status_code=400, detail="Provide either sample_filename or upload_token.")

    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail=f"Invoice PDF not found: {original_name}")

    async def event_generator():
        async for evt in run_invoice_pipeline_stream(
            pdf_path=pdf_path,
            original_filename=original_name,
            api_key_override=RUNTIME_SETTINGS["gemini_api_key"],
            model_override=RUNTIME_SETTINGS["gemini_model"],
            visual_pacing=True,
        ):
            yield f"data: {json.dumps(evt)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/dashboard")
def get_dashboard(
    status: Optional[str] = Query(default="ALL"),
    search: Optional[str] = Query(default=None),
):
    return {
        "metrics": get_dashboard_metrics(),
        "runs": list_runs(status_filter=status, search=search),
    }


@app.get("/api/runs/{run_id}")
def get_run_detail(run_id: str):
    run = get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@app.post("/api/runs/{run_id}/override")
def override_run(run_id: str, req: HumanOverrideRequest):
    if req.action not in ("APPROVED_BY_HUMAN", "REJECTED_BY_HUMAN"):
        raise HTTPException(status_code=400, detail="Invalid action")
    updated = apply_human_override(run_id, req.action, req.reviewer_name, req.note)
    if not updated:
        raise HTTPException(status_code=404, detail="Run not found")
    return updated


@app.get("/api/master-data")
def get_master_data():
    return {
        "vendors": list_vendors(),
        "purchase_orders": list_purchase_orders(),
        "policy_config": config.POLICY_CONFIG,
        "assumptions": config.POLICY_ASSUMPTIONS,
    }


@app.post("/api/vendors", status_code=201)
def create_vendor(req: VendorCreateRequest):
    name = " ".join(req.name.split())
    normalized = normalize_company_name(name)
    if not normalized:
        raise HTTPException(status_code=400, detail="Enter the vendor's name as it appears on their invoices.")
    for v in list_vendors():
        if normalize_company_name(v["name"]) == normalized:
            raise HTTPException(status_code=409, detail=f"{v['name']} is already listed as {v['vendor_id']} ({v['status']}).")
    return add_vendor(name, req.tax_id.strip(), req.payment_terms.strip() or "Net 30", req.email.strip())


@app.post("/api/vendors/{vendor_id}/status")
def update_vendor_status(vendor_id: str, req: VendorStatusRequest):
    if req.status not in ("ACTIVE", "INACTIVE"):
        raise HTTPException(status_code=400, detail="Status must be ACTIVE or INACTIVE.")
    updated = set_vendor_status(vendor_id, req.status)
    if not updated:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return updated


@app.post("/api/purchase-orders", status_code=201)
def create_purchase_order(req: POCreateRequest):
    vendor = get_vendor(req.vendor_id)
    if not vendor or vendor["status"] != "ACTIVE":
        raise HTTPException(status_code=400, detail="Choose an active approved vendor.")
    number = req.po_number.strip().upper()
    if number and not re.fullmatch(r"PO-\d{3,6}", number):
        raise HTTPException(status_code=400, detail="PO number must look like PO-1051 (PO- followed by 3 to 6 digits).")
    if number and get_purchase_order(number):
        raise HTTPException(status_code=409, detail=f"{number} already exists.")
    items = [
        {
            "description": li.description.strip(),
            "quantity": li.quantity,
            "unit_price": li.unit_price,
            "amount": round(li.quantity * li.unit_price, 2),
        }
        for li in req.line_items
    ]
    if not all(li["description"] for li in items):
        raise HTTPException(status_code=400, detail="Every line needs a description.")
    subtotal = round(sum(li["amount"] for li in items), 2)
    if req.po_total < subtotal - 0.01:
        raise HTTPException(status_code=400, detail=f"PO total cannot be less than the line items ({subtotal:,.2f}).")
    return add_purchase_order(number or None, vendor, req.currency, round(req.po_total, 2), items)


@app.post("/api/purchase-orders/{po_number}/cancel")
def cancel_po(po_number: str):
    po = get_purchase_order(po_number)
    if not po:
        raise HTTPException(status_code=404, detail="PO not found")
    if po["prior_invoiced"] > 0:
        raise HTTPException(status_code=409, detail=f"{po['po_number']} has already been invoiced, so it cannot be cancelled.")
    return cancel_purchase_order(po["po_number"])


@app.get("/api/settings")
def get_settings():
    key = RUNTIME_SETTINGS["gemini_api_key"]
    masked = f"{key[:6]}...{key[-4:]}" if len(key) > 12 else ("SET" if key else "")
    return {
        "gemini_configured": bool(key),
        "gemini_key_masked": masked,
        "gemini_model": RUNTIME_SETTINGS["gemini_model"],
    }


@app.post("/api/settings")
def update_settings(req: SettingsUpdateRequest):
    if req.gemini_api_key is not None:
        RUNTIME_SETTINGS["gemini_api_key"] = req.gemini_api_key.strip()
    if req.gemini_model:
        RUNTIME_SETTINGS["gemini_model"] = req.gemini_model.strip()
    return get_settings()


@app.post("/api/reset-demo")
def reset_demo_state():
    init_db(force_reset=True)
    return {"status": "reset", "message": "Demo ledger, PO balances, and run history reset to clean state."}
