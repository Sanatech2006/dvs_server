"""Shared Excel template generation and parsing utilities using openpyxl."""
from __future__ import annotations

import io
import re
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


class ExcelParseError(Exception):
    """Raised when an uploaded Excel file cannot be parsed or lacks required headers."""


def _normalize_header(raw: Any) -> str:
    if raw is None:
        return ''
    text = str(raw).strip().lower()
    text = re.sub(r'[\s\-]+', '_', text)
    text = re.sub(r'[^a-z0-9_]', '', text)
    return text


def normalize_cell_str(value: Any) -> str:
    """Convert an Excel cell value to a clean string without float '.0' artifacts."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    return str(value).strip()


def build_excel_template(
    sheet_title: str,
    columns: list[dict[str, Any]],
) -> bytes:
    """
    Generate a styled .xlsx template workbook.

    Each entry in `columns` should be a dict with:
      - name: exact database field header (e.g. 'staff_id')
      - required: bool
      - description: human-readable validation note
      - example: sample format hint shown ONLY in the Instructions sheet
      - width: optional column width
    """
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title[:31]

    header_fill = PatternFill(start_color='136F58', end_color='136F58', fill_type='solid')
    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    header_align = Alignment(horizontal='left', vertical='center')

    for idx, col in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx, value=col['name'])
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align
        col_letter = get_column_letter(idx)
        ws.column_dimensions[col_letter].width = col.get('width', max(len(col['name']) + 8, 22))
        # Pre-format data cells as text for string fields so leading zeros are preserved
        if col.get('text_format', True):
            for row_idx in range(2, 202):
                ws.cell(row=row_idx, column=idx).number_format = '@'

    ws.row_dimensions[1].height = 26
    ws.freeze_panes = 'A2'

    # Second sheet: Instructions & Field Specifications
    info_ws = wb.create_sheet(title='Instructions')
    info_headers = ['Column Header', 'Required', 'Validation Rules', 'Format Example']
    info_fill = PatternFill(start_color='1C222B', end_color='1C222B', fill_type='solid')
    for idx, text in enumerate(info_headers, start=1):
        cell = info_ws.cell(row=1, column=idx, value=text)
        cell.fill = info_fill
        cell.font = header_font
        cell.alignment = header_align
    info_ws.row_dimensions[1].height = 24
    info_ws.column_dimensions['A'].width = 24
    info_ws.column_dimensions['B'].width = 14
    info_ws.column_dimensions['C'].width = 52
    info_ws.column_dimensions['D'].width = 28

    for row_idx, col in enumerate(columns, start=2):
        info_ws.cell(row=row_idx, column=1, value=col['name'])
        info_ws.cell(row=row_idx, column=2, value='Yes' if col.get('required', True) else 'No')
        info_ws.cell(row=row_idx, column=3, value=col.get('description', ''))
        info_ws.cell(row=row_idx, column=4, value=col.get('example', ''))

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def parse_excel_upload(
    uploaded_file,
    required_columns: list[str],
    header_aliases: dict[str, str] | None = None,
) -> list[tuple[int, dict[str, Any]]]:
    """
    Parse an uploaded .xlsx Excel file and return [(row_number, row_dict), ...].

    Raises ExcelParseError with a user-friendly message on invalid file or missing headers.
    """
    if uploaded_file is None:
        raise ExcelParseError('No Excel file was provided.')

    filename = (getattr(uploaded_file, 'name', '') or '').strip()
    lower_name = filename.lower()
    if not (lower_name.endswith('.xlsx') or lower_name.endswith('.xlsm')):
        raise ExcelParseError(
            f"Unsupported file format '{filename}'. Please upload a valid .xlsx Excel file using the downloadable template."
        )

    raw_bytes = uploaded_file.read()
    if hasattr(uploaded_file, 'seek'):
        uploaded_file.seek(0)

    if not raw_bytes:
        raise ExcelParseError('The uploaded Excel file is empty.')

    try:
        workbook = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelParseError(
            f"Unable to read '{filename}' as a valid Excel (.xlsx) workbook: {exc}"
        ) from exc

    try:
        sheet = workbook.active
        rows_iter = sheet.iter_rows(values_only=True)
        try:
            raw_headers = next(rows_iter)
        except StopIteration as exc:
            raise ExcelParseError('The uploaded Excel sheet has no header row.') from exc

        alias_map = {_normalize_header(k): v for k, v in (header_aliases or {}).items()}
        col_index_to_field: dict[int, str] = {}
        present_fields: set[str] = set()

        for idx, raw_header in enumerate(raw_headers):
            norm = _normalize_header(raw_header)
            if not norm:
                continue
            canonical = alias_map.get(norm, norm)
            col_index_to_field[idx] = canonical
            present_fields.add(canonical)

        missing = [col for col in required_columns if col not in present_fields]
        if missing:
            raise ExcelParseError(
                f"Missing required column header(s): {', '.join(missing)}. "
                f"Expected columns: {', '.join(required_columns)}."
            )

        parsed_rows: list[tuple[int, dict[str, Any]]] = []
        for row_number, row_values in enumerate(rows_iter, start=2):
            if row_values is None:
                continue
            row_dict: dict[str, Any] = {}
            has_any_value = False
            for idx, field_name in col_index_to_field.items():
                val = row_values[idx] if idx < len(row_values) else None
                cleaned = normalize_cell_str(val)
                if cleaned != '':
                    has_any_value = True
                row_dict[field_name] = cleaned
            if has_any_value:
                parsed_rows.append((row_number, row_dict))

        if not parsed_rows:
            raise ExcelParseError('The uploaded Excel file contains headers but no data rows.')

        return parsed_rows
    finally:
        workbook.close()
