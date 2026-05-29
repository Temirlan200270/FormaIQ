from __future__ import annotations

import io
from typing import Any

from openpyxl import load_workbook
from zipfile import BadZipFile
from openpyxl.worksheet.worksheet import Worksheet

from .mapping import (
    MERGE_WRITABLE_FIELDS,
    is_footer_row,
    map_columns,
    mapping_is_usable,
)
from .models import AnalysisResult, InsertPlan, TableCandidate

MAX_SCAN_ROWS = 80
MAX_SCAN_COLS = 30
MIN_HEADER_MATCHES = 2
FALLBACK_CONFIDENCE = 0.45
MAX_APPEND_SLOTS_WITHOUT_FOOTER = 50


def _cell_value(cell: Any) -> object:
    return cell.value


def _is_formula_cell(sheet: Worksheet, row: int, column: int) -> bool:
    cell = sheet.cell(row=row, column=column)
    if cell.data_type == "f":
        return True
    value = cell.value
    return isinstance(value, str) and value.startswith("=")


def _row_values(sheet: Worksheet, row: int, max_col: int = MAX_SCAN_COLS) -> list[object]:
    return [_cell_value(sheet.cell(row=row, column=col)) for col in range(1, max_col + 1)]


def _headers_in_row(sheet: Worksheet, row: int) -> dict[int, str]:
    headers: dict[int, str] = {}
    for column in range(1, MAX_SCAN_COLS + 1):
        value = _cell_value(sheet.cell(row=row, column=column))
        if value is None or str(value).strip() == "":
            continue
        headers[column] = str(value).strip()
    return headers


def _count_header_matches(headers: dict[int, str]) -> int:
    field_to_column = map_columns(headers)
    return sum(1 for field in MERGE_WRITABLE_FIELDS if field in field_to_column)


def _row_has_data(
    sheet: Worksheet,
    row: int,
    name_column: int | None,
    field_to_column: dict[str, int],
) -> bool:
    if is_footer_row(_row_values(sheet, row)):
        return False
    columns_to_check: list[int] = []
    if name_column is not None:
        columns_to_check.append(name_column)
    else:
        columns_to_check.extend(field_to_column.values())

    for column in columns_to_check:
        value = _cell_value(sheet.cell(row=row, column=column))
        if value is None:
            continue
        if str(value).strip():
            return True
    return False


def _is_sum_formula_row(sheet: Worksheet, row: int, total_column: int | None) -> bool:
    if total_column is None:
        return False
    if not _is_formula_cell(sheet, row, total_column):
        return False
    value = _cell_value(sheet.cell(row=row, column=total_column))
    return isinstance(value, str) and "SUM" in value.upper()


def _find_footer_row(sheet: Worksheet, start_row: int, total_column: int | None) -> int | None:
    for row in range(start_row, MAX_SCAN_ROWS + 1):
        values = _row_values(sheet, row)
        if is_footer_row(values) or _is_sum_formula_row(sheet, row, total_column):
            return row
    return None


def _last_filled_row(
    sheet: Worksheet,
    first_data_row: int,
    name_column: int | None,
    field_to_column: dict[str, int],
) -> int:
    last_row = first_data_row - 1
    for row in range(first_data_row, MAX_SCAN_ROWS + 1):
        if _row_has_data(sheet, row, name_column, field_to_column):
            last_row = row
    return max(last_row, first_data_row - 1)


def _count_append_slots(
    sheet: Worksheet,
    first_write_row: int,
    name_column: int | None,
    field_to_column: dict[str, int],
    total_column: int | None,
) -> tuple[int | None, int]:
    footer_row = _find_footer_row(sheet, first_write_row, total_column)
    if footer_row is not None:
        return footer_row, max(0, footer_row - first_write_row)

    slots = 0
    for row in range(first_write_row, MAX_SCAN_ROWS + 1):
        if is_footer_row(_row_values(sheet, row)):
            break
        if _row_has_data(sheet, row, name_column, field_to_column):
            break
        slots += 1
        if slots >= MAX_APPEND_SLOTS_WITHOUT_FOOTER:
            break
    return None, slots


def _detect_data_bounds(
    sheet: Worksheet,
    header_row: int,
    name_column: int | None,
    field_to_column: dict[str, int],
    total_column: int | None,
) -> tuple[int, int, int, int | None, int, int]:
    first_data_row = header_row + 1
    last_filled_row = _last_filled_row(sheet, first_data_row, name_column, field_to_column)
    existing_row_count = max(0, last_filled_row - first_data_row + 1)
    first_write_row = last_filled_row + 1
    footer_row, free_row_slots = _count_append_slots(
        sheet, first_write_row, name_column, field_to_column, total_column
    )
    return first_data_row, last_filled_row, first_write_row, footer_row, free_row_slots, existing_row_count


def _candidate_confidence(field_to_column: dict[str, int]) -> float:
    matched = sum(1 for field in MERGE_WRITABLE_FIELDS if field in field_to_column)
    return matched / len(MERGE_WRITABLE_FIELDS)


