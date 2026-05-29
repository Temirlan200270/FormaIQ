from __future__ import annotations


class FormaIQError(Exception):
    """Base error with a user-facing message."""

    def __init__(self, user_message: str) -> None:
        self.user_message = user_message
        super().__init__(user_message)


class PoorTextQualityError(FormaIQError):
    """Extracted text is too low quality for reliable LLM parsing."""


class LLMExtractionError(FormaIQError):
    """LLM provider failed; may be retryable."""

    def __init__(self, user_message: str, *, retryable: bool = False) -> None:
        self.retryable = retryable
        super().__init__(user_message)
