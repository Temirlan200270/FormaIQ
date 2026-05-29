from __future__ import annotations

import io
from decimal import Decimal

import pandas as pd
from openpyxl import Workbook, load_workbook
from zipfile import BadZipFile
from openpyxl.worksheet.worksheet import Worksheet

from formaiq.export import INVOICE_UI_COLUMNS_REVERSE

from .cells import is_formula_cell, write_cell_from_template
from .models import InsertPlan

FALLBACK_HEADERS = (
    ("name", "Наименование"),
    ("quantity", "Кол-во"),
    ("unit_price", "Цена"),
    ("extracted_total", "Сумма"),
)



def _normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    rename = {column: INVOICE_UI_COLUMNS_REVERSE[column] for column in df.columns if column in INVOICE_UI_COLUMNS_REVERSE}
    if rename:
        return df.rename(columns=rename)
    return df


def _row_field_values(row: pd.Series) -> dict[str, object]:
    values: dict[str, object] = {}
    for field, _label in FALLBACK_HEADERS:
        if field not in row.index:
            continue
        raw = row[field]
        if raw is None or (isinstance(raw, float) and pd.isna(raw)):
            continue
        if field == "quantity":
            try:
                values[field] = float(raw)
            except (TypeError, ValueError):
                values[field] = raw
            continue
        if field in {"unit_price", "extracted_total"}:
            text = str(raw).strip().replace(" ", "").replace(",", ".")
            try:
                values[field] = float(Decimal(text))
            except Exception:
                values[field] = raw
            continue
        values[field] = str(raw).strip()
    return values


def _template_has_row_formula(sheet: Worksheet, template_row: int, column: int) -> bool:
    return is_formula_cell(sheet.cell(template_row, column))


def _ensure_write_capacity(sheet: Worksheet, plan: InsertPlan, rows_needed: int) -> list[str]:
    warnings: list[str] = []
    if plan.footer_row is None:
        return warnings
    if rows_needed <= plan.max_data_rows:
        return warnings

    extra_rows = rows_needed - plan.max_data_rows
    sheet.insert_rows(plan.footer_row, extra_rows)
    warnings.append(
        f"Раздвинули подвал: вставлено {extra_rows} пустых строк перед строкой {plan.footer_row + extra_rows}."
    )
    warnings.append(
        "Подвал раздвинут. Формулы автосуммы (SUM) в скачанном файле могут потребовать "
        "ручного расширения диапазона в Microsoft Excel."
    )
    return warnings


def _write_fallback_sheet(workbook: Workbook, df: pd.DataFrame, plan: InsertPlan) -> None:
    title = plan.fallback_sheet_name
    if title in workbook.sheetnames:
        sheet = workbook[title]
        if sheet.max_row > 0:
            sheet.delete_rows(1, sheet.max_row)
    else:
        sheet = workbook.create_sheet(title)

    for column_index, (_field, label) in enumerate(FALLBACK_HEADERS, start=1):
        sheet.cell(row=1, column=column_index, value=label)

    normalized = _normalize_dataframe(df)
    for row_index, (_, row) in enumerate(normalized.iterrows(), start=2):
        values = _row_field_values(row)
        for column_index, (field, _label) in enumerate(FALLBACK_HEADERS, start=1):
            if field in values:
                sheet.cell(row=row_index, column=column_index, value=values[field])


def _write_into_sheet(sheet: Worksheet, df: pd.DataFrame, plan: InsertPlan) -> list[str]:
    warnings: list[str] = []
    normalized = _normalize_dataframe(df)
    total_rows = len(normalized)
    rows_to_write = plan.rows_to_write(total_rows)

    warnings.extend(_ensure_write_capacity(sheet, plan, rows_to_write))

    for offset in range(rows_to_write):
        target_row = plan.first_write_row + offset
        row = normalized.iloc[offset]
        values = _row_field_values(row)

        for field, column_index in plan.field_to_column.items():
            if field not in values:
                continue

            use_formula_template = _template_has_row_formula(sheet, plan.style_sample_row, column_index)
            write_cell_from_template(
                sheet,
                target_row=target_row,
                column=column_index,
                template_row=plan.style_sample_row,
                value=values[field],
                allow_formula_fill=use_formula_template,
            )

    if total_rows > 0 and rows_to_write == 0:
        warnings.append("Не удалось записать ни одной строки в шаблон — проверьте сопоставление колонок.")
    elif total_rows > rows_to_write and plan.footer_row is None:
        warnings.append(
            f"Записано {rows_to_write} из {total_rows} строк (лимит {plan.max_data_rows} без подвала)."
        )

    return warnings


def fill_workbook_copy(
    workbook_bytes: bytes,
    table_df: pd.DataFrame,
    plan: InsertPlan,
) -> tuple[bytes, list[str]]:
    buffer = io.BytesIO(workbook_bytes)
    try:
        workbook = load_workbook(buffer, read_only=False, data_only=False, keep_vba=True)
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        raise ValueError("Файл повреждён или не является корректным Excel (.xlsx/.xlsm).") from exc
    runtime_warnings: list[str] = list(plan.warnings)

    if plan.use_fallback_sheet:
        _write_fallback_sheet(workbook, table_df, plan)
    else:
        if plan.sheet_name not in workbook.sheetnames:
            workbook.close()
            raise ValueError(f"Лист «{plan.sheet_name}» не найден в файле.")
        sheet = workbook[plan.sheet_name]
        runtime_warnings.extend(_write_into_sheet(sheet, table_df, plan))

    output = io.BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue(), runtime_warnings