def _scan_sheet(sheet: Worksheet) -> list[TableCandidate]:
    candidates: list[TableCandidate] = []
    for row in range(1, MAX_SCAN_ROWS + 1):
        headers = _headers_in_row(sheet, row)
        if _count_header_matches(headers) < MIN_HEADER_MATCHES:
            continue
        field_to_column = map_columns(headers)
        if not mapping_is_usable(field_to_column):
            continue
        name_column = field_to_column.get("name")
        total_column = field_to_column.get("extracted_total")
        (
            first_data_row,
            last_filled_row,
            first_write_row,
            footer_row,
            free_row_slots,
            existing_row_count,
        ) = _detect_data_bounds(sheet, row, name_column, field_to_column, total_column)
        candidates.append(
            TableCandidate(
                sheet_name=sheet.title,
                header_row=row,
                first_data_row=first_data_row,
                last_filled_row=last_filled_row,
                first_write_row=first_write_row,
                footer_row=footer_row,
                free_row_slots=free_row_slots,
                existing_row_count=existing_row_count,
                headers=headers,
                field_to_column=field_to_column,
                confidence=_candidate_confidence(field_to_column),
            )
        )
    return candidates


def build_insert_plan(
    candidate: TableCandidate | None,
    *,
    custom_mapping: dict[str, int] | None = None,
    workbook_warnings: list[str] | None = None,
    rows_to_write: int | None = None,
) -> InsertPlan:
    warnings = list(workbook_warnings or [])
    if candidate is None:
        return InsertPlan(
            sheet_name="",
            header_row=0,
            first_data_row=0,
            first_write_row=0,
            existing_row_count=0,
            style_sample_row=0,
            footer_row=None,
            max_data_rows=0,
            field_to_column={},
            warnings=tuple(warnings + ["Таблица не найдена — будет создан отдельный лист импорта."]),
            use_fallback_sheet=True,
        )

    field_to_column = dict(candidate.field_to_column)
    if custom_mapping:
        field_to_column.update(custom_mapping)

    if not mapping_is_usable(field_to_column):
        warnings.append("Недостаточно сопоставленных колонок — будет создан отдельный лист импорта.")
        return InsertPlan(
            sheet_name=candidate.sheet_name,
            header_row=candidate.header_row,
            first_data_row=candidate.first_data_row,
            first_write_row=candidate.first_write_row,
            existing_row_count=candidate.existing_row_count,
            style_sample_row=_style_sample_row(candidate),
            footer_row=candidate.footer_row,
            max_data_rows=candidate.free_row_slots,
            field_to_column=field_to_column,
            warnings=tuple(warnings),
            use_fallback_sheet=True,
        )

    use_fallback = candidate.confidence < FALLBACK_CONFIDENCE
    if use_fallback:
        warnings.append("Низкая уверенность сопоставления — будет создан отдельный лист импорта.")

    return InsertPlan(
        sheet_name=candidate.sheet_name,
        header_row=candidate.header_row,
        first_data_row=candidate.first_data_row,
        first_write_row=candidate.first_write_row,
        existing_row_count=candidate.existing_row_count,
        style_sample_row=_style_sample_row(candidate),
        footer_row=candidate.footer_row,
        max_data_rows=candidate.free_row_slots,
        field_to_column=field_to_column,
        warnings=tuple(warnings),
        use_fallback_sheet=use_fallback,
    )


def _style_sample_row(candidate: TableCandidate) -> int:
    if candidate.existing_row_count > 0:
        return candidate.last_filled_row
    return candidate.first_data_row


def analyze_workbook(
    workbook_bytes: bytes,
    *,
    preferred_sheet: str | None = None,
    custom_mapping: dict[str, int] | None = None,
    incoming_row_count: int | None = None,
) -> AnalysisResult:
    buffer = io.BytesIO(workbook_bytes)
    try:
        workbook = load_workbook(buffer, read_only=False, data_only=False, keep_vba=True)
    except (BadZipFile, KeyError, ValueError, OSError) as exc:
        raise ValueError("Файл повреждён или не является корректным Excel (.xlsx/.xlsm).") from exc

    all_candidates: list[TableCandidate] = []
    warnings: list[str] = []

    sheets = list(workbook.sheetnames)
    if preferred_sheet and preferred_sheet in workbook.sheetnames:
        sheet_order = [preferred_sheet] + [name for name in sheets if name != preferred_sheet]
    else:
        sheet_order = sheets

    for sheet_name in sheet_order:
        sheet = workbook[sheet_name]
        sheet_candidates = _scan_sheet(sheet)
        all_candidates.extend(sheet_candidates)

    workbook.close()

    all_candidates.sort(key=lambda item: item.confidence, reverse=True)
    best = all_candidates[0] if all_candidates else None
    plan = build_insert_plan(best, custom_mapping=custom_mapping, workbook_warnings=warnings)

    return AnalysisResult(
        sheet_names=tuple(sheets),
        candidates=tuple(all_candidates),
        best=best,
        plan=plan,
        warnings=tuple(dict.fromkeys(warnings)),
    )
