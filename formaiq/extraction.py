from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass

import pdfplumber
import pytesseract
from pytesseract import TesseractNotFoundError
from PIL import Image


@dataclass(frozen=True)
class TextExtraction:
    text: str
    method: str
    quality: str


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


def extract_text(file_name: str, data: bytes) -> TextExtraction:
    configure_tesseract()
    suffix = file_name.lower().rsplit(".", 1)[-1]

    if suffix == "pdf":
        native = extract_pdf_text(data)
        quality = text_quality(native)
        if quality in {"good", "weak"}:
            return TextExtraction(native, "pdfplumber", quality)

        ocr = ocr_pdf(data)
        return TextExtraction(ocr, "ocr_pdf", text_quality(ocr))

    if suffix in {"png", "jpg", "jpeg", "webp", "tif", "tiff"}:
        ocr = ocr_image(data)
        return TextExtraction(ocr, "ocr_image", text_quality(ocr))

    raise ValueError("Поддерживаются только PDF, PNG, JPG, JPEG, WEBP, TIF и TIFF.")


def extract_pdf_text(data: bytes, max_pages: int = 5) -> str:
    pages: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:max_pages]:
            pages.append(page.extract_text(x_tolerance=1, y_tolerance=3) or "")
    return "\n\n".join(pages)


def ocr_image(data: bytes) -> str:
    image = Image.open(io.BytesIO(data)).convert("RGB")
    try:
        return pytesseract.image_to_string(image, lang="rus+eng+kaz")
    except TesseractNotFoundError as exc:
        raise RuntimeError(
            "OCR недоступен: установите Tesseract OCR или укажите TESSERACT_CMD в .env."
        ) from exc


def ocr_pdf(data: bytes, max_pages: int = 5) -> str:
    pages: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages[:max_pages]:
            image = page.to_image(resolution=150).original.convert("RGB")
            try:
                pages.append(pytesseract.image_to_string(image, lang="rus+eng+kaz"))
            except TesseractNotFoundError as exc:
                raise RuntimeError(
                    "OCR недоступен: установите Tesseract OCR или укажите TESSERACT_CMD в .env."
                ) from exc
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
