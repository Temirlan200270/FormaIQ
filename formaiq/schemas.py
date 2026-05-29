from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class InvoiceItem(BaseModel):
    name: str = Field(description="Complete item or service name exactly as written in the document, without abbreviation")
    quantity: Decimal = Field(default=Decimal("1"), description="Quantity extracted from the document")
    unit_price: Decimal = Field(default=Decimal("0"), description="Unit price extracted from the document")
    extracted_total: Decimal = Field(default=Decimal("0"), description="Line total exactly as written in the document")
    currency: str | None = Field(default=None, description="Currency if explicitly present")
    source_text: str | None = Field(default=None, description="Short original text fragment used for this row")

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return " ".join(value.split()).strip()

    @field_validator("quantity", "unit_price", "extracted_total", mode="before")
    @classmethod
    def parse_decimal(cls, value: object) -> Decimal:
        if isinstance(value, Decimal):
            return value
        if value is None or value == "":
            return Decimal("0")
        if isinstance(value, int):
            return Decimal(value)
        if isinstance(value, float):
            return Decimal(str(value))
        text = str(value).strip()
        if text.lower() == "nan":
            return Decimal("0")
        text = re.sub(r"[^\d,.\-]", "", text.replace("\u00a0", " "))
        if "," in text and "." in text:
            if text.rfind(",") > text.rfind("."):
                text = text.replace(".", "").replace(",", ".")
            else:
                text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
        if not text or text in {"-", ".", ",", "-.", "-,"}:
            return Decimal("0")
        try:
            return Decimal(text)
        except InvalidOperation:
            return Decimal("0")


class InvoiceDocument(BaseModel):
    document_type: Literal["invoice", "receipt", "report", "unknown"] = "invoice"
    invoice_number: str | None = None
    invoice_date: str | None = None
    vendor: str | None = None
    buyer: str | None = None
    currency: str | None = None
    extracted_subtotal: Decimal | None = None
    extracted_vat: Decimal | None = None
    extracted_total: Decimal | None = None
    items: list[InvoiceItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @field_validator("extracted_subtotal", "extracted_vat", "extracted_total", mode="before")
    @classmethod
    def parse_optional_decimal(cls, value: object) -> Decimal | None:
        if value is None or value == "":
            return None
        return InvoiceItem.parse_decimal(value)


class ValidationIssue(BaseModel):
    scope: Literal["document", "item"]
    severity: Literal["error", "warning"]
    message: str
    item_index: int | None = None
    expected: Decimal | None = None
    actual: Decimal | None = None


class ExtractionResult(BaseModel):
    file_name: str
    extraction_method: str
    text_quality: str
    llm_provider: str = "regex"
    document: InvoiceDocument
    issues: list[ValidationIssue] = Field(default_factory=list)
    processing_notes: list[str] = Field(default_factory=list)


class ReconciliationRow(BaseModel):
    status: Literal["match", "amount_mismatch", "missing_in_first", "missing_in_second"]
    key: str
    first_name: str | None = None
    second_name: str | None = None
    first_amount: Decimal | None = None
    second_amount: Decimal | None = None
    difference: Decimal | None = None
    note: str
