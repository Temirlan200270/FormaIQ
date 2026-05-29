import unittest
from unittest.mock import MagicMock, patch

from pytesseract import TesseractError, TesseractNotFoundError

from formaiq.extraction import (
    TESSERACT_NOT_FOUND_MESSAGE,
    OCR_LANG_FALLBACK_WARNING,
    _ocr_image,
    text_quality,
)


class TextQualityTests(unittest.TestCase):
    def test_text_quality_poor_for_short_text(self) -> None:
        self.assertEqual(text_quality("короткий текст"), "poor")

    def test_text_quality_good_for_invoice_like_text(self) -> None:
        sample = (
            "Счет на оплату №123\n"
            "Наименование Количество Цена Сумма\n"
            "Товар А 2 1000.00 2000.00\n"
            "Итого 2000.00\n"
        )
        self.assertEqual(text_quality(sample), "good")


class OcrLangFallbackTests(unittest.TestCase):
    @patch("formaiq.extraction._image_to_string")
    def test_ocr_image_falls_back_to_rus_eng(self, mock_to_string: MagicMock) -> None:
        mock_to_string.side_effect = [
            TesseractError(1, "language kaz"),
            "распознанный текст с цифрами 12345 и словами счет итого сумма",
        ]
        image = MagicMock()

        text, warning = _ocr_image(image)

        self.assertIn("распознанный", text)
        self.assertEqual(warning, OCR_LANG_FALLBACK_WARNING)
        self.assertEqual(mock_to_string.call_count, 2)
        self.assertEqual(mock_to_string.call_args_list[0].args[1], "rus+eng+kaz")
        self.assertEqual(mock_to_string.call_args_list[1].args[1], "rus+eng")

    @patch("formaiq.extraction._image_to_string")
    def test_ocr_image_does_not_retry_when_tesseract_missing(self, mock_to_string: MagicMock) -> None:
        mock_to_string.side_effect = TesseractNotFoundError()
        image = MagicMock()

        with self.assertRaises(RuntimeError) as ctx:
            _ocr_image(image)

        self.assertEqual(str(ctx.exception), TESSERACT_NOT_FOUND_MESSAGE)
        self.assertEqual(mock_to_string.call_count, 1)


if __name__ == "__main__":
    unittest.main()
