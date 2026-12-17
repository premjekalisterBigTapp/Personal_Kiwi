"""Builds Word, PowerPoint and Excel files from the JSON a skill produced. Plain code:
the model writes content, never the file, and never the arithmetic."""

from __future__ import annotations

import re
from pathlib import Path

from .verify import rupees_in_words

GREEN = (0x0C, 0x5A, 0x35)


def safe_name(text: str, limit: int = 60) -> str:
    return (re.sub(r"[^\w\- ]+", "", text).strip().replace(" ", "-") or "document")[:limit]


# ---- Word


def _table(doc, columns: list[str], rows: list[list[str]]):
    from docx.shared import Pt

    t = doc.add_table(rows=1, cols=len(columns))
    t.style = "Light Grid Accent 1"
    for i, c in enumerate(columns):
        t.rows[0].cells[i].text = str(c)
    for r in rows:
        cells = t.add_row().cells
        for i in range(len(columns)):
            cells[i].text = str(r[i]) if i < len(r) else ""
    for row in t.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(9.5)
    return t


def docx(data: dict, path: Path, footer: str) -> Path:
    import docx as d
    from docx.shared import Pt, RGBColor

    doc = d.Document()
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10.5)
    h = doc.add_heading(data.get("title") or "Document", level=0)
    for run in h.runs:
        run.font.color.rgb = RGBColor(*GREEN)
    if data.get("subtitle"):
        doc.add_paragraph(data["subtitle"]).runs[0].italic = True
    if data.get("summary"):
        doc.add_heading("Summary", level=1)
        doc.add_paragraph(data["summary"])
    if data.get("key_figures"):
        doc.add_heading("Key figures", level=1)
        _table(doc, ["Metric", "Value", "Period", "Source"],
               [[f.get("metric", ""), f.get("value", ""), f.get("period", ""), f.get("source", "")]
                for f in data["key_figures"]])
    if data.get("responses"):
        doc.add_heading("Response matrix", level=1)
        _table(doc, ["Ref", "Requirement", "Response", "Status"],
               [[r.get("ref", ""), r.get("question", ""), r.get("answer", ""), r.get("status", "")]
                for r in data["responses"]])
    if data.get("action_items"):
        doc.add_heading("Action items", level=1)
        _table(doc, ["Action", "Owner", "Due"],
               [[a.get("action", ""), a.get("owner", ""), a.get("due", "")] for a in data["action_items"]])
    for s in data.get("sections") or []:
        doc.add_heading(s.get("heading") or "", level=1)
        for para in s.get("paragraphs") or []:
            doc.add_paragraph(para)
        for b in s.get("bullets") or []:
            doc.add_paragraph(b, style="List Bullet")
        table = s.get("table") or {}
        if table.get("columns") and table.get("rows"):
            _table(doc, table["columns"], table["rows"])
    if data.get("recommendation"):
        doc.add_heading("Recommendation", level=1)
        doc.add_paragraph(data["recommendation"])
    note = doc.sections[0].footer.paragraphs[0]
    note.text = footer
    note.runs[0].font.size = Pt(8)
    doc.save(str(path))
    return path


# ---- PowerPoint


def pptx(data: dict, path: Path, footer: str) -> Path:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Pt

    prs = Presentation()
    first = prs.slides.add_slide(prs.slide_layouts[0])
    first.shapes.title.text = data.get("title") or "Presentation"
    if len(first.placeholders) > 1:
        first.placeholders[1].text = data.get("subtitle") or ""
    for s in data.get("slides") or []:
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = s.get("title") or ""
        slide.shapes.title.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(*GREEN)
        body = slide.placeholders[1].text_frame
        body.clear()
        for i, b in enumerate(s.get("bullets") or []):
            p = body.paragraphs[0] if i == 0 else body.add_paragraph()
            p.text = b
            p.font.size = Pt(18)
        if s.get("notes"):
            slide.notes_slide.notes_text_frame.text = s["notes"]
    last = prs.slides[-1]
    box = last.shapes.add_textbox(prs.slide_width - Pt(330), prs.slide_height - Pt(26), Pt(320), Pt(20))
    box.text_frame.text = footer
    box.text_frame.paragraphs[0].font.size = Pt(9)
    prs.save(str(path))
    return path


# ---- Excel quote / invoice, with GST computed here


