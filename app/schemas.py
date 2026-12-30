"""Pydantic schemas for strict structured data across all 5 pipeline stages."""

from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field


class LineItem(BaseModel):
    description: str
    quantity: float = 1.0
    unit_price: float = 0.0
    amount: float = 0.0


class ComplianceFacts(BaseModel):
    """What an auditor looks for on the document beyond the payment fields."""

    text_checked: bool = False
    document_title: Optional[str] = None
    supplier_gstin: Optional[str] = None
    buyer_gstin: Optional[str] = None
    supplier_tax_id: Optional[str] = None
    buyer_name: Optional[str] = None
    classification_codes: List[str] = Field(default_factory=list)  # HSN / SAC
    place_of_supply: Optional[str] = None
    reverse_charge_stated: bool = False
    tax_heads: Dict[str, float] = Field(default_factory=dict)  # IGST / CGST / SGST / UTGST amounts
    irn: Optional[str] = None
    einvoice_exemption_declared: bool = False
    is_ticket: bool = False
    already_paid_evidence: Optional[str] = None
    amount_in_words: Optional[str] = None
    authentication: Optional[str] = None


class ExtractedInvoice(BaseModel):
    vendor_name: Optional[str] = None
    vendor_address: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    po_number: Optional[str] = None
    currency: str = "USD"
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = 0.0
    tax_rate_pct: Optional[float] = None
    tax_embedded: bool = False
    total_amount: Optional[float] = None
    line_items: List[LineItem] = Field(default_factory=list)
    is_scanned_image: bool = False
    extraction_engine: str = "gemini-2.5-flash"
    overall_confidence: float = 0.95
    field_confidence: Dict[str, float] = Field(default_factory=dict)
    extraction_notes: List[str] = Field(default_factory=list)
    compliance: ComplianceFacts = Field(default_factory=ComplianceFacts)


class VendorMatchResult(BaseModel):
    matched: bool
    vendor_id: Optional[str] = None
    canonical_name: Optional[str] = None
    vendor_email: Optional[str] = None
    tax_id: Optional[str] = None
    status: Optional[str] = None
    similarity_score: float = 0.0
    match_method: str = "none"  # exact | fuzzy | none


class POMatchResult(BaseModel):
    matched: bool
    po_number: Optional[str] = None
    match_method: str = "none"  # explicit | inferred | none
    match_confidence: float = 0.0
    po_total: float = 0.0
    po_currency: str = "USD"
    prior_invoiced: float = 0.0
    remaining_before: float = 0.0
    po_line_items: List[LineItem] = Field(default_factory=list)
    notes: str = ""


class RuleEvaluation(BaseModel):
    rule_id: str
    rule_name: str
    status: str  # PASS | WARN | FAIL
    severity: str  # INFO | REVIEW | BLOCKING
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)


class DecisionOutput(BaseModel):
    decision: str  # AUTO_APPROVED | FLAGGED_FOR_REVIEW | REJECTED
    headline: str
    plain_english_reasoning: str
    recommended_action: str
    vendor_email_subject: Optional[str] = None
    vendor_email_body: Optional[str] = None
    risk_score: int = 0  # 0 (clean) to 100 (critical risk)


class HumanOverrideRequest(BaseModel):
    action: str  # APPROVED_BY_HUMAN | REJECTED_BY_HUMAN
    reviewer_name: str = "AP Manager"
    note: str = ""


class VendorCreateRequest(BaseModel):
    name: str = Field(max_length=200)
    tax_id: str = Field(default="", max_length=50)
    payment_terms: str = Field(default="Net 30", max_length=50)
    email: str = Field(default="", max_length=200)


class VendorStatusRequest(BaseModel):
    status: str  # ACTIVE | INACTIVE


class POLineItemRequest(BaseModel):
    description: str = Field(min_length=1, max_length=300)
    quantity: float = Field(gt=0, allow_inf_nan=False)
    unit_price: float = Field(ge=0, allow_inf_nan=False)


class POCreateRequest(BaseModel):
    vendor_id: str
    po_number: str = Field(default="", max_length=20)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    po_total: float = Field(gt=0, allow_inf_nan=False)
    line_items: List[POLineItemRequest] = Field(min_length=1, max_length=50)


class SettingsUpdateRequest(BaseModel):
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
