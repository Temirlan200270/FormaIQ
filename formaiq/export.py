from __future__ import annotations

import io
import re
from decimal import Decimal
from math import isnan

import pandas as pd
from openpyxl.styles import PatternFill
from openpyxl.utils import get_column_letter

from .schemas import ExtractionResult, InvoiceDocument, ReconciliationRow, ValidationIssue
from .validation import money, validate_invoice


ERROR_FILL = PatternFill(start_color="F8D7DA", end_color="F8D7DA", fill_type="solid")
WARNING_FILL = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")

INVOICE_UI_COLUMNS: dict[str, str] = {
    "name": "Наименование",
    "quantity": "Кол-во",
    "unit_price": "Цена",
    "extracted_total": "Сумма",
    "source_text": "Фрагмент",
}
INVOICE_UI_COLUMNS_REVERSE: dict[str, str] = {label: key for key, label in INVOICE_UI_COLUMNS.items()}

VALIDATION_UI_COLUMNS: dict[str, str] = {
    "severity": "Уровень",
    "scope": "Область",
    "item_index": "Строка",
    "message": "Сообщение",
    "expected": "Ожидалось",
    "actual": "Фактически",
}


def name_from_source_text(source_text: str | None) -> str | None:
    if not source_text:
        return None
    match = re.match(r"^(.+?)\s+(?=\d)", source_text.strip())
    if not match:
        return None
    return " ".join(match.group(1).split())


def resolve_item_name(name: str, source_text: str | None) -> str:
    from_source = name_from_source_text(source_text)
    if not from_source:
        return name
    normalized_name = " ".join(name.split()).strip()
    if not normalized_name:
        return from_source
    if len(normalized_name) < len(from_source) and from_source.lower().startswith(normalized_name.lower()):
        return from_source
    return name


def decimal_to_str(value: Decimal | None) -> str:
    if value is None:
        return ""
    return str(money(value))


def invoice_to_dataframe(document: InvoiceDocument, issues: list[ValidationIssue] | None = None) -> pd.DataFrame:
    issue_indexes = {issue.item_index for issue in issues or [] if issue.item_index is not None}
    rows = []
    for index, item in enumerate(document.items):
        calculated = money(item.quantity * item.unit_price)
        rows.append(
            {
                "status": "⚠️ Ошибка" if index in issue_indexes else "✅ OK",
                "name": resolve_item_name(item.name, item.source_text),
                "quantity": str(item.quantity),
                "unit_price": decimal_to_str(item.unit_price),
                "extracted_total": decimal_to_str(item.extracted_total),
                "calculated_total": decimal_to_str(calculated),
                "currency": item.currency or document.currency or "",
                "source_text": item.source_text or "",
            }
        )
    return pd.DataFrame(rows)


def invoice_to_ui_dataframe(document: InvoiceDocument, issues: list[ValidationIssue] | None = None) -> pd.DataFrame:
    internal = invoice_to_dataframe(document, issues)
    visible = [column for column in INVOICE_UI_COLUMNS if column in internal.columns]
    return internal[visible].rename(columns=INVOICE_UI_COLUMNS)


def normalize_editor_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    rename = {column: INVOICE_UI_COLUMNS_REVERSE[column] for column in df.columns if column in INVOICE_UI_COLUMNS_REVERSE}
    if rename:
        return df.rename(columns=rename)
    return df


def dataframe_to_invoice(df: pd.DataFrame, base: InvoiceDocument) -> InvoiceDocument:
    df = normalize_editor_dataframe(df)
    def clean(value: object, default: str = "") -> str:
        if value is None:
            return default
        if isinstance(value, float) and isnan(value):
            return default
        text = str(value)
        if text.lower() == "nan":
            return default
        return text

    payload = base.model_dump()
    payload["items"] = []
    for _, row in df.iterrows():
        if not clean(row.get("name")).strip():
            continue
        payload["items"].append(
            {
                "name": clean(row.get("name")),
                "quantity": clean(row.get("quantity"), "0"),
                "unit_price": clean(row.get("unit_price"), "0"),
                "extracted_total": clean(row.get("extracted_total"), "0"),
                "currency": clean(row.get("currency")) or base.currency,
                "source_text": clean(row.get("source_text")) or None,
            }
        )
    return InvoiceDocument.model_validate(payload)