def quote_totals(data: dict) -> dict:
    same_state = (data.get("supplier_state") or "").strip().casefold() == (data.get("place_of_supply") or "").strip().casefold()
    lines, taxable, tax = [], 0.0, 0.0
    for item in data.get("items") or []:
        qty, rate, pct = float(item.get("quantity") or 0), float(item.get("rate") or 0), float(item.get("gst_percent") or 0)
        amount = round(qty * rate, 2)
        gst = round(amount * pct / 100, 2)
        taxable += amount
        tax += gst
        lines.append({**item, "amount": amount, "gst": gst})
    taxable, tax = round(taxable, 2), round(tax, 2)
    total = round(taxable + tax, 2)
    split = {"cgst": round(tax / 2, 2), "sgst": round(tax - round(tax / 2, 2), 2), "igst": 0.0} if same_state \
        else {"cgst": 0.0, "sgst": 0.0, "igst": tax}
    return {"lines": lines, "taxable": taxable, "tax": tax, **split, "total": total, "intra_state": same_state,
            "in_words": rupees_in_words(total)}


def xlsx_quote(data: dict, path: Path, footer: str) -> Path:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    t = quote_totals(data)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Quote"
    bold = Font(bold=True)
    ws["A1"] = data.get("title") or "Quotation"
    ws["A1"].font = Font(bold=True, size=14, color="0C5A35")
    info = [("Client", data.get("client")), ("Client GSTIN", data.get("client_gstin")),
            ("Place of supply", data.get("place_of_supply")), ("Supplier state", data.get("supplier_state"))]
    for i, (k, v) in enumerate(info, 3):
        ws.cell(i, 1, k).font = bold
        ws.cell(i, 2, v or "")
    head = ["#", "Description", "HSN/SAC", "Qty", "Rate (₹)", "Amount (₹)", "GST %", "GST (₹)"]
    r0 = 8
    for c, h in enumerate(head, 1):
        cell = ws.cell(r0, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="0C5A35")
    for i, line in enumerate(t["lines"], 1):
        r = r0 + i
        ws.cell(r, 1, i)
        ws.cell(r, 2, line.get("description", ""))
        ws.cell(r, 3, line.get("hsn_sac", ""))
        ws.cell(r, 4, float(line.get("quantity") or 0))
        ws.cell(r, 5, float(line.get("rate") or 0))
        ws.cell(r, 6, f"=D{r}*E{r}")
        ws.cell(r, 7, float(line.get("gst_percent") or 0))
        ws.cell(r, 8, f"=ROUND(F{r}*G{r}/100,2)")
    last = r0 + len(t["lines"])
    r = last + 2
    rows = [("Taxable value", f"=SUM(F{r0 + 1}:F{last})")]
    if t["intra_state"]:
        rows += [("CGST", f"=ROUND(SUM(H{r0 + 1}:H{last})/2,2)"), ("SGST", f"=SUM(H{r0 + 1}:H{last})-H{r + 1}")]
    else:
        rows += [("IGST", f"=SUM(H{r0 + 1}:H{last})")]
    rows += [("Total", f"=H{r}+SUM(H{r0 + 1}:H{last})")]
    for i, (k, formula) in enumerate(rows):
        ws.cell(r + i, 7, k).font = bold
        ws.cell(r + i, 8, formula).font = bold if k == "Total" else Font()
    rw = r + len(rows) + 1
    ws.cell(rw, 1, "Amount in words").font = bold
    ws.cell(rw, 2, t["in_words"])
    if data.get("notes"):
        ws.cell(rw + 2, 1, "Notes").font = bold
        ws.cell(rw + 2, 2, data["notes"]).alignment = Alignment(wrap_text=True)
    ws.cell(rw + 4, 1, footer).font = Font(italic=True, size=8)
    for col, width in zip("ABCDEFGH", (6, 42, 11, 7, 12, 14, 9, 12)):
        ws.column_dimensions[col].width = width
    for row in ws.iter_rows(min_row=r0 + 1, max_row=r + len(rows), min_col=4, max_col=8):
        for cell in row:
            cell.number_format = "#,##0.00"
    wb.save(str(path))
    return path


RENDERERS = {"docx": (docx, ".docx"), "pptx": (pptx, ".pptx"), "xlsx-quote": (xlsx_quote, ".xlsx")}
