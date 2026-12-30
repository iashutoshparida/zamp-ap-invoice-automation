"""Generates 5 realistic vendor invoice PDFs (including a genuine rotated scanned-image PDF)."""

from pathlib import Path
import numpy as np
from PIL import Image, ImageFilter, ImageEnhance
import pypdfium2 as pdfium
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

OUT_DIR = Path(__file__).resolve().parent.parent / "sample_invoices"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def draw_invoice_pdf(
    output_path: Path,
    *,
    accent_hex: str,
    vendor_name: str,
    vendor_address_lines: list[str],
    vendor_email: str,
    invoice_number: str,
    invoice_date: str | None,
    due_date: str | None,
    po_number: str | None,
    bill_to_lines: list[str],
    line_items: list[tuple[str, float, float, float]],
    subtotal: float,
    tax_label: str,
    tax_amount: float | None,
    total_amount: float,
    notes: list[str],
    show_tax_row: bool = True,
) -> None:
    c = canvas.Canvas(str(output_path), pagesize=letter)
    width, height = letter
    accent = colors.HexColor(accent_hex)
    dark = colors.HexColor("#111827")
    muted = colors.HexColor("#6B7280")
    border = colors.HexColor("#E5E7EB")

    c.setFillColor(accent)
    c.rect(0, height - 12, width, 12, stroke=0, fill=1)

    y = height - 56
    c.setFillColor(dark)
    c.setFont("Helvetica-Bold", 17)
    c.drawString(52, y, vendor_name)

    c.setFont("Helvetica", 9.5)
    c.setFillColor(muted)
    y -= 16
    for addr in vendor_address_lines:
        c.drawString(52, y, addr)
        y -= 13
    c.drawString(52, y, f"Billing Contact: {vendor_email}")

    c.setFillColor(accent)
    c.setFont("Helvetica-Bold", 24)
    c.drawRightString(width - 52, height - 56, "INVOICE")

    meta_y = height - 80
    meta_rows = [
        ("Invoice Number:", invoice_number),
        ("Invoice Date:", invoice_date if invoice_date else "[NOT SPECIFIED]"),
        ("Due Date:", due_date if due_date else "Upon Receipt"),
    ]
    if po_number is not None:
        meta_rows.append(("PO Reference:", po_number))
    for k, v in meta_rows:
        c.setFont("Helvetica-Bold", 9.5)
        c.setFillColor(muted)
        c.drawRightString(width - 175, meta_y, k)
        c.setFont("Helvetica", 9.5)
        c.setFillColor(dark if not v.startswith("[") else colors.HexColor("#DC2626"))
        c.drawRightString(width - 52, meta_y, v)
        meta_y -= 15

    div_y = height - 155
    c.setStrokeColor(border)
    c.setLineWidth(1)
    c.line(52, div_y, width - 52, div_y)

    bt_y = div_y - 22
    c.setFont("Helvetica-Bold", 9)
    c.setFillColor(accent)
    c.drawString(52, bt_y, "BILL TO")
    c.setFont("Helvetica", 10)
    c.setFillColor(dark)
    bt_y -= 15
    for line in bill_to_lines:
        c.drawString(52, bt_y, line)
        bt_y -= 14

    table_y = bt_y - 24
    c.setFillColor(colors.HexColor("#F3F4F6"))
    c.rect(52, table_y - 6, width - 104, 24, stroke=0, fill=1)
    c.setFont("Helvetica-Bold", 9.5)
    c.setFillColor(dark)
    c.drawString(62, table_y + 2, "Description")
    c.drawRightString(385, table_y + 2, "Qty")
    c.drawRightString(470, table_y + 2, "Unit Price")
    c.drawRightString(width - 62, table_y + 2, "Amount")

    row_y = table_y - 26
    c.setFont("Helvetica", 9.5)
    for desc, qty, unit_price, amount in line_items:
        c.setFillColor(dark)
        qty_str = str(int(qty)) if float(qty).is_integer() else f"{qty:.2f}"
        c.drawString(62, row_y, desc)
        c.drawRightString(385, row_y, qty_str)
        c.drawRightString(470, row_y, f"${unit_price:,.2f}")
        c.drawRightString(width - 62, row_y, f"${amount:,.2f}")
        c.setStrokeColor(border)
        c.setLineWidth(0.5)
        c.line(52, row_y - 8, width - 52, row_y - 8)
        row_y -= 26

    tot_y = row_y - 16
    c.setFont("Helvetica", 10)
    c.setFillColor(muted)
    c.drawRightString(465, tot_y, "Subtotal:")
    c.setFillColor(dark)
    c.drawRightString(width - 62, tot_y, f"${subtotal:,.2f}")
    tot_y -= 18

    if show_tax_row:
        c.setFillColor(muted)
        c.drawRightString(465, tot_y, f"{tax_label}:")
        c.setFillColor(dark)
        c.drawRightString(width - 62, tot_y, f"${(tax_amount or 0.0):,.2f}")
        tot_y -= 20

    c.setFillColor(accent)
    c.rect(355, tot_y - 8, width - 52 - 355, 26, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(365, tot_y + 1, "Grand Total:")
    c.drawRightString(width - 62, tot_y + 1, f"${total_amount:,.2f}")

    note_y = min(tot_y - 44, 210)
    c.setFillColor(accent)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(52, note_y, "PAYMENT NOTES & TERMS")
    note_y -= 15
    c.setFont("Helvetica", 9)
    c.setFillColor(muted)
    for n in notes:
        c.drawString(52, note_y, n)
        note_y -= 13

    c.setStrokeColor(border)
    c.line(52, 62, width - 52, 62)
    c.setFont("Helvetica", 8.5)
    c.drawString(52, 46, f"{vendor_name} - Thank you for your business.")
    c.drawRightString(width - 52, 46, "Page 1 of 1")

    c.showPage()
    c.save()


def convert_pdf_to_realistic_scan(clean_pdf_path: Path, scanned_pdf_path: Path) -> None:
    doc = pdfium.PdfDocument(str(clean_pdf_path))
    page = doc[0]
    bitmap = page.render(scale=2.2)
    pil_img = bitmap.to_pil().convert("RGB")
    doc.close()

    rotated = pil_img.rotate(-1.6, resample=Image.BICUBIC, expand=False, fillcolor=(244, 242, 236))
    arr = np.array(rotated, dtype=np.float32)
    rng = np.random.default_rng(42)
    noise = rng.normal(0, 4.2, arr.shape)
    arr[:, :, 0] = np.clip(arr[:, :, 0] * 0.99 + noise[:, :, 0], 0, 255)
    arr[:, :, 1] = np.clip(arr[:, :, 1] * 0.985 + noise[:, :, 1], 0, 255)
    arr[:, :, 2] = np.clip(arr[:, :, 2] * 0.965 + noise[:, :, 2], 0, 255)

    scan_img = Image.fromarray(arr.astype(np.uint8))
    scan_img = scan_img.filter(ImageFilter.GaussianBlur(radius=0.35))
    scan_img = ImageEnhance.Contrast(scan_img).enhance(1.06)
    scan_img.save(str(scanned_pdf_path), "PDF", resolution=150.0)


def main() -> None:
    bill_to = [
        "Acme Enterprise Operations Inc.",
        "Attn: Accounts Payable Department",
        "550 Market Street, Floor 12",
        "San Francisco, CA 94105",
    ]

    draw_invoice_pdf(
        OUT_DIR / "01_happy_path_cloudscale.pdf",
        accent_hex="#0F766E",
        vendor_name="CloudScale Infrastructure Inc.",
        vendor_address_lines=["1200 Cloud Way, Suite 800", "Seattle, WA 98101"],
        vendor_email="billing@cloudscale.io",
        invoice_number="INV-CS-2026-0891",
        invoice_date="2026-12-22",
        due_date="2027-01-21",
        po_number="PO-1041",
        bill_to_lines=bill_to,
        line_items=[
            ("Dedicated GPU Compute Cluster (A100 Node - Monthly)", 4, 2250.00, 9000.00),
            ("Managed Object Storage (50 TB Tier)", 1, 1500.00, 1500.00),
            ("Enterprise Support & 99.99% SLA", 1, 1000.00, 1000.00),
        ],
        subtotal=11500.00,
        tax_label="Sales Tax (8%)",
        tax_amount=920.00,
        total_amount=12420.00,
        notes=[
            "Payment Terms: Net 30 via ACH Transfer (Routing ending 4819).",
            "All services delivered per Master Services Agreement & PO-1041.",
        ],
    )

    draw_invoice_pdf(
        OUT_DIR / "02_edge_split_po_overrun_apex.pdf",
        accent_hex="#1D4ED8",
        vendor_name="Apex Logistics Group",
        vendor_address_lines=["890 Freight Terminal Rd", "Chicago, IL 60607"],
        vendor_email="ar@apexlogistics.com",
        invoice_number="INV-APX-4459",
        invoice_date="2026-12-28",
        due_date="2027-01-27",
        po_number="PO-1042",
        bill_to_lines=bill_to,
        line_items=[
            ("Regional Cold-Chain Freight Delivery (Phase 2 Final Batch)", 4, 1050.00, 4200.00),
        ],
        subtotal=4200.00,
        tax_label="Tax (Exempt Freight)",
        tax_amount=0.00,
        total_amount=4200.00,
        notes=[
            "Second milestone billing against PO-1042 (follows Phase 1 invoice INV-APX-4401).",
            "Includes seasonal fuel surcharge adjustment on final 4 freight dispatches.",
        ],
    )

    tmp_vanguard = OUT_DIR / "_tmp_vanguard_clean.pdf"
    draw_invoice_pdf(
        tmp_vanguard,
        accent_hex="#374151",
        vendor_name="Vanguard Office Solutions",
        vendor_address_lines=["420 Commerce Parkway, Suite 300", "Austin, TX 78701"],
        vendor_email="invoices@vanguardoffice.com",
        invoice_number="VOS-77412",
        invoice_date="2026-12-26",
        due_date="2027-02-09",
        po_number=None,
        bill_to_lines=bill_to,
        line_items=[
            ("ErgoPro Standing Desk Workstation", 10, 656.00, 6560.00),
            ("Dual-Monitor Articulating Arm Kit", 10, 130.00, 1300.00),
        ],
        subtotal=7860.00,
        tax_label="Tax",
        tax_amount=0.00,
        total_amount=7860.00,
        show_tax_row=False,
        notes=[
            "All prices are tax inclusive (bundled municipal & state tax included).",
            "Payment Terms: Net 45. Remit via ACH or check payable to Vanguard Office Solutions.",
        ],
    )
    convert_pdf_to_realistic_scan(
        tmp_vanguard, OUT_DIR / "03_edge_scanned_missing_po_price_creep_vanguard.pdf"
    )
    tmp_vanguard.unlink(missing_ok=True)

    draw_invoice_pdf(
        OUT_DIR / "04_edge_near_duplicate_meridian.pdf",
        accent_hex="#4F46E5",
        vendor_name="Meridian Data Systems Corp.",
        vendor_address_lines=["200 Tech Center Blvd", "Boston, MA 02110"],
        vendor_email="finance@meridiandata.io",
        invoice_number="INV-882-R",
        invoice_date="2026-12-29",
        due_date="2027-01-28",
        po_number="PO-1048",
        bill_to_lines=bill_to,
        line_items=[
            ("Annual Data Warehouse Connector License (Q4 Batch)", 1, 4850.00, 4850.00),
        ],
        subtotal=4850.00,
        tax_label="Tax (Included)",
        tax_amount=0.00,
        total_amount=4850.00,
        notes=[
            "Re-issued billing statement for Q4 Data Warehouse Connector seat.",
            "Payment Terms: Net 30.",
        ],
    )

    draw_invoice_pdf(
        OUT_DIR / "05_edge_missing_data_unapproved_novatech.pdf",
        accent_hex="#B45309",
        vendor_name="NovaTech Consulting LLC",
        vendor_address_lines=["77 Innovation Way", "Miami, FL 33131"],
        vendor_email="accounts@novatech-advisory.co",
        invoice_number="NT-2026-99",
        invoice_date=None,
        due_date=None,
        po_number=None,
        bill_to_lines=bill_to,
        line_items=[
            ("AI Advisory Retainer (December)", 1, 3200.00, 3200.00),
            ("Cloud Migration Audit Workshop", 1, 1450.00, 1450.00),
        ],
        subtotal=4650.00,
        tax_label="Sales Tax (8%)",
        tax_amount=372.00,
        total_amount=5250.00,
        notes=[
            "Wire immediately upon receipt to NovaTech Consulting LLC.",
            "Note: Advisory engagement initiated verbally; no PO issued.",
        ],
    )
    print("Generated 5 realistic invoice PDFs.")


if __name__ == "__main__":
    main()
