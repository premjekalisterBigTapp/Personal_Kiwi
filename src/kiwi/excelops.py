"""The changes Kiwi can make to a workbook, applied together: all of them or none, with one backup.

The model only picks from this list and fills in the values. It never runs code, and formulas that
could reach outside the workbook are refused.
"""

from __future__ import annotations

import re
from typing import Any

from openpyxl.formatting.rule import FormulaRule
from openpyxl.formula.translate import Translator
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import column_index_from_string
from openpyxl.utils.cell import range_boundaries
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo

from . import excel
from .excel import ExcelError

MAX_CELLS = 20000
# A workbook's own text reaches the model, so what the model writes back is not trusted.
UNSAFE = re.compile(r"(?i)\b(WEBSERVICE|FILTERXML|HYPERLINK|IMAGE|RTD|CALL|REGISTER\.ID|EXEC)\s*\(|\||\[[^\]]*\.xl|https?:|\\\\")


def _value(v: Any) -> Any:
    if isinstance(v, str) and v.startswith("=") and UNSAFE.search(v):
        raise ExcelError(f"I won't write a formula that reaches outside the workbook: {v[:60]}")
    if isinstance(v, (dict, list)):
        raise ExcelError("a cell takes one value")
    return v


def _cells(ws, ref: str):
    min_col, min_row, max_col, max_row = range_boundaries(ref)
    if None in (min_col, min_row, max_col, max_row):
        raise ExcelError(f"give a full range like A1:D20, not {ref}")
    if (max_col - min_col + 1) * (max_row - min_row + 1) > MAX_CELLS:
        raise ExcelError(f"{ref} is too large to change at once")
    for r in range(min_row, max_row + 1):
        for c in range(min_col, max_col + 1):
            yield ws.cell(r, c)


def _is_formula(v: Any) -> bool:
    return isinstance(v, str) and v.startswith("=")


def _formulas(wb) -> list[str]:
    return [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row if _is_formula(c.value)]


def _colour(name: str) -> str:
    named = {"red": "FFC7CE", "green": "C6EFCE", "yellow": "FFEB9C", "blue": "BDD7EE", "grey": "D9D9D9",
             "gray": "D9D9D9", "orange": "F8CBAD", "white": "FFFFFF", "black": "000000"}
    out = named.get(name.casefold(), name.lstrip("#"))
    if not re.fullmatch(r"[0-9a-fA-F]{6}", out):
        raise ExcelError(f"unknown colour {name}")
    return out


def op_set(wb, ws, cells: dict):
    for ref, v in cells.items():
        ws[ref] = _value(v)


def op_set_rows(wb, ws, start: str, rows: list):
    col, row, _, _ = range_boundaries(start)
    for i, values in enumerate(rows):
        for j, v in enumerate(values):
            ws.cell(row + i, col + j).value = _value(v)


def op_fill(wb, ws, source: str, range: str):
    """Copy one cell's value or formula over a range; relative references move as they would in Excel."""
    origin = ws[source]
    for cell in _cells(ws, range):
        value = origin.value
        if _is_formula(value):
            value = Translator(value, origin=source).translate_formula(cell.coordinate)
        cell.value = _value(value)
        cell._style = origin._style


def op_format(wb, ws, range: str, number_format: str = "", bold=None, italic=None, font_color: str = "",
              fill: str = "", align: str = "", wrap=None):
    for cell in _cells(ws, range):
        if number_format:
            cell.number_format = number_format
        if bold is not None or italic is not None or font_color:
            f = cell.font
            cell.font = Font(name=f.name, size=f.size, bold=f.bold if bold is None else bold,
                             italic=f.italic if italic is None else italic,
                             color=_colour(font_color) if font_color else f.color)
        if fill:
            cell.fill = PatternFill("solid", fgColor=_colour(fill))
        if align or wrap is not None:
            a = cell.alignment
            cell.alignment = Alignment(horizontal=align or a.horizontal, wrap_text=a.wrap_text if wrap is None else wrap)


def op_column_width(wb, ws, widths: dict):
    for column, width in widths.items():
        ws.column_dimensions[column.upper()].width = min(float(width), 120)


def _shift(wb, ws, method: str, at: int, count: int):
    # openpyxl moves cells but does not rewrite formulas, merged areas or tables. Excel does, on screen.
    if _formulas(wb) or ws.merged_cells.ranges or ws.tables:
        raise ExcelError("moving rows or columns here would break formulas or layout; do this one in Excel itself")
    getattr(ws, method)(int(at), int(count))


def op_insert_rows(wb, ws, at: int, count: int = 1):
    _shift(wb, ws, "insert_rows", at, count)


def op_delete_rows(wb, ws, at: int, count: int = 1):
    _shift(wb, ws, "delete_rows", at, count)


def op_insert_columns(wb, ws, at: str, count: int = 1):
    _shift(wb, ws, "insert_cols", column_index_from_string(at.upper()), count)


def op_delete_columns(wb, ws, at: str, count: int = 1):
    _shift(wb, ws, "delete_cols", column_index_from_string(at.upper()), count)


def op_clear(wb, ws, range: str):
    for cell in _cells(ws, range):
        cell.value = None


def op_replace(wb, ws, find: str, replace_with: str, range: str = ""):
    if not find:
        raise ExcelError("nothing to look for")
    cells = _cells(ws, range) if range else (c for row in ws.iter_rows() for c in row)
    for cell in cells:
        if isinstance(cell.value, str) and not _is_formula(cell.value) and find in cell.value:
            cell.value = _value(cell.value.replace(find, replace_with))


