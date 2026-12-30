"""
5.1_get_ecrc_res_bill_data_molokai.py

Extract rate and charge data from Maui Electric (Molokai Division) residential
bill pages and write them to a CSV for 5.2_upload_ecrc_res_bill_molokai.py.

Reads every *_res_bill.pdf in ecrc/res_bill/ (made by
00_extract_ecrc_res_bill_page_molokai.py) and writes
ecrc/res_bill/csv_output/res_bill_history.csv fresh each run (overwriting any
previous run), so rerunning never duplicates rows.

Columns (molokai.res_bill_detail):
    date, metric, rate, charge$_@400kwh, charge$_@500kwh, bill_order

NOTE: the Molokai (and Lanai) page shows the average bill at 400 kWh and
500 kWh -- not 500/600 kWh like Oahu, Big Island and Maui -- so the charge
columns are @400kwh and @500kwh. The @500kwh column can be compared across
all islands.

HOW THE PAGE IS READ
The page is read line by line from its text, matching each line by its label
(e.g. "Energy Cost Recovery"), not by row position. Each line looks like:
    <label> <unit> <old rate> <new rate> <old charge> <new charge> <difference>
and only the NEW (current month) rate and charge are kept.

CHECKS (printed as WARNING, nothing is silently skipped)
  - every expected item was found in each table;
  - the rate printed in the 400 and 500 kWh tables agree;
  - Total Base Charges + every adjustment = the Avg Residential Bill printed
    on the page (within 2 cents), separately for 400 and 500 kWh.
If any check fails, the CSV is still written so you can inspect it, but the
script ends with an error message -- don't upload until it's resolved.

Requirements:
    pip install pdfplumber

Usage:
    python 5.1_get_ecrc_res_bill_data_molokai.py
"""

import csv
import logging
import re
import sys
from datetime import datetime
from pathlib import Path

import pdfplumber

logging.getLogger("pdfminer").setLevel(logging.ERROR)   # hide harmless colour warnings

# ── Configuration ─────────────────────────────────────────────────────────────
ISLAND       = "molokai"
NEXT_SCRIPT  = "5.2_upload_ecrc_res_bill_molokai.py"
SIZES        = (400, 500)        # kWh levels shown on the page, in page order

SCRIPT_DIR   = Path(__file__).resolve().parent
ECRC_DIR     = SCRIPT_DIR.parent
INPUT_FOLDER = ECRC_DIR / "res_bill"
OUTPUT_FILE  = INPUT_FOLDER / "csv_output" / "res_bill_history.csv"

CHARGE_COLS = [f"charge$_@{kwh}kwh" for kwh in SIZES]
HEADER_ROW  = ['date', 'metric', 'rate', *CHARGE_COLS, 'bill_order']

# ── Metric definitions ────────────────────────────────────────────────────────
# (metric_key, bill_order, line label regex, kind)
#   kind 'rate'  : line has 5 numbers: old rate, new rate, old charge, new charge, diff
#   kind 'total' : line has 3 numbers: old charge, new charge, diff
#   kind 'avg'   : line has 2 numbers: old charge, new charge
# Metric names match the Oahu/Maui scripts where the item is the same.
# bill_order follows the order on the Molokai page.
# Molokai has two items Lanai doesn't: Refund of 2018 Interim and Purchased Power Adjustment.
METRICS = [
    ("base_fuel/energy_charge_cents/kwh",               1, r"Base Fuel/Energy Charge",                 "rate"),
    ("non_fuel_energy_charge_first_250kwh_cents/kwh",   2, r"First 250 kWhr",                          "rate"),
    ("non_fuel_energy_charge_next_500kwh_cents/kwh",    3, r"Next 500 kWhr",                           "rate"),
    ("customer_charge_$",                               4, r"Customer Charge",                         "rate"),
    ("total_base_charges_$",                            5, r"Total Base Charges",                      "total"),
    ("irp_refund_%_on_base",                            6, r"IRP Refund",                              "rate"),
    ("rba_rate_adjustment_%_except_ecrc",               7, r"(RBA|Revenue Balancing) Rate Adjustment", "rate"),
    ("pbf_surcharge_cents/kwh",                         8, r"PBF Surcharge",                           "rate"),
    # Label wraps onto two lines; the numbers are on the line starting "Recovery Provision"
    # (Lanai) or "Provision" (Molokai).
    ("renewable_energy_infra_cost_recovery_cents/kwh",  9, r"(Recovery )?Provision",                   "rate"),
    ("solarsaver_adjustment_cents/kwh",                10, r"SolarSaver Adjustment",                   "rate"),
    ("refund_of_2018_interim_%_on_base",               11, r"Refund of 2018 Interim",                  "rate"),
    ("purchased_power_adjustment_cents/kwh",           12, r"Purchased Power Adjustment",              "rate"),
    ("energy_cost_recovery_cents/kwh",                 13, r"Energy Cost Recovery",                    "rate"),
    ("green_infrastructure_fee_$",                     14, r"Green Infrastructure Fee",                "rate"),
    ("avg_res_bill_$",                                 15, r"Avg Residential Bill at \d+ kwh",         "avg"),
]
EXPECTED_COUNTS = {"rate": 5, "total": 3, "avg": 2}

