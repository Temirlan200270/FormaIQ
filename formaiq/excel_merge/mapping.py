from __future__ import annotations

import re

FIELD_SYNONYMS: dict[str, list[str]] = {
    "name": [
        "наименование",
        "наименование товара",
        "товар",
        "название",
        "описание",
        "атауы",
        "атау",
        "item",
        "description",
        "product",
        "name",
    ],
    "quantity": [
        "кол-во",
        "количество",
        "кол",
        "саны",
        "сан",
        "qty",
        "quantity",
        "amount qty",
    ],
    "unit_price": [
        "цена",
        "цена за ед",
        "бағасы",
        "баға",
        "unit price",
        "price",
        "стоимость ед",
    ],
    "extracted_total": [
        "сумма",
        "сомасы",
        "сома",
        "итого строки",
        "amount",
        "line total",
        "total",
        "стоимость",
    ],
    "source_text": [
        "фрагмент",
        "источник",
        "source",
        "source text",
        "комментарий",
    ],
}

FOOTER_MARKERS = (
    "итого",
    "всего",
    "total",
    "итог",
    "amount due",
    "к оплате",
    "сумма к оплате",
    "барлығы",
    "барлык",
    "жиыны",
    "жиын",
)

MERGE_WRITABLE_FIELDS = ("name", "quantity", "unit_price", "extracted_total")
MERGE_REQUIRED_FIELDS = ("name",)
MERGE_VALUE_FIELDS = ("quantity", "unit_price", "extracted_total")


def normalize_header(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip().lower().replace("ё", "е")
    text = re.sub(r"\s+", " ", text)
    return text


def header_match_score(header: str, field: str) -> float:
    normalized = normalize_header(header)
    if not normalized:
        return 0.0

    synonyms = FIELD_SYNONYMS.get(field, [])
    best = 0.0
    for synonym in synonyms:
        if normalized == synonym:
            best = max(best, 1.0)
        elif synonym in normalized or normalized in synonym:
            best = max(best, 0.85)
        elif normalized.startswith(synonym[: max(3, len(synonym) // 2)]):
            best = max(best, 0.55)
    return best


def is_footer_row(values: list[object]) -> bool:
    joined = normalize_header(" ".join(str(value) for value in values if value is not None))
    if not joined:
        return False
    return any(marker in joined for marker in FOOTER_MARKERS)


def map_columns(headers: dict[int, str]) -> dict[str, int]:
    assignments: dict[str, int] = {}
    used_columns: set[int] = set()

    scores: list[tuple[float, str, int]] = []
    for column_index, header in headers.items():
        for field in FIELD_SYNONYMS:
            score = header_match_score(header, field)
            if score >= 0.55:
                scores.append((score, field, column_index))

    scores.sort(reverse=True, key=lambda item: item[0])
    for score, field, column_index in scores:
        if field in assignments or column_index in used_columns:
            continue
        assignments[field] = column_index
        used_columns.add(column_index)
    return assignments


def mapping_is_usable(field_to_column: dict[str, int]) -> bool:
    if "name" not in field_to_column:
        return False
    return any(field in field_to_column for field in MERGE_VALUE_FIELDS)
