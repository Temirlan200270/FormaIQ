from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TableCandidate:
    sheet_name: str
    header_row: int
    first_data_row: int
    last_filled_row: int
    first_write_row: int
    footer_row: int | None
    free_row_slots: int
    existing_row_count: int
    headers: dict[int, str]
    field_to_column: dict[str, int]
    confidence: float


@dataclass(frozen=True)
class InsertPlan:
    sheet_name: str
    header_row: int
    first_data_row: int
    first_write_row: int
    existing_row_count: int
    style_sample_row: int
    footer_row: int | None
    max_data_rows: int
    field_to_column: dict[str, int]
    warnings: tuple[str, ...] = ()
    use_fallback_sheet: bool = False
    fallback_sheet_name: str = "FormaIQ_импорт"

    def rows_to_write(self, row_count: int) -> int:
        if self.use_fallback_sheet:
            return row_count
        if self.footer_row is None:
            return row_count
        return row_count

    def preview_message(self, row_count: int) -> str:
        if self.use_fallback_sheet:
            return f"Будет создан лист «{self.fallback_sheet_name}» с {row_count} строками."
        rows_to_write = self.rows_to_write(row_count)
        will_insert_rows = (
            self.footer_row is not None and row_count > self.max_data_rows and rows_to_write == row_count
        )
        columns = ", ".join(
            f"{field}→{column}"
            for field, column in sorted(self.field_to_column.items(), key=lambda item: item[1])
        )
        existing_note = ""
        if self.existing_row_count > 0:
            existing_note = (
                f"Сохраним {self.existing_row_count} строк(и) из файла. "
                f"Добавим {rows_to_write} строк(и) счёта с строки {self.first_write_row}. "
            )
        insert_note = " Раздвинем подвал, чтобы все строки влезли." if will_insert_rows else ""
        formula_note = " Формулы и оформление протянем из образцовой строки."
        if self.footer_row is None:
            space_note = f"Подвала нет — допишем строки вниз (до {rows_to_write} из {row_count})."
        else:
            space_note = (
                f"Свободно {self.max_data_rows} строк до подвала (строка {self.footer_row})."
            )
        return (
            f"Лист «{self.sheet_name}»: {existing_note}{space_note} "
            f"Запишем {rows_to_write} из {row_count}. Колонки: {columns}.{insert_note}{formula_note}"
        )


@dataclass(frozen=True)
class AnalysisResult:
    sheet_names: tuple[str, ...]
    candidates: tuple[TableCandidate, ...]
    best: TableCandidate | None
    plan: InsertPlan
    warnings: tuple[str, ...] = field(default_factory=tuple)
