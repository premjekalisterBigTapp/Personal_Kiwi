"""Direct Excel control: read, write, formulas, sort, filter and charts in a workbook file, by code.

No screenshots and no clicking, so it is fast and exact. Every write is made on a copy first and
only replaces the original when the whole change succeeded. Reads never change the file.
Only files the user points Kiwi at are touched; formulas are stored as text, and Excel
calculates them when the file is opened.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.utils import column_index_from_string, get_column_letter
from openpyxl.utils.cell import coordinate_from_string, range_boundaries

CHARTS = {"bar": BarChart, "line": LineChart, "pie": PieChart}
MAX_READ_CELLS = 5000


class ExcelError(ValueError):
    pass


def _check_file(path: str) -> Path:
    p = Path(path)
    if p.suffix.lower() not in {".xlsx", ".xlsm"}:
        raise ExcelError("Kiwi edits .xlsx and .xlsm workbooks")
    if not p.is_file():
        raise ExcelError(f"no workbook at {p.name}")
    return p


def _sheet(wb, name: str | None):
    if not name:
        return wb.active
    if name not in wb.sheetnames:
        raise ExcelError(f"no sheet named '{name}'. Sheets: {', '.join(wb.sheetnames)}")
    return wb[name]


def sheets(path: str) -> list[dict]:
    wb = openpyxl.load_workbook(_check_file(path), read_only=True)
    try:
        return [{"name": ws.title, "rows": ws.max_row, "columns": ws.max_column} for ws in wb.worksheets]
    finally:
        wb.close()


def read(path: str, range_ref: str | None = None, sheet: str | None = None) -> list[list[Any]]:
    """Values in a range (e.g. "A1:D20"), or the used range. Formulas show their last saved result."""
    wb = openpyxl.load_workbook(_check_file(path), data_only=True, read_only=False)
    try:
        ws = _sheet(wb, sheet)
        if range_ref:
            min_col, min_row, max_col, max_row = range_boundaries(range_ref)
        else:
            min_col, min_row, max_col, max_row = 1, 1, max(ws.max_column, 1), max(ws.max_row, 1)
        cells = (max_row - min_row + 1) * (max_col - min_col + 1)
        if cells > MAX_READ_CELLS:
            raise ExcelError(f"{cells} cells is more than Kiwi reads at once ({MAX_READ_CELLS}); ask for a smaller range")
        return [[ws.cell(r, c).value for c in range(min_col, max_col + 1)] for r in range(min_row, max_row + 1)]
    finally:
        wb.close()


def _edit(path: str, change) -> str:
    """Apply `change(wb)` to a copy; replace the original only if it all worked."""
    src = _check_file(path)
    tmp = src.with_name(f".kiwi-tmp-{src.stem}{src.suffix}")
    shutil.copy2(src, tmp)
    try:
        wb = openpyxl.load_workbook(tmp, keep_vba=src.suffix.lower() == ".xlsm")
        try:
            summary = change(wb)
            wb.save(tmp)
        finally:
            wb.close()  # Windows will not replace a file that is still open
        backup = src.with_name(src.stem + ".kiwi-backup" + src.suffix)
        shutil.copy2(src, backup)  # the version before Kiwi's change, kept next to it
        os.replace(tmp, src)
        return summary
    finally:
        tmp.unlink(missing_ok=True)


def write(path: str, cells: dict[str, Any], sheet: str | None = None) -> str:
    """Set cells: {"B2": 1250, "C2": "=B2*0.18", "A1": "Invoice"}. A string starting with = is a formula."""
    if not cells:
        raise ExcelError("nothing to write")

    def change(wb):
        ws = _sheet(wb, sheet)
        for ref, value in cells.items():
            coordinate_from_string(ref)  # raises on a bad reference
            ws[ref] = value
        return f"Wrote {len(cells)} cell(s) on {ws.title}."

    return _edit(path, change)


def sort(path: str, range_ref: str, by_column: str, descending: bool = False, sheet: str | None = None) -> str:
    """Sort the rows of a range by one column (a letter, like "B"). The first row is kept as a header if it is text."""
    def change(wb):
        ws = _sheet(wb, sheet)
        min_col, min_row, max_col, max_row = range_boundaries(range_ref)
        key_col = column_index_from_string(by_column.upper())
        if not min_col <= key_col <= max_col:
            raise ExcelError(f"column {by_column} is outside {range_ref}")
        header = min_row if all(isinstance(ws.cell(min_row, c).value, str) for c in range(min_col, max_col + 1)
                                 if ws.cell(min_row, c).value is not None) else None
        start = (header + 1) if header else min_row
        rows = [[ws.cell(r, c).value for c in range(min_col, max_col + 1)] for r in range(start, max_row + 1)]
        if any(isinstance(r[key_col - min_col], str) and str(r[key_col - min_col]).startswith("=") for r in rows):
            raise ExcelError("the range has formulas in the sort column; sorting would break them, so Kiwi stopped")
        def k(r):
            v = r[key_col - min_col]
            return (v is None, v if v is not None else "")
        rows.sort(key=k, reverse=descending)
        for i, r in enumerate(rows):
            for j, v in enumerate(r):
                ws.cell(start + i, min_col + j).value = v
        return f"Sorted {len(rows)} rows of {range_ref} by column {by_column.upper()}" + (" (descending)" if descending else "") + "."

    return _edit(path, change)


def filter_range(path: str, range_ref: str, sheet: str | None = None) -> str:
    def change(wb):
        ws = _sheet(wb, sheet)
        ws.auto_filter.ref = range_ref
        return f"Filter set on {range_ref}."

    return _edit(path, change)


def chart(path: str, kind: str, data_range: str, title: str, anchor: str = "H2", sheet: str | None = None) -> str:
    """A chart from a range whose first column is the labels and whose other columns are series; first row = series names."""
    if kind not in CHARTS:
        raise ExcelError(f"chart kind must be one of {', '.join(CHARTS)}")

    def change(wb):
        ws = _sheet(wb, sheet)
        min_col, min_row, max_col, max_row = range_boundaries(data_range)
        c = CHARTS[kind]()
        c.title = title
        cats = Reference(ws, min_col=min_col, min_row=min_row + 1, max_row=max_row)
        if kind == "pie":
            c.add_data(Reference(ws, min_col=min_col + 1, min_row=min_row, max_row=max_row), titles_from_data=True)
        else:
            c.add_data(Reference(ws, min_col=min_col + 1, max_col=max_col, min_row=min_row, max_row=max_row), titles_from_data=True)
        c.set_categories(cats)
        ws.add_chart(c, anchor)
        return f"Added a {kind} chart of {data_range} at {anchor}."

    return _edit(path, change)


def formulas(path: str, sheet: str | None = None) -> list[dict]:
    """Every formula in the sheet, for checking a workbook before it is handed on."""
    wb = openpyxl.load_workbook(_check_file(path), read_only=False)
    try:
        ws = _sheet(wb, sheet)
        out = []
        for row in ws.iter_rows():
            for cell in row:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    out.append({"cell": cell.coordinate, "formula": cell.value})
        return out[:500]
    finally:
        wb.close()