def issues_to_dataframe(issues: list[ValidationIssue], *, localized: bool = False) -> pd.DataFrame:
    df = pd.DataFrame(
        [
            {
                "severity": issue.severity,
                "scope": issue.scope,
                "item_index": "" if issue.item_index is None else issue.item_index + 1,
                "message": issue.message,
                "expected": decimal_to_str(issue.expected),
                "actual": decimal_to_str(issue.actual),
            }
            for issue in issues
        ]
    )
    if localized and not df.empty:
        return df.rename(columns=VALIDATION_UI_COLUMNS)
    return df


def _set_invoice_column_widths(sheet) -> None:
    widths = (42, 10, 12, 14, 52)
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width


def reconciliation_to_dataframe(rows: list[ReconciliationRow]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "status": row.status,
                "first_name": row.first_name or "",
                "second_name": row.second_name or "",
                "first_amount": decimal_to_str(row.first_amount),
                "second_amount": decimal_to_str(row.second_amount),
                "difference": decimal_to_str(row.difference),
                "note": row.note,
            }
            for row in rows
        ]
    )


NUMERIC_EXCEL_COLUMNS: tuple[str, ...] = ("Кол-во", "Цена", "Сумма")


def _coerce_numeric_excel_columns(result_df: pd.DataFrame) -> pd.DataFrame:
    for column in NUMERIC_EXCEL_COLUMNS:
        if column not in result_df.columns:
            continue
        cleaned = (
            result_df[column]
            .astype(str)
            .str.replace(r"\s+", "", regex=True)
            .str.replace(",", ".")
        )
        result_df[column] = pd.to_numeric(cleaned, errors="coerce").fillna(0)
    return result_df


def table_to_excel_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    export_df = df.drop(columns=["status", "calculated_total", "currency"], errors="ignore")
    export_df = normalize_editor_dataframe(export_df)
    columns = [column for column in INVOICE_UI_COLUMNS if column in export_df.columns]
    result_df = export_df[columns].rename(columns=INVOICE_UI_COLUMNS)
    return _coerce_numeric_excel_columns(result_df)


def write_invoice_table_excel(table_df: pd.DataFrame, issue_indexes: set[int] | None = None) -> bytes:
    invoice_df = table_to_excel_dataframe(table_df)
    issue_indexes = issue_indexes or set()

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        invoice_df.to_excel(writer, sheet_name="Данные", index=False)
        sheet = writer.book["Данные"]
        _set_invoice_column_widths(sheet)
        for row_index in range(len(invoice_df)):
            if row_index in issue_indexes:
                for cell in sheet[row_index + 2]:
                    cell.fill = ERROR_FILL
    return output.getvalue()


def invoice_excel_bytes(result: ExtractionResult, document: InvoiceDocument | None = None) -> bytes:
    document = document or result.document
    issues = validate_invoice(document)
    invoice_df = invoice_to_ui_dataframe(document, issues)
    issue_indexes = {issue.item_index for issue in issues if issue.item_index is not None}
    return write_invoice_table_excel(invoice_df, issue_indexes)


def reconciliation_excel_bytes(rows: list[ReconciliationRow]) -> bytes:
    df = reconciliation_to_dataframe(rows)
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Reconciliation", index=False)
        sheet = writer.book["Reconciliation"]
        for row_index, status in enumerate(df["status"], start=2):
            if status != "match":
                for cell in sheet[row_index]:
                    cell.fill = ERROR_FILL
    return output.getvalue()