# Items that add up to the average bill (the base-rate components are already
# inside Total Base Charges)
NOT_BILL_PARTS = {
    "base_fuel/energy_charge_cents/kwh", "non_fuel_energy_charge_first_250kwh_cents/kwh",
    "non_fuel_energy_charge_next_500kwh_cents/kwh", "customer_charge_$", "avg_res_bill_$",
}
BILL_PARTS = [m[0] for m in METRICS if m[0] not in NOT_BILL_PARTS]

# Numbers with a decimal point, optional minus / parentheses / % / trailing dot.
# Whole numbers (e.g. the "500" in "at 500 kwh") have no decimal point and are ignored.
NUM_RE  = re.compile(r"\(?-?\d[\d,]*\.\d+\)?%?\.?")
# Dates are usually 01/01/22, but some filings (e.g. Jan 2022) use 01-01-22.
DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")
# The PDF sometimes splits a number with a space, e.g. "11.50" comes out as
# "1 1.50". Rejoin a lone digit that is directly followed by a decimal number.
SPLIT_NUM_RE = re.compile(r"(?<![\d.,])(\d) (\d{1,3}\.\d+)")
TABLE_RE = re.compile(r"Charge \(\$\) at (\d+) Kwh", re.IGNORECASE)


def to_number(token: str) -> float:
    t = token.rstrip(".").replace("%", "").replace(",", "")
    neg = t.startswith("(") and t.endswith(")")
    value = float(t.strip("()"))
    return -value if neg else value


def latest_date(line: str):
    dates = []
    for m, d, y in DATE_RE.findall(line):
        year = int(y) + 2000 if len(y) == 2 else int(y)
        try:
            dates.append(datetime(year, int(m), int(d)))
        except ValueError:
            pass
    return max(dates) if dates else None


def parse_section(lines: list[str], kwh: int, warnings: list[str]):
    """Read one charge table. Returns (date, {metric: (rate, charge)})."""
    date = None
    for line in lines:
        if DATE_RE.search(line) and "effective date" not in line.lower():
            date = latest_date(line)
            break

    found = {}
    for metric, _, label, kind in METRICS:
        pattern = re.compile(rf"^{label}\b", re.IGNORECASE)
        # only lines that carry numbers (skips wrapped label lines with none)
        matches = [l for l in lines if pattern.search(l.strip()) and NUM_RE.search(l)]
        if not matches:
            warnings.append(f"{kwh} kWh table: '{metric}' not found")
            continue
        nums = [to_number(t) for t in NUM_RE.findall(SPLIT_NUM_RE.sub(r"\1\2", matches[0]))]
        if len(nums) != EXPECTED_COUNTS[kind]:
            warnings.append(
                f"{kwh} kWh table: '{metric}' has {len(nums)} numbers, expected "
                f"{EXPECTED_COUNTS[kind]}: {matches[0]!r}"
            )
            continue
        if kind == "rate":
            found[metric] = (nums[1], nums[3])
        else:  # total / avg: second number is the new month's charge
            found[metric] = (None, nums[1])
    return date, found