def op_remove_duplicates(wb, ws, range: str, columns: list | None = None):
    """Drop repeated rows inside a range (give it without the header row) and close the gap."""
    min_col, min_row, max_col, max_row = range_boundaries(range)
    rows = [[c.value for c in row] for row in ws.iter_rows(min_row, max_row, min_col, max_col)]
    if any(_is_formula(v) for r in rows for v in r):
        raise ExcelError("the range has formulas; removing rows would break them")
    keys = [column_index_from_string(c.upper()) - min_col for c in columns] if columns else None
    seen, kept = set(), []
    for r in rows:
        key = tuple(r[i] for i in keys) if keys else tuple(r)
        if key not in seen:
            seen.add(key)
            kept.append(r)
    kept += [[None] * (max_col - min_col + 1)] * (len(rows) - len(kept))
    for i, r in enumerate(kept):
        for j, v in enumerate(r):
            ws.cell(min_row + i, min_col + j).value = v


def op_sort(wb, ws, range: str, column: str, descending: bool = False):
    excel._sort(ws, range, column, descending)


def op_filter(wb, ws, range: str):
    ws.auto_filter.ref = range


def op_chart(wb, ws, kind: str, range: str, title: str = "", anchor: str = "H2"):
    excel._chart(ws, kind, range, title, anchor)


def op_highlight(wb, ws, range: str, formula: str, color: str = "yellow"):
    """Colour cells where a formula is true, written for the first cell of the range (e.g. $C2>1000)."""
    rule = _value("=" + formula.lstrip("="))[1:]
    colour = _colour(color)
    fill = PatternFill("solid", start_color=colour, end_color=colour)
    ws.conditional_formatting.add(range, FormulaRule(formula=[rule], fill=fill))


def op_dropdown(wb, ws, range: str, choices: list):
    text = ",".join(str(c) for c in choices)
    if '"' in text or len(text) > 250:
        raise ExcelError("the dropdown list is too long or has quote marks")
    rule = DataValidation(type="list", formula1=f'"{text}"', allow_blank=True)
    ws.add_data_validation(rule)
    rule.add(range)


def op_table(wb, ws, range: str, name: str):
    table = Table(displayName=re.sub(r"\W", "_", name) or "Table1", ref=range)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium9", showRowStripes=True)
    ws.add_table(table)


def op_merge(wb, ws, range: str):
    ws.merge_cells(range)


def op_unmerge(wb, ws, range: str):
    ws.unmerge_cells(range)


def op_freeze(wb, ws, cell: str):
    ws.freeze_panes = cell


def op_add_sheet(wb, ws, name: str):
    if name in wb.sheetnames:
        raise ExcelError(f"there is already a sheet named '{name}'")
    wb.create_sheet(name)


def op_copy_sheet(wb, ws, name: str):
    if name in wb.sheetnames:
        raise ExcelError(f"there is already a sheet named '{name}'")
    wb.copy_worksheet(ws).title = name


def _unreferenced(wb, ws):
    if any(f"{ws.title}!" in f or f"{ws.title}'!" in f for f in _formulas(wb)):
        raise ExcelError(f"formulas point at '{ws.title}'; changing it here would break them")


def op_rename_sheet(wb, ws, name: str):
    _unreferenced(wb, ws)
    ws.title = name


def op_delete_sheet(wb, ws):
    _unreferenced(wb, ws)
    if len(wb.worksheets) == 1:
        raise ExcelError("a workbook needs at least one sheet")
    wb.remove(ws)


OPS = {name[3:]: fn for name, fn in globals().items() if name.startswith("op_")}
NEEDS_SHEET = {"delete_sheet", "rename_sheet"}  # never guess which sheet these mean


def help_text() -> str:
    """One line per operation, with its arguments, for the model."""
    lines = []
    for name, fn in OPS.items():
        code = fn.__code__
        args = code.co_varnames[2:code.co_argcount]
        required = code.co_argcount - len(fn.__defaults__ or ()) - 2
        shown = [a if i < required else f"{a}?" for i, a in enumerate(args)]
        lines.append(f"{name}({', '.join(shown)})" + (f": {fn.__doc__.splitlines()[0]}" if fn.__doc__ else ""))
    return "\n".join(lines)


def describe(item: dict) -> str:
    """What one operation will do, short enough to show the owner before it runs."""
    args = ", ".join(f"{k}={v}" for k, v in (item.get("args") or {}).items())
    where = f" on {item['sheet']}" if item.get("sheet") else ""
    text = f"{str(item.get('op', '')).replace('_', ' ')}{where}: {args}"
    return text if len(text) <= 160 else text[:157] + "..."


def apply(path: str, operations: list[dict]) -> None:
    """Run [{"op", "sheet", "args"}] on the workbook. Any failure leaves the file untouched."""

    def change(wb):
        for item in operations:
            name, args, sheet = item.get("op"), dict(item.get("args") or {}), item.get("sheet") or None
            if name not in OPS:
                raise ExcelError(f"I don't have a '{name}' operation")
            if name in NEEDS_SHEET and not sheet:
                raise ExcelError(f"{name} needs the sheet named")
            try:
                OPS[name](wb, excel._sheet(wb, sheet), **args)
            except ExcelError:
                raise
            except Exception as exc:  # a bad reference or argument from the model
                raise ExcelError(f"{name} failed: {type(exc).__name__}: {exc}"[:200]) from None
        return ""

    if operations:
        excel._edit(path, change)
