"""CLI entry point: extract OM data from a PDF and write it to an Excel file."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.worksheet import Worksheet

from extractor import extract_om
from schema import OfferingMemorandum
from validator import Status, ValidationReport, validate

# --- Number formats -------------------------------------------------------
FMT_MONEY = "#,##0.00"        # dollar amounts: comma separators, 2 decimals
FMT_CURRENCY = "$#,##0.00"    # asking price, NOI: leading $ currency
FMT_INT = "#,##0"             # counts / square footage
FMT_PCT = '0.00"%"'           # percentages shown with a % symbol
# Whole dollars, negatives in parentheses, institutional accounting style.
FMT_ACCT = "#,##0;(#,##0)"

# --- Styling --------------------------------------------------------------
HEADER_FILL = PatternFill("solid", fgColor="D9D9D9")  # light gray
HEADER_FONT = Font(bold=True)
MAX_COL_WIDTH = 80

# A.CRE institutional income-statement styling.
TITLE_FILL = PatternFill("solid", fgColor="404040")   # dark header bar
TITLE_FONT = Font(bold=True, color="FFFFFF")          # white bold on dark
NOI_FILL = PatternFill("solid", fgColor="D9D9D9")     # highlighted NOI row
INCOME_BLUE = "0070C0"                                # income amount font

# Validation check name -> readable label for the report tab
CHECK_LABELS = {
    "unit_count_tie": "Unit Count Tie",
    "noi_recompute": "NOI Recompute",
    "egi_recompute": "EGI Recompute",
    "rental_income_tie": "Rental Income Tie",
    "expense_ratio": "Expense Ratio",
    "management_fee": "Management Fee",
    "rent_roll_gpr_tie": "Rent Roll GPR Tie",
    "expense_per_unit_sanity": "Expense Per Unit Sanity",
}

# Validation status -> (fill color, font color)
STATUS_STYLES = {
    Status.PASS: ("C6EFCE", "006100"),  # green
    Status.WARN: ("FFEB9C", "9C6500"),  # yellow
    Status.FAIL: ("FFC7CE", "9C0006"),  # red
    Status.SKIP: ("D9D9D9", "808080"),  # gray
}

# Rent roll columns: (schema field, display label, number format)
RENT_ROLL_COLUMNS = [
    ("unit_number", "Unit Number", None),
    ("unit_type", "Type", None),
    ("asset_type", "Asset Type", None),
    ("bedrooms", "Beds", None),
    ("bathrooms", "Baths", None),
    ("square_feet", "SF", FMT_INT),
    ("base_rent", "Base Rent", FMT_MONEY),
    ("current_rent", "Current Rent", FMT_MONEY),
    ("rubs", "RUBS", FMT_MONEY),
    ("market_rent", "Market Rent", FMT_MONEY),
    ("lease_expiration", "Lease Expiration", None),
    ("tenant_name", "Tenant Name", None),
    ("tenant_status", "Status", None),
    ("occupied", "Occupied", None),
]

# Property tab rows: (schema field, display label, number format)
PROPERTY_FIELDS = [
    ("name", "Property Name", None),
    ("address", "Address", None),
    ("city", "City", None),
    ("state", "State", None),
    ("zip_code", "ZIP", None),
    ("total_units", "Total Units", FMT_INT),
    ("year_built", "Year Built", None),
    ("year_renovated", "Year Renovated", None),
    ("asking_price", "Asking Price", FMT_CURRENCY),
    ("price_per_unit", "Price / Unit", FMT_CURRENCY),
    ("total_rentable_sf", "Total Rentable SF", FMT_INT),
    ("cap_rate", "Cap Rate", FMT_PCT),
]

def _display_len(value, number_format: str) -> int:
    """Estimate the rendered width of a cell so auto-fit isn't fooled by formatting."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return len(str(value))
    if isinstance(value, (int, float)):
        fmt = number_format or "General"
        if "$" in fmt:
            return len(f"${value:,.2f}")
        if "%" in fmt:
            return len(f"{value:,.2f}%")
        if "0.00" in fmt:
            return len(f"{value:,.2f}")
        if "#,##0" in fmt:
            return len(f"{value:,.0f}")
        return len(str(value))
    return len(str(value))


