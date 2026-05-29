from __future__ import annotations

import os
import re
import time
from decimal import Decimal
from typing import Callable, Literal, TypeVar

from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import BaseModel, Field, ValidationError

from .errors import LLMExtractionError
from .extraction import compact_text
from .schemas import InvoiceDocument, InvoiceItem


Provider = Literal["openai", "gemini", "regex", "auto"]

SYSTEM_PROMPT = """You extract financial document data.
Return only facts visible in the text. Do not calculate, infer, repair, or invent missing values.
For line items, name must be the complete product or service name exactly as written; never abbreviate or truncate it.
extracted_total must be the line total exactly as written.
Use null for unknown header totals. Keep source_text as a short verbatim fragment of the source line.
Do not put amount in words (prose totals like "сто тысяч тенге") in notes; notes are only for extraction caveats."""

LLM_TIMEOUT_SECONDS = 25.0
LLM_MAX_RETRIES = 2
LLM_RETRY_BACKOFF_SECONDS = 1.5
EMPTY_ITEMS_MESSAGE = (
    "Модель не извлекла строки счёта. Проверьте качество скана, попробуйте другой провайдер "
    "или загрузите файл с лучшим разрешением."
)

T = TypeVar("T")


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
    providers: list[str] = []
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


def alternate_provider(provider: str) -> str | None:
    if provider == "openai" and provider_is_configured("gemini"):
        return "gemini"
    if provider == "gemini" and provider_is_configured("openai"):
        return "openai"
    return None


def _is_retryable_exception(exc: Exception) -> bool:
    if isinstance(exc, (APITimeoutError, APIConnectionError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in {429, 500, 502, 503, 504}
    if isinstance(exc, LLMExtractionError):
        return exc.retryable
    return False


def _with_retry(operation: Callable[[], T], *, label: str) -> T:
    last_error: Exception | None = None
    for attempt in range(LLM_MAX_RETRIES + 1):
        try:
            return operation()
        except Exception as exc:
            last_error = exc
            if attempt >= LLM_MAX_RETRIES or not _is_retryable_exception(exc):
                raise
            time.sleep(LLM_RETRY_BACKOFF_SECONDS * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise RuntimeError(f"{label} failed without an exception.")


def _map_openai_error(exc: Exception) -> LLMExtractionError:
    if isinstance(exc, APITimeoutError):
        return LLMExtractionError("OpenAI не ответил вовремя. Повторите попытку.", retryable=True)
    if isinstance(exc, APIConnectionError):
        return LLMExtractionError("Нет соединения с OpenAI. Проверьте сеть и повторите.", retryable=True)
    if isinstance(exc, APIStatusError):
        if exc.status_code == 401:
            return LLMExtractionError("Неверный OPENAI_API_KEY. Проверьте Secrets или .env.")
        if exc.status_code == 429:
            return LLMExtractionError(
                "OpenAI временно перегружен (лимит запросов). Подождите минуту и повторите.",
                retryable=True,
            )
        if exc.status_code >= 500:
            return LLMExtractionError(
                f"Сбой сервера OpenAI ({exc.status_code}). Повторите позже.",
                retryable=True,
            )
        return LLMExtractionError(f"Ошибка OpenAI ({exc.status_code}).")
    if isinstance(exc, ValidationError):
        return LLMExtractionError("OpenAI вернул невалидную структуру счёта.")
    if isinstance(exc, RuntimeError):
        return LLMExtractionError(str(exc))
    return LLMExtractionError(f"Ошибка OpenAI: {exc}")


def _map_gemini_error(exc: Exception) -> LLMExtractionError:
    message = str(exc).lower()
    if "timeout" in message or "deadline" in message:
        return LLMExtractionError("Gemini не ответил вовремя. Повторите попытку.", retryable=True)
    if "429" in message or "quota" in message or "rate" in message:
        return LLMExtractionError(
            "Gemini временно перегружен (лимит запросов). Подождите минуту и повторите.",
            retryable=True,
        )
    if "401" in message or "403" in message or "api key" in message or "permission" in message:
        return LLMExtractionError("Неверный GEMINI_API_KEY. Проверьте Secrets или .env.")
    if "503" in message or "500" in message or "unavailable" in message:
        return LLMExtractionError("Сбой сервера Gemini. Повторите позже.", retryable=True)
    if isinstance(exc, ValidationError):
        return LLMExtractionError("Gemini вернул невалидную структуру счёта.")
    if isinstance(exc, RuntimeError):
        return LLMExtractionError(str(exc))
    return LLMExtractionError(f"Ошибка Gemini: {exc}")


def _require_invoice_items(document: InvoiceDocument, provider: str) -> InvoiceDocument:
    if provider != "regex" and not document.items:
        raise LLMExtractionError(EMPTY_ITEMS_MESSAGE)
    return document


def _gemini_api_key() -> str:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        raise LLMExtractionError("GEMINI_API_KEY не задан. Проверьте Secrets или .env.")
    return api_key


def extract_with_openai(text: str) -> InvoiceDocument:
    if not provider_is_configured("openai"):
        raise LLMExtractionError("OPENAI_API_KEY не задан. Проверьте Secrets или .env.")

    def _call() -> InvoiceDocument:
        client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=LLM_TIMEOUT_SECONDS)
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
        return _require_invoice_items(message.parsed, "openai")

    try:
        return _with_retry(_call, label="OpenAI extraction")
    except LLMExtractionError:
        raise
    except Exception as exc:
        raise _map_openai_error(exc) from exc


def extract_with_gemini(text: str) -> InvoiceDocument:
    if not provider_is_configured("gemini"):
        raise LLMExtractionError("GEMINI_API_KEY не задан. Проверьте Secrets или .env.")

    def _call() -> InvoiceDocument:
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise RuntimeError("Gemini SDK не установлен. Выполните: pip install google-genai") from exc

        client = genai.Client(
            api_key=_gemini_api_key(),
            http_options=types.HttpOptions(timeout=int(LLM_TIMEOUT_SECONDS * 1000)),
        )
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
        document = InvoiceDocument.model_validate(gemini_document.model_dump())
        return _require_invoice_items(document, "gemini")

    try:
        return _with_retry(_call, label="Gemini extraction")
    except LLMExtractionError:
        raise
    except Exception as exc:
        raise _map_gemini_error(exc) from exc


def _extract_with_provider(text: str, provider: str) -> InvoiceDocument:
    if provider == "openai":
        return extract_with_openai(text)
    if provider == "gemini":
        return extract_with_gemini(text)
    return extract_with_regex(text)


def extract_invoice(text: str, provider: Provider = "auto", *, allow_fallback: bool = True) -> tuple[InvoiceDocument, str]:
    primary = resolve_provider(provider)
    try:
        document = _extract_with_provider(text, primary)
        return _require_invoice_items(document, primary), primary
    except LLMExtractionError as primary_error:
        if not allow_fallback or primary == "regex":
            raise
        backup = alternate_provider(primary)
        if backup is None:
            raise
        try:
            document = _extract_with_provider(text, backup)
            document.notes.append(
                f"Использован запасной провайдер ({backup}) после сбоя {primary}: {primary_error.user_message}"
            )
            return _require_invoice_items(document, backup), backup
        except LLMExtractionError:
            raise primary_error from None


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
