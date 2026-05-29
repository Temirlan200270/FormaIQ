from __future__ import annotations

import re

CELL_REF_RE = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)", re.IGNORECASE)


def translate_formula(formula: str, source_row: int, target_row: int) -> str:
    if not formula or not str(formula).startswith("="):
        return formula

    row_delta = target_row - source_row

    def replace_reference(match: re.Match[str]) -> str:
        col_prefix = match.group(1)
        column = match.group(2)
        row_prefix = match.group(3)
        row_number = int(match.group(4))
        if row_prefix == "$":
            return f"{col_prefix}{column}{row_prefix}{row_number}"
        return f"{col_prefix}{column}{row_prefix}{row_number + row_delta}"

    return CELL_REF_RE.sub(replace_reference, str(formula))
