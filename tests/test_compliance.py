"""Tests for signature, statutory-content and red-flag checks. All invoices and tax numbers here are made up."""

import io
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app import config, database
from app.compliance import gstin_is_valid, itc_deadline, merge_ai_facts, read_facts, words_to_number
from app.extractor import _extract_local
from app.matching import match_purchase_order, match_vendor
from app.policy_engine import evaluate_all_rules
from app.reasoning import synthesize_decision


def _gstin(first14: str) -> str:
    return next(first14 + c for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" if gstin_is_valid(first14 + c))


SELLER = _gstin("07AAAAA0000A1Z")
BUYER = _gstin("08BBBBB1111B1Z")


def _india(**kw) -> str:
    v = dict(title="Tax Invoice", number="EX/26/001", day=date.today().isoformat(), seller=SELLER, buyer=f"GSTIN: {BUYER}",
             tax="IGST 18% ₹180.00", place="RAJASTHAN", words="One Thousand One Hundred Eighty only",
             footer="This is a computer generated invoice and does not require a signature", total="₹1,180.00")
    v.update(kw)
    return f"""{v['title']}
Example Traders Limited
1 Example Road, New Delhi 110001
GSTIN: {v['seller']}
Invoice Number: {v['number']}
Invoice Date: {v['day']}
Bill to
Sample Buyer Limited
{v['buyer']}
Place of supply: {v['place']}
HSN: 33012990
Description Qty Unit Price Amount
Example goods 2 ₹500.00 ₹1,000.00
Subtotal ₹1,000.00
{v['tax']}
Grand Total {v['total']}
Amount in Words: {v['words']}
Tax payable under reverse charge: No
{v['footer']}"""


def _review(text: str):
    inv = _extract_local(Path("test.pdf"), text, False, {})
    inv.compliance = read_facts(text)
    vendor = match_vendor(inv.vendor_name)
    po = match_purchase_order(inv, vendor)
    rules = evaluate_all_rules(inv, vendor, po)
    return {r.rule_id: r for r in rules}, synthesize_decision(inv, vendor, po, rules)


def _gaps(rules) -> str:
    return " ".join(c["note"] for c in rules["R8_STATUTORY"].details["checks"] if not c["ok"])


def _signed_pdf(path: Path, with_image: bool) -> None:
    c = canvas.Canvas(str(path))
    c.drawString(50, 800, "Tax Invoice")
    c.drawString(400, 200, "Authorised Signatory")
    if with_image:
        img = Image.new("RGB", (200, 80), "white")
        ImageDraw.Draw(img).line([(10, 60), (60, 10), (110, 60), (190, 20)], fill="black", width=4)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        buf.seek(0)
        c.drawImage(ImageReader(buf), 400, 215, 100, 40)
    c.save()


def _digitally_signed_pdf(source: Path, target: Path) -> None:
    writer = PdfWriter(clone_from=PdfReader(str(source)))
    value = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Sig"), NameObject("/Name"): TextStringObject("Example")}))
    field = writer._add_object(DictionaryObject({
        NameObject("/FT"): NameObject("/Sig"), NameObject("/T"): TextStringObject("Signature1"), NameObject("/V"): value,
    }))
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject([field])})
    writer.write(str(target))


