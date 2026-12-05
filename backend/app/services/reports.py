"""Downloadable CSV / Excel reports."""
import csv
import io
from typing import Dict, List, Tuple

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

INTRADAY_COLS: List[Tuple[str, str]] = [
    ("n", "#"), ("symbol", "Stock"), ("name", "Company"), ("direction", "Direction"), ("entry", "Entry"), ("stop", "Stop-loss"), ("target1", "Target 1"),
    ("target2", "Target 2"), ("rr1", "R:R to T1"), ("rr2", "R:R to T2"), ("shares", "Quantity"), ("cost", "Position value"), ("max_loss", "Risk (Rs)"),
    ("score", "Rank score (not a probability)"), ("strategy", "Strategy"), ("strategies", "All triggers"), ("timeframe", "Timeframe"), ("signal_time", "Signal candle closed"),
    ("data_as_of", "Data as of"), ("reason", "Reason")]
SWING_COLS: List[Tuple[str, str]] = [
    ("n", "#"), ("symbol", "Stock"), ("name", "Company"), ("direction", "Direction"), ("current_price", "Current price (last close)"), ("entry_low", "Entry from"),
    ("entry_high", "Entry to"), ("stop", "Stop-loss"), ("target1", "Target 1"), ("target2", "Target 2"), ("reward_risk", "R:R"), ("shares", "Quantity"),
    ("cost", "Position value"), ("max_loss", "Risk (Rs)"), ("score", "Rank score (not a probability)"), ("holding", "Expected holding"), ("strategy", "Strategy"),
    ("weekly", "Weekly trend"), ("rs", "RS rank"), ("entry_text", "How to enter"), ("rule_text", "Exit rule"), ("explanation", "Why it qualified"), ("signal_date", "Signal date")]
PAPER_COLS = [("id", "ID"), ("kind", "Type"), ("symbol", "Stock"), ("direction", "Direction"), ("strategy", "Strategy"), ("trade_day", "Day"), ("entry", "Entry"), ("stop", "Stop"),
              ("target1", "Target 1"), ("target2", "Target 2"), ("shares", "Qty"), ("max_loss", "Max loss"), ("status", "Status"), ("exit_price", "Exit"), ("exit_reason", "Exit reason"),
              ("gross", "Gross P&L"), ("charges", "Charges+slippage"), ("net", "Net P&L"), ("note", "Note")]


def _cell(v):
    if isinstance(v, (list, tuple)):
        return "; ".join(str(x) for x in v)
    return v


def table(rows: List[Dict], cols) -> List[List]:
    return [[h for _, h in cols]] + [[_cell(r.get(k)) for k, _ in cols] for r in rows]


def to_csv(rows: List[List]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")           # BOM so Excel opens Rs and accents correctly


def to_xlsx(sheets: Dict[str, List[List]], notes: List[str] = None) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    head = PatternFill("solid", fgColor="1F2A44")
    for name, rows in sheets.items():
        ws = wb.create_sheet(name[:31])
        for r in rows:
            ws.append([("" if v is None else v) for v in r])
        for c in ws[1]:
            c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), head, Alignment(wrap_text=True, vertical="center")
        for i, col in enumerate(ws.columns, 1):
            width = max((len(str(c.value)) for c in col[:60] if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(9, width + 2))
        ws.freeze_panes = "A2"
    if notes:
        ws = wb.create_sheet("Notes")
        for n in notes:
            ws.append([n])
        ws.column_dimensions["A"].width = 120
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


NOTES = ["Research and screening output only. These are ideas, not orders or financial advice.",
         "The rank score orders the ideas. It is NOT a probability of success.",
         "Charges and slippage are estimates; check your broker's contract note.",
         "Check the 'Data as of' column: ideas are only valid for the time shown."]
