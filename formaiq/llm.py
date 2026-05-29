from __future__ import annotations

import os
import re
from decimal import Decimal
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel, Field

from .extraction import compact_text
from .schemas import InvoiceDocument, InvoiceItem


Provider = Literal["openai", "gemini", "regex", "auto"]

SYSTEM_PROMPT = """You extract financial document data.
Return only facts visible in the text. Do not calculate, infer, repair, or invent missing values.
For line items, name must be the complete product or service name exactly as written; never abbreviate or truncate it.
extracted_total must be the line total exactly as written.
Use null for unknown header totals. Keep source_text as a short verbatim fragment of the source line."""


class GeminiInvoiceItem(BaseModel):
    name: str
    quantity: str = "1"
    unit_price: str = "0"
    extracted_total: str = "0"
    currency: str | None = None
    source_text: str | None = None


class GeminiInvoiceDocument(BaseModel):
    document_type: Literal["invoice", "receipt", "report", "unknown"] = "invoice"
    invoice_number: str | None = None
    invoice_date: str | None = None
    vendor: str | None = None
    buyer: str | None = None
    currency: str | None = None
    extracted_subtotal: str | None = None
    extracted_vat: str | None = None
    extracted_total: str | None = None
    items: list[GeminiInvoiceItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def provider_is_configured(provider: str) -> bool:
    if provider == "openai":
        return bool(os.getenv("OPENAI_API_KEY"))
    if provider == "gemini":
        return bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY"))
    return True


def configured_providers() -> list[str]:
    providers = []
    if provider_is_configured("openai"):
        providers.append("openai")
    if provider_is_configured("gemini"):
        providers.append("gemini")
    providers.append("regex")
    return providers


def resolve_provider(provider: Provider = "auto") -> str:
    if provider != "auto":
        return provider
    if provider_is_configured("openai"):
        return "openai"
    if provider_is_configured("gemini"):
        return "gemini"
    return "regex"


def extract_invoice(text: str, provider: Provider = "auto") -> InvoiceDocument:
    provider = resolve_provider(provider)
    if provider == "openai":
        return extract_with_openai(text)
    if provider == "gemini":
        return extract_with_gemini(text)
    return extract_with_regex(text)


def extract_with_openai(text: str) -> InvoiceDocument:
    if not provider_is_configured("openai"):
        raise RuntimeError("OPENAI_API_KEY is not set.")

    client = OpenAI()
    completion = client.chat.completions.parse(
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": compact_text(text)},
        ],
        response_format=InvoiceDocument,
    )
    message = completion.choices[0].message
    if not message.parsed:
        raise RuntimeError(message.refusal or "OpenAI did not return structured data.")
    return message.parsed


def extract_with_gemini(text: str) -> InvoiceDocument:
    if not provider_is_configured("gemini"):
        raise RuntimeError("GEMINI_API_KEY is not set.")

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError("Gemini SDK is not installed. Run: pip install google-genai") from exc

    client = genai.Client()
    response = client.models.generate_content(
        model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        contents=f"{SYSTEM_PROMPT}\n\nDocument text:\n{compact_text(text)}",
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=GeminiInvoiceDocument,
        ),
    )
    if not response.text:
        raise RuntimeError("Gemini did not return structured data.")

    gemini_document = GeminiInvoiceDocument.model_validate_json(response.text)
    return InvoiceDocument.model_validate(gemini_document.model_dump())


LINE_RE = re.compile(
    r"(?P<name>[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9 .,_/-]{3,}?)\s+"
    r"(?P<qty>\d+(?:[,.]\d+)?)\s+"
    r"(?P<price>\d[\d\s]*(?:[,.]\d{2})?)\s+"
    r"(?P<total>\d[\d\s]*(?:[,.]\d{2})?)"
)


TOTAL_RE = re.compile(
    r"(?:итого|всего|total|amount due)[^\d]{0,20}(?P<total>\d[\d\s]*(?:[,.]\d{2})?)",
    re.IGNORECASE,
)


def extract_with_regex(text: str) -> InvoiceDocument:
    items: list[InvoiceItem] = []
    for match in LINE_RE.finditer(text):
        item = InvoiceItem(
            name=match.group("name"),
            quantity=match.group("qty"),
            unit_price=match.group("price"),
            extracted_total=match.group("total"),
            source_text=match.group(0)[:200],
        )
        if item.name.lower().strip() not in {"итого", "total"}:
            items.append(item)

    total_match = None
    for total_match in TOTAL_RE.finditer(text):
        pass

    extracted_total: Decimal | None = None
    if total_match:
        extracted_total = InvoiceItem.parse_decimal(total_match.group("total"))

    notes = ["Used local regex parser because no LLM provider key is configured."]
    return InvoiceDocument(document_type="invoice", extracted_total=extracted_total, items=items, notes=notes)
