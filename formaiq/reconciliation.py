from __future__ import annotations

import difflib
import re
from decimal import Decimal

from .schemas import InvoiceDocument, ReconciliationRow
from .validation import money


def normalize_key(value: str) -> str:
    text = value.lower()
    text = re.sub(r"[^a-zа-яё0-9]+", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


def reconcile_documents(
    first: InvoiceDocument,
    second: InvoiceDocument,
    tolerance: Decimal = Decimal("0.01"),
    match_threshold: float = 0.78,
) -> list[ReconciliationRow]:
    first_items = [(normalize_key(item.name), item) for item in first.items]
    second_items = [(normalize_key(item.name), item) for item in second.items]
    used_second: set[int] = set()
    rows: list[ReconciliationRow] = []

    for first_key, first_item in first_items:
        best_index: int | None = None
        best_score = 0.0
        for index, (second_key, _) in enumerate(second_items):
            if index in used_second:
                continue
            score = difflib.SequenceMatcher(None, first_key, second_key).ratio()
            if score > best_score:
                best_score = score
                best_index = index

        if best_index is None or best_score < match_threshold:
            rows.append(
                ReconciliationRow(
                    status="missing_in_second",
                    key=first_key,
                    first_name=first_item.name,
                    first_amount=money(first_item.extracted_total),
                    note="Строка есть только в первом документе.",
                )
            )
            continue

        used_second.add(best_index)
        second_key, second_item = second_items[best_index]
        first_amount = money(first_item.extracted_total)
        second_amount = money(second_item.extracted_total)
        diff = money(second_amount - first_amount)

        if abs(diff) > tolerance:
            rows.append(
                ReconciliationRow(
                    status="amount_mismatch",
                    key=first_key,
                    first_name=first_item.name,
                    second_name=second_item.name,
                    first_amount=first_amount,
                    second_amount=second_amount,
                    difference=diff,
                    note="Названия похожи, но суммы отличаются.",
                )
            )
        else:
            rows.append(
                ReconciliationRow(
                    status="match",
                    key=first_key,
                    first_name=first_item.name,
                    second_name=second_item.name,
                    first_amount=first_amount,
                    second_amount=second_amount,
                    difference=diff,
                    note="Совпадает.",
                )
            )

    for index, (second_key, second_item) in enumerate(second_items):
        if index not in used_second:
            rows.append(
                ReconciliationRow(
                    status="missing_in_first",
                    key=second_key,
                    second_name=second_item.name,
                    second_amount=money(second_item.extracted_total),
                    note="Строка есть только во втором документе.",
                )
            )

    return rows
