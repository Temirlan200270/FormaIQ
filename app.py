from __future__ import annotations

import base64
import hashlib
import html
import io
import os
import shutil
from decimal import Decimal
from typing import Any

import pandas as pd
import streamlit as st
from dotenv import load_dotenv
from PIL import Image

from formaiq.errors import FormaIQError, PoorTextQualityError
from formaiq.excel_merge import analyze_workbook, build_insert_plan, fill_workbook_copy
from formaiq.excel_merge.mapping import MERGE_WRITABLE_FIELDS
from formaiq.excel_merge.models import InsertPlan, TableCandidate
from formaiq.export import (
    dataframe_to_invoice,
    invoice_to_dataframe,
    reconciliation_excel_bytes,
    reconciliation_to_dataframe,
    write_invoice_table_excel,
)
from formaiq.extraction import extract_text, pdf_page_count, render_pdf_page
from formaiq.llm import configured_providers, extract_invoice, provider_is_configured
from formaiq.reconciliation import reconcile_documents
from formaiq.schemas import ExtractionResult, InvoiceDocument, InvoiceItem, ValidationIssue
from formaiq.secrets import bootstrap_secrets
from formaiq.validation import has_blocking_download_issues, money, validate_invoice


load_dotenv()

st.set_page_config(page_title="FormaIQ", page_icon="FI", layout="wide")
bootstrap_secrets()

