import unittest
from unittest.mock import patch

from formaiq.errors import LLMExtractionError
from formaiq.llm import EMPTY_ITEMS_MESSAGE, alternate_provider, extract_with_openai
from formaiq.schemas import InvoiceDocument


class LlmFallbackTests(unittest.TestCase):
    @patch("formaiq.llm.provider_is_configured", return_value=True)
    @patch("formaiq.llm.extract_with_openai")
    @patch("formaiq.llm.extract_with_gemini")
    def test_extract_invoice_uses_backup_provider(
        self,
        mock_gemini: object,
        mock_openai: object,
        _configured: object,
    ) -> None:
        from formaiq.llm import extract_invoice
        from formaiq.schemas import InvoiceItem

        backup_document = InvoiceDocument(
            items=[InvoiceItem(name="Товар", quantity="1", unit_price="10", extracted_total="10")]
        )
        mock_openai.side_effect = LLMExtractionError("OpenAI down", retryable=True)
        mock_gemini.return_value = backup_document

        document, provider_used = extract_invoice("sample text", provider="openai")

        self.assertEqual(provider_used, "gemini")
        self.assertEqual(len(document.items), 1)
        self.assertTrue(any("запасной" in note.lower() for note in document.notes))


class EmptyItemsTests(unittest.TestCase):
    @patch("formaiq.llm.provider_is_configured", return_value=True)
    @patch("formaiq.llm._with_retry")
    @patch("formaiq.llm.OpenAI")
    def test_extract_with_openai_rejects_empty_items(
        self,
        mock_openai: object,
        mock_retry: object,
        _configured: object,
    ) -> None:
        mock_retry.side_effect = lambda operation, label="": operation()
        completion = mock_openai.return_value.chat.completions.parse.return_value
        completion.choices[0].message.parsed = InvoiceDocument(items=[])

        with self.assertRaises(LLMExtractionError) as ctx:
            extract_with_openai("sample")

        self.assertEqual(ctx.exception.user_message, EMPTY_ITEMS_MESSAGE)


class AlternateProviderTests(unittest.TestCase):
    @patch("formaiq.llm.provider_is_configured")
    def test_alternate_provider_returns_other_when_configured(self, mock_configured: object) -> None:
        mock_configured.side_effect = lambda provider: provider in {"openai", "gemini"}
        self.assertEqual(alternate_provider("openai"), "gemini")
        self.assertEqual(alternate_provider("gemini"), "openai")


if __name__ == "__main__":
    unittest.main()