def parse_pdf(pdf_path: Path):
    with pdfplumber.open(str(pdf_path)) as pdf:
        text = pdf.pages[0].extract_text() or ""
    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # Split the page into one block per charge table
    starts = [(i, int(m.group(1))) for i, l in enumerate(lines) if (m := TABLE_RE.search(l))]
    page_sizes = tuple(kwh for _, kwh in starts)
    if page_sizes != SIZES:
        raise ValueError(f"expected charge tables at {SIZES} kWh, found {page_sizes}")

    warnings: list[str] = []
    tables, dates = {}, {}
    for n, (start, kwh) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(lines)
        dates[kwh], tables[kwh] = parse_section(lines[start:end], kwh, warnings)

    found_dates = {d for d in dates.values() if d}
    if len(found_dates) > 1:
        warnings.append(f"charge tables show different dates: {sorted(d.strftime('%m/%d/%Y') for d in found_dates)}")
    date = max(found_dates) if found_dates else None
    if date is None:
        warnings.append("no effective date found")

    # Rates should be the same in every table
    first, *others = SIZES
    for metric, (rate, _) in tables[first].items():
        for kwh in others:
            other = tables[kwh].get(metric, (None, None))[0]
            if rate is not None and other is not None and abs(rate - other) > 1e-9:
                warnings.append(f"rate for '{metric}' differs: {rate} ({first} kWh) vs {other} ({kwh} kWh)")

    # Parts must add up to the printed average bill
    for kwh, table in tables.items():
        if "avg_res_bill_$" in table:
            total = sum(table[m][1] for m in BILL_PARTS if m in table)
            printed = table["avg_res_bill_$"][1]
            if abs(total - printed) > 0.02:
                warnings.append(
                    f"{kwh} kWh: items add up to {total:.2f} but the page shows an "
                    f"average bill of {printed:.2f}"
                )

    rows = []
    for metric, order, _, _ in METRICS:
        rate = next((tables[k][metric][0] for k in SIZES if metric in tables[k]), None)
        row = {
            'date':       date.strftime('%m/%d/%Y') if date else '',
            'metric':     metric,
            'rate':       '' if rate is None else rate,
            'bill_order': order,
        }
        for kwh, col in zip(SIZES, CHARGE_COLS):
            row[col] = tables[kwh][metric][1] if metric in tables[kwh] else ''
        rows.append(row)
    return date, rows, warnings


def write_csv(all_rows):
    OUTPUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_FILE, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=HEADER_ROW)
        writer.writeheader()
        writer.writerows(all_rows)


def main():
    if SCRIPT_DIR.name != "scripts" or not INPUT_FOLDER.is_dir():
        sys.exit(
            f"Expected this script in {ISLAND}/ecrc/scripts/ with a res_bill/ "
            f"folder next to scripts/.\n  Script is in: {SCRIPT_DIR}\n"
            f"  Looked for:   {INPUT_FOLDER}"
        )

    pdfs = sorted(INPUT_FOLDER.glob("*_res_bill.pdf"))
    if not pdfs:
        print(f"No *_res_bill.pdf files found in:\n  {INPUT_FOLDER}")
        return

    print(f"Found {len(pdfs)} PDF file(s).\n")
    all_rows, problem_files = [], []

    for pdf in pdfs:
        print(f"Processing: {pdf.name}")
        try:
            date, rows, warnings = parse_pdf(pdf)
            date_s = date.strftime('%m/%d/%Y') if date else 'unknown'
            print(f"  Date: {date_s}  |  {len(rows)} rows")
            for w in warnings:
                print(f"  WARNING: {w}")
            if warnings:
                problem_files.append(pdf.name)
            all_rows.extend(rows)
        except Exception as e:
            print(f"  ERROR: {e}")
            problem_files.append(pdf.name)

    if not all_rows:
        sys.exit("No data extracted.")

    all_rows.sort(key=lambda r: (datetime.strptime(r['date'], '%m/%d/%Y') if r['date'] else datetime.min,
                                 r['bill_order']))
    write_csv(all_rows)
    print(f"\n{len(all_rows)} rows written to:\n  {OUTPUT_FILE}")

    if problem_files:
        sys.exit(
            f"\n{len(problem_files)} file(s) had warnings or errors: {', '.join(problem_files)}\n"
            f"Check them before running {NEXT_SCRIPT}."
        )
    print("All checks passed.")


if __name__ == "__main__":
    main()
