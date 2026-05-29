from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any


SECRET_KEYS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENAI_MODEL",
    "GEMINI_MODEL",
    "TESSERACT_CMD",
)


def bootstrap_secrets(secrets: Mapping[str, Any] | None = None) -> None:
    """Copy Streamlit Cloud secrets into os.environ when keys are not already set."""
    if secrets is None:
        try:
            import streamlit as st

            secrets = st.secrets
        except Exception:
            return

    for key in SECRET_KEYS:
        if key in os.environ and os.environ[key]:
            continue
        if key not in secrets:
            continue
        value = secrets[key]
        if value is None:
            continue
        text = str(value).strip()
        if text:
            os.environ[key] = text
