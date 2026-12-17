"""Excel export for orders: one clean sheet named "Orders comment".

Columns (and only these): Name Account Customer | Comment | Quantity | Time
"""
from __future__ import annotations

import io
import math
from datetime import datetime

SHEET_TITLE = "Orders comment"
HEADERS = ["Name Account Customer", "Comment", "Quantity", "Time"]
FONT = "Leelawadee UI"  # ships with Windows and renders Khmer properly

# colours follow the dashboard (dark slate + teal)
_TITLE_BG, _HEADER_BG, _ZEBRA_BG, _TOTAL_BG, _LINE = "1E2A32", "2C9A82", "F3F8F7", "DDEEE9", "D5DCE1"
_COL_WIDTHS = {"A": 32, "B": 58, "C": 12, "D": 21}


def _clean(value) -> str:
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    return ILLEGAL_CHARACTERS_RE.sub("", "" if value is None else str(value))


def _set_text(cell, value):
    """Write text that must stay text: a comment like "=1+1" must never become a formula."""
    cell.value = _clean(value)
    if isinstance(cell.value, str) and cell.value.startswith("="):
        cell.data_type = "s"


def _lines(text: str, width: int) -> int:
    return sum(max(1, math.ceil(len(part) / width)) for part in text.split("\n"))


def build_orders_xlsx(rows, subtitle: str = "") -> bytes:
    """rows: iterable of (customer, comment, quantity, time) – time is a naive datetime or None."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.properties import PageSetupProperties

    data = sorted(rows, key=lambda r: (r[3] is None, r[3] or datetime.min))  # oldest comment first

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_TITLE
    ws.sheet_view.showGridLines = False

    fill = lambda hex_: PatternFill("solid", start_color=hex_, end_color=hex_)  # noqa: E731
    thin = Side(style="thin", color=_LINE)
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center")

    # Row 1 – title
    ws.merge_cells("A1:D1")
    ws["A1"] = SHEET_TITLE
    ws["A1"].font = Font(name=FONT, size=16, bold=True, color="FFFFFF")
    ws["A1"].fill = fill(_TITLE_BG)
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 34

    # Row 2 – which live / when exported
    ws.merge_cells("A2:D2")
    _set_text(ws["A2"], subtitle)
    ws["A2"].font = Font(name=FONT, size=9, italic=True, color="5F6B76")
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 20

    # Row 3 – column headers
    for col, name in enumerate(HEADERS, start=1):
        c = ws.cell(row=3, column=col, value=name)
        c.font = Font(name=FONT, size=10, bold=True, color="FFFFFF")
        c.fill = fill(_HEADER_BG)
        c.alignment = center
        c.border = box
    ws.row_dimensions[3].height = 26

    # Data rows
    first = 4
    for i, (customer, comment, qty, when) in enumerate(data):
        r = first + i
        _set_text(ws.cell(row=r, column=1), customer)
        _set_text(ws.cell(row=r, column=2), comment)
        ws.cell(row=r, column=3, value=int(qty or 0))
        ws.cell(row=r, column=4, value=when)
        ws.cell(row=r, column=4).number_format = "yyyy-mm-dd hh:mm:ss"
        for col in range(1, 5):
            c = ws.cell(row=r, column=col)
            c.font = Font(name=FONT, size=10, bold=(col == 3))
            c.border = box
            if i % 2:
                c.fill = fill(_ZEBRA_BG)
        ws.cell(row=r, column=1).alignment = Alignment(vertical="center", indent=1, wrap_text=True)
        ws.cell(row=r, column=2).alignment = Alignment(vertical="center", indent=1, wrap_text=True)
        ws.cell(row=r, column=3).alignment = center
        ws.cell(row=r, column=4).alignment = center
        lines = max(_lines(_clean(comment), 52), _lines(_clean(customer), 28))
        ws.row_dimensions[r].height = max(24, 15 * lines + 8)

    last = first + len(data) - 1
    if data:
        # Total row (a real formula, so it follows any edits)
        t = last + 1
        ws.cell(row=t, column=1, value="Total")
        ws.cell(row=t, column=3, value=f"=SUM(C{first}:C{last})")
        for col in range(1, 5):
            c = ws.cell(row=t, column=col)
            c.font = Font(name=FONT, size=10, bold=True)
            c.fill = fill(_TOTAL_BG)
            c.border = Border(left=thin, right=thin, top=Side(style="medium", color=_HEADER_BG), bottom=thin)
            c.alignment = Alignment(horizontal="center" if col == 3 else "left", vertical="center", indent=0 if col == 3 else 1)
        ws.row_dimensions[t].height = 26
        ws.auto_filter.ref = f"A3:D{last}"
    else:
        ws.merge_cells("A4:D4")
        ws["A4"] = "No orders to export."
        ws["A4"].font = Font(name=FONT, size=10, italic=True, color="5F6B76")
        ws["A4"].alignment = center
        ws.row_dimensions[4].height = 36

    for letter, width in _COL_WIDTHS.items():
        ws.column_dimensions[letter].width = width
    ws.freeze_panes = "A4"

    # Print setup: landscape, one page wide, header row repeated
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.print_title_rows = "3:3"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
