from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

from .schemas import InvoiceDocument, ValidationIssue


MONEY_QUANT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def validate_invoice(document: InvoiceDocument, tolerance: Decimal = Decimal("0.01")) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    calculated_sum = Decimal("0")
    for index, item in enumerate(document.items):
        calculated = money(item.quantity * item.unit_price)
        extracted = money(item.extracted_total)
        calculated_sum += calculated

        if abs(calculated - extracted) > tolerance:
            issues.append(
                ValidationIssue(
                    scope="item",
                    severity="error",
                    item_index=index,
                    message="Сумма строки не совпадает с количеством и ценой.",
                    expected=calculated,
                    actual=extracted,
                )
            )

    if document.extracted_total is not None and document.items:
        total = money(document.extracted_total)
        calculated_items = money(calculated_sum)
        if abs(total - calculated_items) > tolerance:
            issues.append(
                ValidationIssue(
                    scope="document",
                    severity="warning",
                    message="Итог документа не совпадает с суммой строк.",
                    expected=calculated_items,
                    actual=total,
                )
            )

    if not document.items:
        issues.append(
            ValidationIssue(
                scope="document",
                severity="error",
                message="Не удалось уверенно извлечь строки документа.",
            )
        )

    return issues


def has_blocking_download_issues(issues: list[ValidationIssue]) -> bool:
    return any(issue.severity == "error" for issue in issues)
