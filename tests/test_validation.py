import unittest
from decimal import Decimal

from formaiq.schemas import InvoiceDocument, InvoiceItem, ValidationIssue
from formaiq.validation import has_blocking_download_issues, validate_invoice


class ValidationTests(unittest.TestCase):
    def test_empty_document_has_error_issue(self) -> None:
        issues = validate_invoice(InvoiceDocument(items=[]))
        self.assertTrue(any(issue.severity == "error" for issue in issues))

    def test_item_math_mismatch_is_error(self) -> None:
        document = InvoiceDocument(
            items=[
                InvoiceItem(
                    name="Товар",
                    quantity=Decimal("2"),
                    unit_price=Decimal("100"),
                    extracted_total=Decimal("250"),
                )
            ]
        )
        issues = validate_invoice(document)
        self.assertTrue(any(issue.scope == "item" and issue.severity == "error" for issue in issues))

    def test_has_blocking_download_issues_only_for_errors(self) -> None:
        warning_only = [
            ValidationIssue(scope="document", severity="warning", message="warning"),
        ]
        error_issue = [
            ValidationIssue(scope="item", severity="error", message="error", item_index=0),
        ]
        self.assertFalse(has_blocking_download_issues(warning_only))
        self.assertTrue(has_blocking_download_issues(error_issue))


if __name__ == "__main__":
    unittest.main()
