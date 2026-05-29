from __future__ import annotations

from copy import copy

from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet

from .formulas import translate_formula


def get_safe_cell(sheet: Worksheet, row: int, column: int) -> Cell:
    for merged_range in sheet.merged_cells.ranges:
        if (
            merged_range.min_row <= row <= merged_range.max_row
            and merged_range.min_col <= column <= merged_range.max_col
        ):
            return sheet.cell(merged_range.min_row, merged_range.min_col)
    return sheet.cell(row, column)


def is_formula_cell(cell: Cell) -> bool:
    if cell.data_type == "f":
        return True
    value = cell.value
    return isinstance(value, str) and value.startswith("=")


def copy_cell_style(source: Cell, target: Cell) -> None:
    if not source.has_style:
        return
    target.font = copy(source.font)
    target.border = copy(source.border)
    target.fill = copy(source.fill)
    target.number_format = source.number_format
    target.protection = copy(source.protection)
    target.alignment = copy(source.alignment)


def write_cell_from_template(
    sheet: Worksheet,
    *,
    target_row: int,
    column: int,
    template_row: int,
    value: object,
    allow_formula_fill: bool = True,
) -> bool:
    template_cell = get_safe_cell(sheet, template_row, column)
    target_cell = get_safe_cell(sheet, target_row, column)

    if allow_formula_fill and is_formula_cell(template_cell):
        formula_text = template_cell.value
        if isinstance(formula_text, str):
            target_cell.value = translate_formula(formula_text, template_row, target_row)
            copy_cell_style(template_cell, target_cell)
            return True

    target_cell.value = value
    copy_cell_style(template_cell, target_cell)
    return True
