from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass

import pdfplumber
import pytesseract
from pytesseract import TesseractError, TesseractNotFoundError
from PIL import Image


@dataclass(frozen=True)
class TextExtraction:
    text: str
    method: str
    quality: str
    ocr_lang_warning: str | None = None


KEYWORDS = (
    "invoice",
    "счет",
    "счёт",
    "итого",
    "total",
    "amount",
    "quantity",
    "количество",
    "цена",
    "сумма",
    "ндс",
    "vat",
)

OCR_LANG_ATTEMPTS: tuple[str, ...] = ("rus+eng+kaz", "rus+eng")
OCR_LANG_FALLBACK_WARNING = (
    "Казахский языковой пакет OCR недоступен — использованы только rus+eng."
)
TESSERACT_NOT_FOUND_MESSAGE = (
    "Tesseract OCR не найден на сервере. Установите Tesseract или укажите путь в TESSERACT_CMD."
)
TESSERACT_LANG_FAILED_MESSAGE = (
    "Не удалось распознать текст OCR. Проверьте языковые пакеты rus, eng и kaz."
)


def configure_tesseract() -> None:
    cmd = os.getenv("TESSERACT_CMD")
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd


def text_quality(text: str) -> str:
    clean = text.strip()
    if len(clean) < 80:
        return "poor"

    digits = sum(char.isdigit() for char in clean)
    letters = sum(char.isalpha() for char in clean)
    keyword_hits = sum(1 for keyword in KEYWORDS if keyword in clean.lower())
    replacement_chars = clean.count("\ufffd")

    if digits < 6 or letters < 20 or replacement_chars > 5:
        return "poor"
    if keyword_hits == 0 and digits < 20:
        return "weak"
    return "good"


def _image_to_string(image: Image.Image, lang: str) -> str:
    return pytesseract.image_to_string(image, lang=lang)


def _ocr_image(image: Image.Image) -> tuple[str, str | None]:
    last_lang_error: TesseractError | None = None
    for index, lang in enumerate(OCR_LANG_ATTEMPTS):
        try:
            text = _image_to_string(image, lang)
            warning = OCR_LANG_FALLBACK_WARNING if index > 0 else None
            return text, warning
        except TesseractNotFoundError as exc:
            raise RuntimeError(TESSERACT_NOT_FOUND_MESSAGE) from exc
        except TesseractError as exc:
            last_lang_error = exc
            if index < len(OCR_LANG_ATTEMPTS) - 1:
                continue
            raise RuntimeError(TESSERACT_LANG_FAILED_MESSAGE) from exc
    if last_lang_error is not None:
        raise RuntimeError(TESSERACT_LANG_FAILED_MESSAGE) from last_lang_error
    return "", None


def ocr_image(data: bytes) -> tuple[str, str | None]:
    image = Image.open(io.BytesIO(data)).convert("RGB")
    try:
        return _ocr_image(image)
    except TesseractNotFoundError as exc:
        raise RuntimeError(TESSERACT_NOT_FOUND_MESSAGE) from exc


def ocr_pdf(data: bytes, max_pages: int = 5) -> tuple[str, str | None]:
    pages: list[str] = []
    lang_warning: str | None = None
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages[:max_pages]:
                image = page.to_image(resolution=150).original.convert("RGB")
                page_text, warning = _ocr_image(image)
                pages.append(page_text)
                if warning and not lang_warning:
                    lang_warning = warning
    except TesseractNotFoundError as exc:
        raise RuntimeError(TESSERACT_NOT_FOUND_MESSAGE) from exc
    return "\n\n".join(pages), lang_warning


def extract_text(file_name: str, data: bytes) -> TextExtraction:
    configure_tesseract()
    suffix = file_name.lower().rsplit(".", 1)[-1]

    if suffix == "pdf":
        native = extract_pdf_text(data)
        quality = text_quality(native)
        if quality in {"good", "weak"}:
            return TextExtraction(native, "pdfplumber", quality)

        ocr_text, ocr_warning = ocr_pdf(data)
        return TextExtraction(ocr_text, "ocr_pdf", text_quality(ocr_text), ocr_lang_warning=ocr_warning)

    if suffix in {"png", "jpg", "jpeg", "webp", "tif", "tiff"}:
        ocr_text, ocr_warning = ocr_image(data)
        return TextExtraction(ocr_text, "ocr_image", text_quality(ocr_text), ocr_lang_warning=ocr_warning)

    raise ValueError("Поддерживаются только PDF, PNG, JPG, JPEG, WEBP, TIF и TIFF.")


def extract_pdf_text(data: bytes, max_pages: int = 5) -> str:
    pages: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:max_pages]:
            pages.append(page.extract_text(x_tolerance=1, y_tolerance=3) or "")
    return "\n\n".join(pages)


def render_pdf_page(data: bytes, page_index: int = 0, resolution: int = 150) -> Image.Image:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if not pdf.pages:
            raise ValueError("PDF does not contain pages.")
        index = min(max(page_index, 0), len(pdf.pages) - 1)
        return pdf.pages[index].to_image(resolution=resolution).original.convert("RGB")


def pdf_page_count(data: bytes) -> int:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return len(pdf.pages)


def compact_text(text: str, limit: int = 24000) -> str:
    normalized = re.sub(r"[ \t]+", " ", text)
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    return normalized[:limit]
