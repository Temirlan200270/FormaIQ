import io
import unittest

import pandas as pd
from openpyxl import load_workbook

from formaiq.export import table_to_excel_dataframe, write_invoice_table_excel


class ExportNumericColumnsTests(unittest.TestCase):
    def test_table_to_excel_dataframe_coerces_numeric_columns(self) -> None:
        df = pd.DataFrame(
            {
                "name": ["Товар"],
                "quantity": ["2"],
                "unit_price": ["19 800,50"],
                "extracted_total": ["39601.00"],
                "source_text": ["фрагмент"],
            }
        )
        result = table_to_excel_dataframe(df)

        self.assertEqual(result.loc[0, "Кол-во"], 2.0)
        self.assertEqual(result.loc[0, "Цена"], 19800.5)
        self.assertEqual(result.loc[0, "Сумма"], 39601.0)
        self.assertTrue(pd.api.types.is_numeric_dtype(result["Кол-во"]))
        self.assertTrue(pd.api.types.is_numeric_dtype(result["Цена"]))
        self.assertTrue(pd.api.types.is_numeric_dtype(result["Сумма"]))

    def test_write_invoice_table_excel_stores_numbers_not_text(self) -> None:
        df = pd.DataFrame(
            {
                "Наименование": ["Товар"],
                "Кол-во": ["1"],
                "Цена": ["100.00"],
                "Сумма": ["100.00"],
                "Фрагмент": [""],
            }
        )
        excel_bytes = write_invoice_table_excel(df)
        workbook = load_workbook(io.BytesIO(excel_bytes), read_only=True, data_only=False)
        sheet = workbook["Данные"]

        self.assertIsInstance(sheet["B2"].value, (int, float))
        self.assertIsInstance(sheet["C2"].value, (int, float))
        self.assertIsInstance(sheet["D2"].value, (int, float))
        workbook.close()


if __name__ == "__main__":
    unittest.main()