def run_all_assertions() -> None:
    original_db, original_company = database.DB_PATH, config.COMPANY_NAME
    with tempfile.TemporaryDirectory() as tmp:
        database.DB_PATH = Path(tmp) / "test.db"
        try:
            database.init_db(force_reset=True)

            # A complete Indian invoice passes all three checks.
            rules, _ = _review(_india())
            for rule_id in ("R7_AUTHENTICATION", "R8_STATUTORY", "R9_RED_FLAGS"):
                assert rules[rule_id].status == "PASS", rules[rule_id].summary

            # Signature wording variants, and none at all.
            for footer in ("System generated invoice", "No signature required", "Signature not required", "Digitally signed by A Person"):
                assert _review(_india(footer=footer))[0]["R7_AUTHENTICATION"].status == "PASS", footer
            rules, decision = _review(_india(footer="Thank you"))
            assert rules["R7_AUTHENTICATION"].status == "WARN" and decision.decision == "FLAGGED_FOR_REVIEW"
            assert _review(_india(footer="Authorised Signatory"))[0]["R7_AUTHENTICATION"].details["method"] == "label_only"

            # Statutory gaps.
            wrong_digit = SELLER[:-1] + ("A" if SELLER[-1] != "A" else "B")
            assert "check digit" in _gaps(_review(_india(seller=wrong_digit))[0])
            assert "call for CGST + SGST" in _gaps(_review(_india(place="DELHI"))[0])
            local_tax = "CGST 9% ₹90.00\nSGST 9% ₹90.00"
            assert not _gaps(_review(_india(place="DELHI", tax=local_tax))[0])
            assert "call for IGST" in _gaps(_review(_india(tax=local_tax))[0])
            assert "16 characters" in _gaps(_review(_india(number="EXAMPLE/2026/0000001"))[0])
            assert "No recipient GSTIN" in _gaps(_review(_india(buyer="Jaipur"))[0])
            assert "deadline to claim" in _gaps(_review(_india(day="2020-05-01"))[0])
            assert "was charged" in _gaps(_review(_india(tax="IGST 18% ₹280.00", total="₹1,280.00", words=""))[0])

            # Red flags.
            red = lambda **kw: _review(_india(**kw))[0]["R9_RED_FLAGS"].summary
            assert "amount in words" in red(words="Two Thousand only")
            assert "future" in red(day=(date.today() + timedelta(days=30)).isoformat())
            assert "already paid" in red(footer="Computer generated\nPayment Transaction ID: X1")
            config.COMPANY_NAME = "Some Other Company"
            assert "Billed to" in red()
            config.COMPANY_NAME = "Sample Buyer Ltd"
            assert "Billed to" not in red()
            config.COMPANY_NAME = original_company

            # US: unsigned is fine, a missing taxpayer ID is not.
            us = """Example Services LLC
1 Main Street
Austin, TX 78701
INVOICE
Invoice Number: US-1
Invoice Date: %s
%s
BILL TO
Sample Buyer Inc.
Description Qty Unit Price Amount
Consulting 1 $100.00 $100.00
Subtotal: $100.00
Grand Total: $100.00"""
            rules, _ = _review(us % (date.today().isoformat(), "EIN: 12-3456789"))
            assert rules["R7_AUTHENTICATION"].status == rules["R8_STATUTORY"].status == "PASS", rules["R8_STATUTORY"].summary
            assert "W-9" in _gaps(_review(us % (date.today().isoformat(), ""))[0])

            # PDF structure: blank signatory line, signature image, digital signature field.
            blank, signed, digital = (Path(tmp) / n for n in ("blank.pdf", "signed.pdf", "digital.pdf"))
            _signed_pdf(blank, False)
            _signed_pdf(signed, True)
            _digitally_signed_pdf(blank, digital)
            text = "Tax Invoice Authorised Signatory " * 3
            assert read_facts(text, blank).authentication == "label_only"
            assert read_facts(text, signed).authentication == "signature_image"
            assert read_facts(text, digital).authentication == "digital_signature"

            # Vision findings fill gaps but never override the document, or claim a cryptographic signature.
            seen = merge_ai_facts(read_facts(""), {"authentication": "company_stamp", "supplier_gstin": SELLER.lower(), "junk": 1})
            assert (seen.authentication, seen.supplier_gstin) == ("company_stamp", SELLER)
            assert merge_ai_facts(read_facts(""), {"authentication": "digital_signature"}).authentication is None
            assert merge_ai_facts(read_facts(_india()), {"supplier_gstin": BUYER}).supplier_gstin == SELLER
        finally:
            database.DB_PATH, config.COMPANY_NAME = original_db, original_company

    assert words_to_number("Rupees Two Lakh Three Thousand Four Hundred Ninety Five Only") == 203495
    assert words_to_number("Ten Rupees and Fifty Paise") is None
    assert itc_deadline(date(2025, 3, 21)) == date(2025, 11, 30)
    assert itc_deadline(date(2025, 4, 1)) == date(2026, 11, 30)

    print("ALL COMPLIANCE ASSERTIONS PASSED!")


if __name__ == "__main__":
    run_all_assertions()
