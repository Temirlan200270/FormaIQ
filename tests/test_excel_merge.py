from __future__ import annotations

import io
import unittest
from decimal import Decimal

import pandas as pd
from openpyxl import Workbook, load_workbook

from formaiq.excel_merge import analyze_workbook, build_insert_plan, fill_workbook_copy
from formaiq.excel_merge.formulas import translate_formula
from formaiq.excel_merge.mapping import map_columns, mapping_is_usable


def build_fixture_workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Заказ"

    sheet["A1"] = "Наименование"
    sheet["B1"] = "Кол-во"
    sheet["C1"] = "Цена"
    sheet["D1"] = "Сумма"
    sheet["A2"] = "Старый товар 1"
    sheet["B2"] = 1
    sheet["C2"] = 100
    sheet["D2"] = 100
    sheet["A3"] = "Старый товар 2"
    sheet["B3"] = 2
    sheet["C3"] = 200
    sheet["D3"] = 400
    sheet["A6"] = "Итого"
    sheet["D6"] = "=SUM(D2:D5)"

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_template_with_empty_slots() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Заказ"
    sheet["A1"] = "Наименование"
    sheet["B1"] = "Кол-во"
    sheet["C1"] = "Цена"
    sheet["D1"] = "Сумма"
    sheet["A5"] = "Итого"
    sheet["D5"] = "=SUM(D2:D4)"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def build_existing_row_template() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Данные"
    sheet["A1"] = "Наименование"
    sheet["B1"] = "Кол-во"
    sheet["C1"] = "Цена"
    sheet["D1"] = "Сумма"
    sheet["E1"] = "Фрагмент"
    sheet["A2"] = "Клык"
    sheet["B2"] = 3
    sheet["C2"] = 1500
    sheet["D2"] = "=B2*C2"
    sheet["E2"] = "Клык в кол. 3 4500 ТГ"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


class ExcelMergeTests(unittest.TestCase):
    def test_translate_formula_shifts_row(self) -> None:
        self.assertEqual(translate_formula("=B2*C2", 2, 5), "=B5*C5")

    def test_translate_formula_keeps_absolute_row(self) -> None:
        self.assertEqual(translate_formula("=B2*C2*$H$1", 2, 5), "=B5*C5*$H$1")

    def test_translate_formula_keeps_mixed_absolute_row(self) -> None:
        self.assertEqual(translate_formula("=B$2*C$2", 2, 5), "=B$2*C$2")

    def test_map_columns_detects_russian_headers(self) -> None:
        headers = {1: "Наименование", 2: "Кол-во", 3: "Цена", 4: "Сумма"}
        mapping = map_columns(headers)
        self.assertTrue(mapping_is_usable(mapping))

    def test_detects_empty_slots_before_footer(self) -> None:
        analysis = analyze_workbook(build_template_with_empty_slots())
        assert analysis.best is not None
        self.assertEqual(analysis.best.first_write_row, 2)
        self.assertEqual(analysis.best.free_row_slots, 3)

    def test_append_preserves_existing_row_and_fills_formulas(self) -> None:
        fixture = build_existing_row_template()
        analysis = analyze_workbook(fixture, incoming_row_count=2)
        assert analysis.best is not None
        self.assertIsNone(analysis.best.footer_row)

        table = pd.DataFrame(
            [
                {"name": "Баранец зеленый", "quantity": 22, "unit_price": "900", "extracted_total": "19800"},
                {"name": "Черемуха ветка", "quantity": 44, "unit_price": "900", "extracted_total": "39600"},
            ]
        )
        filled_bytes, _warnings = fill_workbook_copy(fixture, table, analysis.plan)
        workbook = load_workbook(io.BytesIO(filled_bytes), data_only=False)
        sheet = workbook["Данные"]
        self.assertEqual(sheet["A2"].value, "Клык")
        self.assertEqual(sheet["D2"].value, "=B2*C2")
        self.assertEqual(sheet["A3"].value, "Баранец зеленый")
        self.assertEqual(sheet["B3"].value, 22)
        self.assertEqual(sheet["D3"].value, "=B3*C3")
        self.assertEqual(sheet["D4"].value, "=B4*C4")
        workbook.close()

    def test_fill_preserves_total_formula(self) -> None:
        fixture = build_fixture_workbook()
        analysis = analyze_workbook(fixture)
        table = pd.DataFrame(
            [
                {"name": "Баранец зеленый", "quantity": 22, "unit_price": "900", "extracted_total": "19800"},
                {"name": "Черемуха ветка", "quantity": 44, "unit_price": "900", "extracted_total": "39600"},
            ]
        )
        filled_bytes, _warnings = fill_workbook_copy(fixture, table, analysis.plan)
        workbook = load_workbook(io.BytesIO(filled_bytes), data_only=False)
        sheet = workbook["Заказ"]
        self.assertEqual(sheet["A2"].value, "Старый товар 1")
        self.assertEqual(sheet["A4"].value, "Баранец зеленый")
        self.assertEqual(sheet["D6"].value, "=SUM(D2:D5)")
        workbook.close()

    def test_insert_rows_when_footer_blocks(self) -> None:
        fixture = build_template_with_empty_slots()
        analysis = analyze_workbook(fixture, incoming_row_count=6)
        table = pd.DataFrame(
            [{"name": f"Товар {index}", "quantity": 1, "unit_price": "10", "extracted_total": "10"} for index in range(6)]
        )
        filled_bytes, warnings = fill_workbook_copy(fixture, table, analysis.plan)
        workbook = load_workbook(io.BytesIO(filled_bytes), data_only=False)
        sheet = workbook["Заказ"]
        self.assertEqual(sheet["A2"].value, "Товар 0")
        self.assertEqual(sheet["A7"].value, "Товар 5")
        self.assertTrue(any("Раздвинули подвал" in warning for warning in warnings))
        self.assertTrue(any("SUM" in warning for warning in warnings))
        workbook.close()

    def test_analyze_workbook_rejects_corrupt_file(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            analyze_workbook(b"not-an-xlsx-file")
        self.assertIn("повреждён", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