st.markdown(
    """
    <style>
    .block-container {padding-top: 2.8rem; padding-bottom: 1.4rem;}
    [data-testid="stMetricValue"] {font-size: 1.25rem;}
    [data-testid="stSidebar"] .stAlert {padding: 0.7rem 0.8rem;}
    [data-testid="stFileUploader"] {
        width: 100%;
    }
    .upload-hero [data-testid="stFileUploaderDropzone"] {
        min-height: min(70vh, 32rem);
        padding: 1.5rem 1rem;
    }
    .upload-compact [data-testid="stFileUploaderDropzone"] {
        min-height: 4.5rem;
        padding: 0.75rem 1rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

PROVIDER_LABELS = {
    "openai": "OpenAI",
    "gemini": "Gemini",
    "regex": "Локальный тестовый парсер",
}

UPLOAD_MAX_BYTES = 15 * 1024 * 1024
UPLOAD_MAX_MB = UPLOAD_MAX_BYTES // (1024 * 1024)
MERGE_TEMPLATE_MAX_BYTES = 15 * 1024 * 1024

INVOICE_UPLOAD_TYPES: list[str] = ["pdf", "png", "jpg", "jpeg", "webp", "tif", "tiff"]
INVOICE_UPLOAD_HELP = (
    f"PDF или изображение (PNG, JPG, WEBP, TIFF). До {UPLOAD_MAX_MB} МБ. "
    "Можно перетащить файл в зону или нажать «Обзор файлов»."
)
MERGE_UPLOAD_HELP = (
    f"Шаблон .xlsx или .xlsm до {UPLOAD_MAX_MB} МБ. Перетащите файл в зону или выберите через обзор."
)


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_preview(file_name: str, file_type: str, data: bytes) -> dict[str, Any]:
    return {"file_name": file_name, "file_type": file_type or "", "data": data}


def image_to_data_url(image: Image.Image) -> str:
    output = io.BytesIO()
    rgb = image.convert("RGB")
    rgb.save(output, format="JPEG", quality=85, optimize=True)
    encoded = base64.b64encode(output.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def document_payment_total(document: InvoiceDocument) -> Decimal | None:
    if document.extracted_total is not None:
        return money(document.extracted_total)
    if not document.items:
        return None
    return money(sum((item.extracted_total for item in document.items), Decimal("0")))


def document_currency(document: InvoiceDocument) -> str | None:
    if document.currency:
        return document.currency
    if document.items and document.items[0].currency:
        return document.items[0].currency
    return None


def render_payment_total_block(document: InvoiceDocument) -> None:
    total = document_payment_total(document)
    if total is None:
        return

    amount_label = format_money(total, document_currency(document))
    st.markdown(
        f"""
        <div style="
            margin: 0.25rem 0 1rem 0;
            padding: 0.9rem 1rem;
            border-radius: 8px;
            border: 1px solid rgba(49, 130, 206, 0.35);
            background: rgba(49, 130, 206, 0.12);
        ">
            <div style="font-size: 0.8rem; letter-spacing: 0.04em; text-transform: uppercase; opacity: 0.75;">
                Итого к оплате
            </div>
            <div style="font-size: 1.35rem; font-weight: 600; line-height: 1.4; margin-top: 0.35rem;">
                {html.escape(amount_label)}
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_money(value: Decimal, currency: str | None = None) -> str:
    value = money(value)
    symbol_map = {"тенге": "₸", "тг": "₸", "kzt": "₸", "rub": "₽", "rur": "₽", "usd": "$", "eur": "€"}
    symbol = symbol_map.get((currency or "").strip().lower(), currency or "₸")
    if value == value.to_integral_value():
        formatted = f"{int(value):,}".replace(",", " ")
    else:
        formatted = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return f"{formatted} {symbol}".strip()


def render_zoomable_image(image: Image.Image, zoom_percent: int, height: int = 760) -> None:
    width = int(900 * zoom_percent / 100)
    data_url = image_to_data_url(image)
    st.html(
        f"""
        <div style="
            height: {height}px;
            overflow: auto;
            border: 1px solid rgba(128, 128, 128, 0.35);
            border-radius: 8px;
            background: #f7f7f7;
            padding: 16px;
        ">
            <img
                src="{data_url}"
                style="width: {width}px; max-width: none; display: block; margin: 0 auto;"
            />
        </div>
        """
    )


def render_invoice_idle_hint() -> None:
    st.markdown(
        """
        <div style="margin-top: 1.5rem; max-width: 52rem; opacity: 0.85; line-height: 1.6;">
            <p>
                FormaIQ извлечёт табличную часть, покажет оригинал на вкладке «Оригинал»
                и проверит математику каждой строки. Перетащите файл в зону выше или нажмите «Обзор файлов».
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def ensure_upload_size(data: bytes, *, label: str = "файла") -> None:
    if len(data) > UPLOAD_MAX_BYTES:
        limit_mb = UPLOAD_MAX_BYTES // (1024 * 1024)
        raise ValueError(f"Размер {label} превышает лимит {limit_mb} МБ.")


def process_file(file_name: str, file_type: str, data: bytes, provider: str) -> ExtractionResult:
    ensure_upload_size(data)
    extracted = extract_text(file_name, data)
    processing_notes: list[str] = []

    if extracted.ocr_lang_warning:
        processing_notes.append(extracted.ocr_lang_warning)

    if extracted.quality == "poor" and provider != "regex":
        raise PoorTextQualityError(
            "Текст документа слишком слабый для надёжного распознавания. "
            "Загрузите скан с большим разрешением, проверьте OCR/Tesseract или выберите другой файл."
        )
    if extracted.quality == "weak":
        processing_notes.append("Низкое качество текста — проверьте строки счёта вручную.")

    document, provider_used = extract_invoice(extracted.text, provider=provider)

    issues = validate_invoice(document)
    for note in document.notes:
        lowered = note.lower()
        if "запасной провайдер" in lowered or "fallback" in lowered:
            processing_notes.append(note)

    return ExtractionResult(
        file_name=file_name,
        extraction_method=extracted.method,
        text_quality=extracted.quality,
        llm_provider=provider_used,
        document=document,
        issues=issues,
        processing_notes=processing_notes,
    )


def format_user_error(exc: Exception) -> str:
    if isinstance(exc, FormaIQError):
        return exc.user_message
    if isinstance(exc, ValueError):
        return str(exc)
    return f"Не удалось обработать файл: {exc}"


def selected_provider() -> str:
    real_configured = [provider for provider in ["openai", "gemini"] if provider_is_configured(provider)]
    options = real_configured or ["regex"]
    default = real_configured[0] if real_configured else "regex"
    if default not in options:
        default = options[0]
    provider = st.radio(
        "Провайдер извлечения",
        options,
        index=options.index(default),
        format_func=lambda value: PROVIDER_LABELS[value],
    )

    if provider == "openai" and not provider_is_configured("openai"):
        st.warning("OPENAI_API_KEY не задан.")
    if provider == "gemini" and not provider_is_configured("gemini"):
        st.warning("GEMINI_API_KEY не задан.")
    if provider == "regex":
        st.info("Тестовый парсер нужен только для проверки интерфейса.")

    return provider


def render_document_preview(preview: dict[str, Any] | None) -> None:
    st.subheader("Оригинал документа")
    if not preview:
        st.info("Загрузите документ в зоне выше на главном экране.")
        return

    data = preview["data"]
    file_name = preview["file_name"]
    file_type = preview["file_type"]
    suffix = file_name.lower().rsplit(".", 1)[-1]

    if file_type == "application/pdf" or suffix == "pdf":
        try:
            pages = max(pdf_page_count(data), 1)
            if pages > 1:
                controls = st.columns([1.1, 1, 2.4])
                page_number = controls[0].number_input(
                    "Страница",
                    min_value=1,
                    max_value=pages,
                    value=1,
                    step=1,
                )
                zoom_area = controls[1]
            else:
                page_number = 1
                st.caption("Одностраничный документ")
                zoom_area = st

            zoom_percent = zoom_area.radio(
                "Масштаб",
                options=[75, 100, 125, 150],
                index=1,
                format_func=lambda value: f"{value}%",
                horizontal=True,
            )
            image = render_pdf_page(data, page_index=int(page_number) - 1, resolution=180)
            render_zoomable_image(image, int(zoom_percent))
            if pages > 1:
                st.caption(f"Страница {page_number} из {pages}. Извлечение текста ограничено первыми 5 страницами.")
        except Exception as exc:
            st.warning(f"Не удалось показать PDF: {exc}")
        return

    if file_type.startswith("image/") or suffix in {"png", "jpg", "jpeg", "webp", "tif", "tiff"}:
        zoom_percent = st.radio(
            "Масштаб",
            options=[75, 100, 125, 150],
            index=1,
            format_func=lambda value: f"{value}%",
            horizontal=True,
        )
        image = Image.open(io.BytesIO(data)).convert("RGB")
        render_zoomable_image(image, int(zoom_percent))
        return

    st.warning("Предпросмотр для этого типа файла недоступен.")


def editor_table_state_key() -> str:
    return f"invoice_table_df_{st.session_state.get('invoice_processing_key', 'default')}"


def clear_editor_table_state() -> None:
    prefix = "invoice_table_df_"
    for key in list(st.session_state.keys()):
        if key.startswith(prefix):
            del st.session_state[key]


def prepare_editor_dataframe(result: ExtractionResult) -> pd.DataFrame:
    base_df = invoice_to_dataframe(result.document, result.issues)
    editor_df = base_df.drop(columns=["calculated_total", "currency"], errors="ignore")
    if "quantity" in editor_df.columns:
        editor_df["quantity"] = pd.to_numeric(editor_df["quantity"], errors="coerce").fillna(0)
    return editor_df


def apply_smart_row_totals(baseline_df: pd.DataFrame, edited_df: pd.DataFrame) -> pd.DataFrame:
    result = edited_df.copy()
    for idx in range(min(len(baseline_df), len(result))):
        old_row = baseline_df.iloc[idx]
        new_row = result.iloc[idx]
        qty_changed = new_row.get("quantity") != old_row.get("quantity")
        price_changed = str(new_row.get("unit_price", "")).strip() != str(old_row.get("unit_price", "")).strip()
        sum_unchanged = str(new_row.get("extracted_total", "")).strip() == str(old_row.get("extracted_total", "")).strip()
        if (qty_changed or price_changed) and sum_unchanged:
            try:
                quantity = Decimal(str(new_row["quantity"]))
                unit_price = InvoiceItem.parse_decimal(new_row["unit_price"])
                result.at[idx, "extracted_total"] = str(money(quantity * unit_price))
            except Exception:
                pass
    return result


def editor_dataframe_from_document(document, issues: list) -> pd.DataFrame:
    editor_df = invoice_to_dataframe(document, issues).drop(columns=["calculated_total", "currency"], errors="ignore")
    if "quantity" in editor_df.columns:
        editor_df["quantity"] = pd.to_numeric(editor_df["quantity"], errors="coerce").fillna(0)
    return editor_df


def normalize_editor_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df.copy()
    normalized = df.copy()
    if "quantity" in normalized.columns:
        normalized["quantity"] = pd.to_numeric(normalized["quantity"], errors="coerce").fillna(0)
    for column in ("status", "name", "unit_price", "extracted_total", "source_text"):
        if column in normalized.columns:
            normalized[column] = normalized[column].fillna("").astype(str)
    return normalized


MERGE_FIELD_LABELS: dict[str, str] = {
    "name": "Наименование",
    "quantity": "Кол-во",
    "unit_price": "Цена",
    "extracted_total": "Сумма",
    "source_text": "Фрагмент",
}


def clear_merge_cache() -> None:
    for key in ("last_merge_state_key", "merged_file_bytes", "merged_file_warnings"):
        st.session_state.pop(key, None)


def clear_merge_target_state() -> None:
    for key in ("merge_target_key", "merge_target_bytes", "merge_target_name", "merge_analysis"):
        st.session_state.pop(key, None)
    clear_merge_cache()


def merge_plan_fingerprint(plan: InsertPlan) -> str:
    mapping = ",".join(f"{field}:{column}" for field, column in sorted(plan.field_to_column.items()))
    return (
        f"{plan.sheet_name}|{plan.first_write_row}|{plan.footer_row}|"
        f"{plan.use_fallback_sheet}|{plan.max_data_rows}|{mapping}"
    )


def render_mapping_controls(candidate: TableCandidate, key_prefix: str) -> dict[str, int]:
    sorted_columns = sorted(candidate.headers.keys())
    column_options = [0, *sorted_columns]
    labels = ["— не заполнять —"] + [f"{candidate.headers[column]} (кол. {column})" for column in sorted_columns]
    custom_mapping: dict[str, int] = {}

    cols = st.columns(2)
    for index, field in enumerate(MERGE_WRITABLE_FIELDS):
        target = cols[index % 2]
        default_column = candidate.field_to_column.get(field, 0)
        default_index = column_options.index(default_column) if default_column in column_options else 0
        with target:
            label_index = st.selectbox(
                MERGE_FIELD_LABELS.get(field, field),
                range(len(labels)),
                index=default_index,
                format_func=lambda option_index, lbls=labels: lbls[option_index],
                key=f"{key_prefix}_map_{field}",
            )
        selected_column = column_options[label_index]
        if selected_column != 0:
            custom_mapping[field] = selected_column
    return custom_mapping


def render_excel_merge_section(
    export_df: pd.DataFrame,
    source_file_name: str,
    edited_issues: list[ValidationIssue] | None = None,
) -> None:
    st.subheader("Заполнить ваш Excel")
    st.caption(
        "Загрузите существующий файл. FormaIQ сохранит строки, которые уже есть в таблице, "
        "и добавит распознанные строки счёта ниже — в свободные ячейки до подвала «Итого». "
        "Исходник на диске не меняется."
    )

    target = st.file_uploader(
        "Перетащите Excel-шаблон сюда или нажмите «Обзор файлов»",
        type=["xlsx", "xlsm"],
        key="merge_target_upload",
        max_upload_size=UPLOAD_MAX_MB,
        help=MERGE_UPLOAD_HELP,
    )
    if not target:
        return

    if target.name.lower().endswith(".xlsm"):
        st.warning(
            "Файлы с макросами (.xlsm) поддерживаются в тестовом режиме. "
            "Сохраните резервную копию перед использованием."
        )

    target_bytes = target.getvalue()
    if len(target_bytes) > MERGE_TEMPLATE_MAX_BYTES:
        st.error("Размер файла шаблона превышает лимит 15 МБ.")
        return

    target_key = file_hash(target_bytes)
    if st.session_state.get("merge_target_key") != target_key:
        st.session_state.merge_target_key = target_key
        st.session_state.merge_target_bytes = target_bytes
        st.session_state.merge_target_name = target.name
        try:
            st.session_state.merge_analysis = analyze_workbook(
                target_bytes,
                incoming_row_count=len(export_df),
            )
        except ValueError as exc:
            st.error(str(exc))
            return

    analysis = st.session_state.get("merge_analysis")
    target_bytes = st.session_state.get("merge_target_bytes")
    target_name = st.session_state.get("merge_target_name", "document.xlsx")
    if not analysis or not target_bytes:
        return

    if not analysis.candidates:
        st.warning("В файле не найдена таблица с узнаваемыми заголовками. Будет создан лист FormaIQ_импорт.")
        plan = analysis.plan
    else:
        candidate_labels = [
            f"{candidate.sheet_name} — строка {candidate.header_row} (уверенность {candidate.confidence:.0%})"
            for candidate in analysis.candidates
        ]
        selected_index = st.selectbox(
            "Найденная таблица",
            range(len(analysis.candidates)),
            format_func=lambda index: candidate_labels[index],
            key="merge_candidate_select",
        )
        candidate = analysis.candidates[selected_index]
        custom_mapping = render_mapping_controls(candidate, key_prefix=f"c{selected_index}")
        force_fallback = st.checkbox(
            "Создать отдельный лист импорта (не менять существующую таблицу)",
            value=False,
            key="merge_force_fallback",
        )
        plan = build_insert_plan(
            candidate,
            custom_mapping=custom_mapping,
            workbook_warnings=list(analysis.warnings),
        )
        if force_fallback:
            plan = InsertPlan(
                sheet_name=plan.sheet_name,
                header_row=plan.header_row,
                first_data_row=plan.first_data_row,
                first_write_row=plan.first_write_row,
                existing_row_count=plan.existing_row_count,
                style_sample_row=plan.style_sample_row,
                footer_row=plan.footer_row,
                max_data_rows=plan.max_data_rows,
                field_to_column=plan.field_to_column,
                warnings=plan.warnings,
                use_fallback_sheet=True,
                fallback_sheet_name=plan.fallback_sheet_name,
            )

    row_count = len(export_df)
    st.info(plan.preview_message(row_count))
    if (
        not plan.use_fallback_sheet
        and plan.footer_row is not None
        and row_count > plan.max_data_rows
    ):
        st.info(
            f"В счёте {row_count} строк, до подвала свободно {plan.max_data_rows}. "
            "Перед записью раздвинем подвал — все строки попадут в таблицу."
        )
    st.caption(
        "Формулы пересчитаются, когда вы откроете скачанный файл в Microsoft Excel. "
        "Для загрузки в 1С или другие системы сначала откройте файл в Excel и нажмите «Сохранить», "
        "чтобы зафиксировать вычисленные значения."
    )
    if plan.warnings:
        with st.expander("Предупреждения", expanded=False):
            for warning in plan.warnings:
                st.write(f"• {warning}")

    stem = target_name.rsplit(".", 1)[0]
    export_table = export_df.drop(columns=["status"], errors="ignore")
    table_hash = hashlib.sha256(export_table.to_json().encode()).hexdigest()
    merge_state_key = f"{target_key}_{table_hash}_{merge_plan_fingerprint(plan)}"
    filled_bytes: bytes | None = None
    runtime_warnings: list[str] = []

    if st.session_state.get("last_merge_state_key") != merge_state_key:
        with st.spinner("Интегрирую данные в ваш шаблон..."):
            try:
                filled_bytes, runtime_warnings = fill_workbook_copy(
                    target_bytes,
                    export_table,
                    plan,
                )
                st.session_state.last_merge_state_key = merge_state_key
                st.session_state.merged_file_bytes = filled_bytes
                st.session_state.merged_file_warnings = runtime_warnings
            except ValueError as exc:
                st.error(str(exc))
                return
    else:
        filled_bytes = st.session_state.get("merged_file_bytes")
        runtime_warnings = st.session_state.get("merged_file_warnings", [])
        if not filled_bytes:
            with st.spinner("Интегрирую данные в ваш шаблон..."):
                try:
                    filled_bytes, runtime_warnings = fill_workbook_copy(
                        target_bytes,
                        export_table,
                        plan,
                    )
                    st.session_state.last_merge_state_key = merge_state_key
                    st.session_state.merged_file_bytes = filled_bytes
                    st.session_state.merged_file_warnings = runtime_warnings
                except ValueError as exc:
                    st.error(str(exc))
                    return

    if runtime_warnings:
        with st.expander("Результат записи", expanded=False):
            for warning in runtime_warnings:
                st.write(f"• {warning}")

    merge_download_blocked = bool(edited_issues and has_blocking_download_issues(edited_issues))
    if merge_download_blocked:
        st.warning("Исправьте ошибки математики строк перед заполнением шаблона Excel.")

    if filled_bytes:
        st.download_button(
            "Скачать заполненный файл",
            data=filled_bytes,
            file_name=f"{stem}_заполнен.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
            key="merge_download_filled",
            disabled=merge_download_blocked,
        )


def render_processing_notes(notes: list[str]) -> None:
    if not notes:
        return
    with st.expander("Замечания обработки", expanded=False):
        for note in notes:
            st.caption(f"• {note}")


def render_validation_summary(edited_document, edited_issues) -> None:
    rows_count = len(edited_document.items)
    total = sum((item.extracted_total for item in edited_document.items), Decimal("0"))
    currency = edited_document.currency or (edited_document.items[0].currency if edited_document.items else "")

    col1, col2, col3 = st.columns(3)
    col1.metric("Строк", str(rows_count))
    col2.metric("Сумма строк", format_money(total, currency))
    col3.metric("Проблем математики", str(len(edited_issues)))

    if edited_issues:
        st.error(f"Нужно проверить строк: {len(edited_issues)}")
        with st.expander("Что проверить", expanded=True):
            for issue in edited_issues:
                row = "" if issue.item_index is None else f"Строка {issue.item_index + 1}: "
                st.write(f"{row}{issue.message}")
    else:
        st.success("Математика строк сходится.")


def render_result_editor(result: ExtractionResult, preview: dict[str, Any] | None) -> None:
    tab_data, tab_original = st.tabs(["Данные", "Оригинал"])

    with tab_data:
        st.subheader("Извлеченные данные")

        table_state_key = editor_table_state_key()
        if table_state_key not in st.session_state:
            st.session_state[table_state_key] = prepare_editor_dataframe(result)

        editor_df = st.session_state[table_state_key]

        edited_df = st.data_editor(
            editor_df,
            num_rows="dynamic",
            use_container_width=True,
            hide_index=True,
            height=400,
            key="invoice_data_editor",
            disabled=["status", "source_text"],
            column_config={
                "status": st.column_config.TextColumn("Статус", width="small"),
                "name": st.column_config.TextColumn("Наименование", required=True, width="large"),
                "quantity": st.column_config.NumberColumn("Кол-во", min_value=0, width="small"),
                "unit_price": st.column_config.TextColumn("Цена", width="small"),
                "extracted_total": st.column_config.TextColumn("Сумма", width="small"),
                "source_text": st.column_config.TextColumn("Фрагмент", width="medium"),
            },
        )

        recalculated_df = apply_smart_row_totals(editor_df, edited_df)
        edited_document = dataframe_to_invoice(recalculated_df.drop(columns=["status"], errors="ignore"), result.document)
        edited_issues = validate_invoice(edited_document)
        display_df = editor_dataframe_from_document(edited_document, edited_issues)

        needs_refresh = not normalize_editor_frame(recalculated_df).equals(
            normalize_editor_frame(edited_df)
        ) or not normalize_editor_frame(display_df).equals(normalize_editor_frame(edited_df))
        st.session_state[table_state_key] = display_df
        if needs_refresh:
            st.rerun()

        render_payment_total_block(edited_document)
        render_validation_summary(edited_document, edited_issues)
        render_processing_notes(result.processing_notes)

        if edited_issues:
            st.caption("💡 Для сверки расхождений откройте вкладку 'Оригинал'.")

        st.divider()

        download_blocked = has_blocking_download_issues(edited_issues)
        if display_df.empty or not edited_document.items:
            st.warning("Таблица пуста. Добавьте хотя бы одну строку для скачивания.")
        elif download_blocked:
            st.warning("Исправьте ошибки математики строк перед скачиванием Excel.")
        else:
            download_col, _spacer = st.columns([1, 1])
            with download_col:
                st.download_button(
                    "Скачать новый Excel",
                    data=write_invoice_table_excel(
                        display_df,
                        {issue.item_index for issue in edited_issues if issue.item_index is not None},
                    ),
                    file_name=f"formaiq_invoice_{result.llm_provider}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                )
            render_excel_merge_section(
                display_df,
                result.file_name,
                edited_issues,
            )

    with tab_original:
        render_document_preview(preview)


def render_service_health() -> None:
    openai_status = "настроен" if provider_is_configured("openai") else "нет ключа"
    gemini_status = "настроен" if provider_is_configured("gemini") else "нет ключа"
    tesseract_status = "доступен" if shutil.which("tesseract") or os.getenv("TESSERACT_CMD") else "не найден"
    st.caption(f"OpenAI: {openai_status} · Gemini: {gemini_status} · OCR: {tesseract_status}")


def render_technical_log(result: ExtractionResult | None) -> None:
    with st.expander("Технический лог", expanded=False):
        if not result:
            st.caption("Появится после обработки файла.")
            return
        st.write(f"Файл: {result.file_name}")
        st.write(f"Провайдер: {PROVIDER_LABELS.get(result.llm_provider, result.llm_provider)}")
        st.write(f"Извлечение: {result.extraction_method}")
        st.write(f"Качество текста: {result.text_quality}")
        st.write(f"Проблем математики: {len(result.issues)}")
        if result.document.notes:
            st.write("Заметки модели (из документа):")
            for note in result.document.notes:
                st.write(f"• {note}")
        if result.processing_notes:
            st.write("Служебные замечания:")
            for note in result.processing_notes:
                st.write(f"• {note}")


def render_invoice_rerun_controls(provider: str) -> bool:
    provider_label = PROVIDER_LABELS.get(provider, provider)
    force = st.button(
        f"Распознать заново ({provider_label})",
        use_container_width=False,
        key="invoice_rerun_button",
    )
    last_provider = st.session_state.get("invoice_last_provider")
    if last_provider and last_provider != provider:
        st.caption(
            f"Провайдер изменён на {provider_label}. Нажмите «Распознать заново», "
            "чтобы перечитать документ с новой моделью."
        )
    st.session_state.invoice_last_provider = provider
    return force


def run_invoice_flow(provider: str) -> None:
    force = bool(st.session_state.pop("invoice_force_rerun", False))
    preview = st.session_state.get("invoice_preview")
    cached_result: ExtractionResult | None = st.session_state.get("invoice_result")

    if cached_result:
        st.markdown('<div class="upload-compact">', unsafe_allow_html=True)
    else:
        st.markdown('<div class="upload-hero">', unsafe_allow_html=True)

    uploaded = st.file_uploader(
        "Перетащите PDF или изображение счёта сюда или нажмите «Обзор файлов»",
        type=INVOICE_UPLOAD_TYPES,
        key="main_invoice_uploader",
        max_upload_size=UPLOAD_MAX_MB,
        help=INVOICE_UPLOAD_HELP,
        label_visibility="visible",
    )
    st.markdown("</div>", unsafe_allow_html=True)

    if cached_result:
        force = render_invoice_rerun_controls(provider) or force
    elif not uploaded:
        render_invoice_idle_hint()
        return

    if uploaded is None:
        if force and preview:
            file_name = str(preview["file_name"])
            file_type = str(preview.get("file_type") or "")
            data = preview["data"]
        elif force:
            st.warning("Сначала загрузите счёт в зону выше или повторите после успешного распознавания.")
            render_result_editor(cached_result, preview)
            return
        else:
            render_result_editor(cached_result, preview)
            return
    else:
        file_name = uploaded.name
        file_type = uploaded.type or ""
        data = uploaded.getvalue()

    try:
        ensure_upload_size(data, label="счёта")
    except ValueError as exc:
        st.error(str(exc))
        if cached_result:
            render_result_editor(cached_result, preview)
        return

    current_key = f"{file_hash(data)}:{provider}"

    if force or st.session_state.get("invoice_processing_key") != current_key:
        with st.spinner("Читаю документ и извлекаю данные..."):
            try:
                clear_editor_table_state()
                clear_merge_target_state()
                st.session_state.invoice_preview = build_preview(file_name, file_type, data)
                st.session_state.invoice_result = process_file(file_name, file_type, data, provider)
                st.session_state.invoice_processing_key = current_key
                st.session_state.invoice_last_provider = provider
            except Exception as exc:
                st.error(format_user_error(exc))
                if cached_result:
                    render_result_editor(cached_result, preview)
                return

    result: ExtractionResult | None = st.session_state.get("invoice_result")
    if result:
        render_result_editor(result, st.session_state.get("invoice_preview"))


def render_reconciliation_tab(provider: str) -> None:
    st.subheader("Сверка отчетов")
    col1, col2 = st.columns(2)
    report_help = f"До {UPLOAD_MAX_MB} МБ. Перетащите файл или выберите через обзор."
    first = col1.file_uploader(
        "Первый отчёт — перетащите или обзор",
        type=INVOICE_UPLOAD_TYPES,
        key="first_report",
        max_upload_size=UPLOAD_MAX_MB,
        help=report_help,
    )
    second = col2.file_uploader(
        "Второй отчёт — перетащите или обзор",
        type=INVOICE_UPLOAD_TYPES,
        key="second_report",
        max_upload_size=UPLOAD_MAX_MB,
        help=report_help,
    )

    tolerance = st.number_input("Допустимое расхождение", min_value=0.0, value=0.01, step=0.01, format="%.2f")

    if not (first and second):
        return

    try:
        ensure_upload_size(first.getvalue(), label="первого отчёта")
        ensure_upload_size(second.getvalue(), label="второго отчёта")
    except ValueError as exc:
        st.error(str(exc))
        return

    reconciliation_key = (
        f"{file_hash(first.getvalue())}:{file_hash(second.getvalue())}:{provider}:{tolerance}"
    )
    cached_key = st.session_state.get("reconciliation_key")
    cache_hit = cached_key == reconciliation_key and st.session_state.get("reconciliation")

    if st.button("Сверить документы", type="primary", use_container_width=True):
        if cache_hit:
            st.info("Результаты сверки актуальны — повторный запрос к API не выполнялся.")
        else:
            with st.spinner("Извлекаю оба документа и сравниваю строки..."):
                try:
                    first_result = process_file(first.name, first.type or "", first.getvalue(), provider)
                    second_result = process_file(second.name, second.type or "", second.getvalue(), provider)
                    rows = reconcile_documents(
                        first_result.document,
                        second_result.document,
                        tolerance=Decimal(str(tolerance)),
                    )
                    st.session_state.reconciliation = rows
                    st.session_state.reconciliation_key = reconciliation_key
                except Exception as exc:
                    st.error(format_user_error(exc))
                    return

    rows = st.session_state.get("reconciliation") if cache_hit or cached_key == reconciliation_key else None
    if not rows:
        return

    df = reconciliation_to_dataframe(rows)
    mismatches = len([row for row in rows if row.status != "match"])
    col1, col2, col3 = st.columns(3)
    col1.metric("Строк", str(len(rows)))
    col2.metric("Совпало", str(len(rows) - mismatches))
    col3.metric("Расхождений", str(mismatches))

    st.dataframe(df, use_container_width=True, hide_index=True)
    st.download_button(
        "Скачать сверку в Excel",
        data=reconciliation_excel_bytes(rows),
        file_name=f"formaiq_reconciliation_{provider}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )


with st.sidebar:
    st.title("FormaIQ")
    mode = st.radio("Режим", ["Сканер счета", "Сверка отчетов"], label_visibility="collapsed")
    st.divider()
    provider = selected_provider()
    st.divider()

    st.divider()
    render_service_health()
    st.divider()
    render_technical_log(st.session_state.get("invoice_result"))
    st.caption("Для сравнения OpenAI и Gemini задайте оба ключа в Secrets или `.env`.")
    st.caption("Безопасность: файлы обрабатываются в памяти сервера и не сохраняются в постоянное хранилище.")


if mode == "Сканер счета":
    run_invoice_flow(provider)
else:
    render_reconciliation_tab(provider)