def _style_header(ws: Worksheet, row: int, n_cols: int) -> None:
    """Bold + light-gray-fill a header row."""
    for col in range(1, n_cols + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center")


def _autofit(ws: Worksheet) -> None:
    """Size every column to its widest rendered cell, capped at MAX_COL_WIDTH.

    Cells inside a merged range (title bar, section headers) are skipped so a
    long merged string doesn't stretch a single column.
    """
    merged = {
        cell.coordinate
        for rng in ws.merged_cells.ranges
        for row in ws[rng.coord]
        for cell in row
    }
    widths: "dict[str, int]" = {}
    for row in ws.iter_rows():
        for cell in row:
            if cell.coordinate in merged:
                continue
            length = _display_len(cell.value, cell.number_format)
            if length:
                widths[cell.column_letter] = max(widths.get(cell.column_letter, 0), length)
    for letter, width in widths.items():
        ws.column_dimensions[letter].width = min(width + 3, MAX_COL_WIDTH)


def _write_property(ws: Worksheet, om: OfferingMemorandum) -> None:
    ws.append(["Field", "Value"])
    _style_header(ws, 1, 2)
    for field, label, fmt in PROPERTY_FIELDS:
        value = getattr(om.property, field)
        ws.append([label, value])
        if fmt is not None:
            ws.cell(row=ws.max_row, column=2).number_format = fmt
    _autofit(ws)


def _write_rent_roll(ws: Worksheet, om: OfferingMemorandum) -> None:
    ws.append([label for _, label, _ in RENT_ROLL_COLUMNS])
    _style_header(ws, 1, len(RENT_ROLL_COLUMNS))
    for unit in om.rent_roll:
        row = []
        for field, _, _ in RENT_ROLL_COLUMNS:
            value = getattr(unit, field)
            if field == "occupied" and value is not None:
                value = "Yes" if value else "No"
            row.append(value)
        ws.append(row)
    # Apply number formats per column (data rows start at row 2).
    for col_idx, (_, _, fmt) in enumerate(RENT_ROLL_COLUMNS, start=1):
        if fmt is None:
            continue
        for r in range(2, ws.max_row + 1):
            ws.cell(row=r, column=col_idx).number_format = fmt
    _autofit(ws)


def _write_operating_statement(ws: Worksheet, om: OfferingMemorandum) -> None:
    """Render the operating statement in the A.CRE institutional income format.

    Per-unit figures use total_units from PropertyInfo (monthly for revenue,
    annual for expenses). Income amounts are blue, expenses black, subtotals
    bold; negatives print in parentheses. Null fields leave a blank cell rather
    than showing zero.
    """
    stmt = om.operating_statement
    units = om.property.total_units

    def per_unit_mo(amount):
        return amount / units / 12 if amount is not None and units else None

    def per_unit_yr(amount):
        return amount / units if amount is not None and units else None

    def add_row(label, per_unit, amount, *, blue=False, bold=False, fill=None):
        ws.append([label, per_unit, amount, None])
        r = ws.max_row
        ws.cell(row=r, column=2).number_format = FMT_ACCT
        ws.cell(row=r, column=3).number_format = FMT_ACCT
        if bold:
            amount_font = Font(bold=True)
            ws.cell(row=r, column=1).font = Font(bold=True)
        elif blue:
            amount_font = Font(color=INCOME_BLUE)
        else:
            amount_font = None
        if amount_font is not None:
            ws.cell(row=r, column=2).font = amount_font
            ws.cell(row=r, column=3).font = amount_font
        if fill is not None:
            for col in range(1, 5):
                ws.cell(row=r, column=col).fill = fill
        return r

    def add_section(title):
        ws.append([title, None, None, None])
        r = ws.max_row
        for col in range(1, 5):
            ws.cell(row=r, column=col).fill = HEADER_FILL
        ws.cell(row=r, column=1).font = HEADER_FONT
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=4)

    def add_col_header(per_unit_label):
        ws.append(["Line Item", per_unit_label, "Annual Amount", "Notes"])
        for col in range(1, 5):
            ws.cell(row=ws.max_row, column=col).font = HEADER_FONT

    # Dark title bar.
    title = f"{om.property.name or 'Property'} - Summary Income Statement"
    ws.append([title, None, None, None])
    for col in range(1, 5):
        ws.cell(row=1, column=col).fill = TITLE_FILL
    ws.cell(row=1, column=1).font = TITLE_FONT
    ws.cell(row=1, column=1).alignment = Alignment(horizontal="left", vertical="center")
    ws.merge_cells("A1:D1")
    ws.row_dimensions[1].height = 20

    # Units / Period Ending block.
    ws.append(["Units", None, units, None])
    ws.cell(row=ws.max_row, column=1).font = HEADER_FONT
    ws.cell(row=ws.max_row, column=3).number_format = FMT_INT
    ws.cell(row=ws.max_row, column=3).font = Font(color=INCOME_BLUE)
    ws.append(["Period Ending", None, stmt.period or stmt.period_basis, None])
    ws.cell(row=ws.max_row, column=1).font = HEADER_FONT
    ws.cell(row=ws.max_row, column=3).font = Font(color=INCOME_BLUE)
    ws.append([])

    # REVENUE.
    add_section("REVENUE")
    add_col_header("Per Unit/Mo.")
    add_row("Market Rent", per_unit_mo(stmt.gross_potential_rent),
            stmt.gross_potential_rent, blue=True)
    add_row("Loss to Lease", per_unit_mo(stmt.loss_to_lease), stmt.loss_to_lease, blue=True)
    add_row("Vacancy Loss", per_unit_mo(stmt.vacancy_loss), stmt.vacancy_loss, blue=True)
    add_row("Bad Debt", per_unit_mo(stmt.bad_debt), stmt.bad_debt, blue=True)
    add_row("Total Rental Income", per_unit_mo(stmt.total_rental_income),
            stmt.total_rental_income, bold=True)
    ws.append([])

    # Other Income subsection.
    ws.append(["Other Income", None, None, None])
    ws.cell(row=ws.max_row, column=1).font = HEADER_FONT
    add_row("RUBS Income", per_unit_mo(stmt.rubs_income), stmt.rubs_income, blue=True)
    add_row("Other Income", per_unit_mo(stmt.other_income), stmt.other_income, blue=True)
    others = [v for v in (stmt.rubs_income, stmt.other_income) if v is not None]
    total_other = sum(others) if others else None
    add_row("Total Other Income", per_unit_mo(total_other), total_other, bold=True)
    add_row("Effective Gross Income", per_unit_mo(stmt.effective_gross_income),
            stmt.effective_gross_income, bold=True)
    ws.append([])

    # OPERATING EXPENSES.
    add_section("OPERATING EXPENSES")
    add_col_header("Per Unit/Yr.")
    for item in stmt.line_items:
        category = (item.category or "").lower()
        if category and "expense" not in category:
            continue  # skip income / subtotal line items
        add_row(item.name, per_unit_yr(item.annual_amount), item.annual_amount)
    add_row("Total Operating Expenses", per_unit_yr(stmt.total_operating_expenses),
            stmt.total_operating_expenses, bold=True)
    ws.append([])

    # NET OPERATING INCOME (highlighted).
    noi = stmt.net_operating_income if stmt.net_operating_income is not None else stmt.noi
    add_row("NET OPERATING INCOME", None, noi, bold=True, fill=NOI_FILL)

    # Debt service / cash flow, only if present.
    if stmt.debt_service is not None:
        add_row("Debt Service", None, stmt.debt_service)
    if stmt.net_cash_flow is not None:
        add_row("NET CASH FLOW", None, stmt.net_cash_flow, bold=True, fill=NOI_FILL)

    ws.freeze_panes = "A4"
    _autofit(ws)


