"""Pydantic schemas sent to Gemini structured output."""

from __future__ import annotations

from pydantic import BaseModel, Field


class InvoiceLine(BaseModel):
    description: str = ""
    quantity: float | None = None
    unit_price: float | None = None
    total: float | None = None


class InvoiceFields(BaseModel):
    supplier: str = ""
    invoice_number: str = ""
    date: str = ""
    due_date: str = ""
    currency: str = ""
    subtotal: float | None = None
    vat: float | None = None
    total: float | None = None
    po_reference: str = ""
    line_items: list[InvoiceLine] = Field(default_factory=list)


class QuoteLine(BaseModel):
    description: str = ""
    quantity: float | None = None
    unit_price: float | None = None
    lead_time: str = ""


class QuoteFields(BaseModel):
    supplier: str = ""
    currency: str = ""
    items: list[QuoteLine] = Field(default_factory=list)
    payment_terms: str = ""
    validity: str = ""
    lead_time: str = ""


class ContractTerms(BaseModel):
    parties: list[str] = Field(default_factory=list)
    start_date: str = ""
    end_date: str = ""
    renewal: str = ""
    notice_period: str = ""
    payment_terms: str = ""
    termination: str = ""
    unusual_clauses: list[str] = Field(default_factory=list)


class CvSummary(BaseModel):
    name: str = ""
    title: str = ""
    years_experience: str = ""
    skills: list[str] = Field(default_factory=list)
    summary: str = ""


EXTRACTION_SCHEMAS: dict[str, type[BaseModel]] = {
    "invoice": InvoiceFields,
    "quote": QuoteFields,
    "contract": ContractTerms,
    "cv": CvSummary,
}