def _write_validation(ws: Worksheet, report: ValidationReport) -> None:
    ws.append(["Check", "Status", "Message"])
    _style_header(ws, 1, 3)
    for check in report.checks:
        label = CHECK_LABELS.get(check.name, check.name)
        ws.append([label, check.status.value.upper(), check.message])
        row = ws.max_row
        fill_color, font_color = STATUS_STYLES[check.status]
        fill = PatternFill("solid", fgColor=fill_color)
        for col in range(1, 4):
            ws.cell(row=row, column=col).fill = fill
        ws.cell(row=row, column=2).font = Font(bold=True, color=font_color)

    # Overall verdict row.
    ws.append([])
    ws.append(["Overall", report.status.value.upper(), ""])
    overall_row = ws.max_row
    fill_color, font_color = STATUS_STYLES[report.status]
    fill = PatternFill("solid", fgColor=fill_color)
    for col in range(1, 4):
        cell = ws.cell(row=overall_row, column=col)
        cell.fill = fill
        cell.font = Font(bold=True, color=font_color)
    _autofit(ws)


def write_xlsx(om: OfferingMemorandum, report: ValidationReport, out_path: Path) -> None:
    """Write the extraction and validation report to a styled multi-sheet workbook."""
    wb = Workbook()

    prop = wb.active
    prop.title = "Property"
    _write_property(prop, om)

    _write_rent_roll(wb.create_sheet("Rent Roll"), om)
    _write_operating_statement(wb.create_sheet("Operating Statement"), om)
    _write_validation(wb.create_sheet("Validation Report"), report)

    wb.save(out_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="Path to the offering memorandum PDF.")
    parser.add_argument(
        "-o", "--output", type=Path, default=None, help="Output .xlsx path."
    )
    args = parser.parse_args(argv)

    if not args.pdf.exists():
        print(f"error: file not found: {args.pdf}", file=sys.stderr)
        return 1

    out_path = args.output or args.pdf.with_suffix(".xlsx")

    print(f"Extracting {args.pdf} ...")
    om = extract_om(args.pdf)

    report = validate(om)
    print("\nValidation report:")
    for check in report.checks:
        print(f"  [{check.status.value.upper():4}] {check.name}: {check.message}")
    print(f"  Overall: {report.status.value.upper()}")

    write_xlsx(om, report, out_path)
    print(f"\nWrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
