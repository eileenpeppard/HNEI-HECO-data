"""
5.1_get_ecrc_res_bill_data_maui.py

Extract rate and charge data from Maui Electric (Maui Division) residential
bill pages and write them to a CSV for 5.2_upload_ecrc_res_bill_maui.py.

Reads every *_res_bill.pdf in ecrc/res_bill/ (made by
00_extract_ecrc_res_bill_page_maui.py) and writes
ecrc/res_bill/csv_output/res_bill_history.csv fresh each run (overwriting any
previous run), so rerunning never duplicates rows.

Columns (same as oahu and big_island res_bill_detail):
    date, metric, rate, charge$_@500kwh, charge$_@600kwh, bill_order

HOW THE PAGE IS READ
The Maui page is read line by line from its text, matching each line by its
label (e.g. "Energy Cost Recovery"), not by row position. Row positions are
not reliable on this page:
  - the 600 kWh table has a "Renewable Energy Infrastructure Cost Recovery
    Provision" row that the 500 kWh table does not, so the two tables have
    different row counts;
  - the item order differs from the HECO (Oahu) and HELCO (Big Island) pages.

Each line looks like:
    <label> <unit> <old rate> <new rate> <old charge> <new charge> <difference>
and only the NEW (current month) rate and charge are kept.

CHECKS (printed as WARNING, nothing is silently skipped)
  - every expected item was found in each table;
  - the rate printed in the 500 and 600 kWh tables agree;
  - Total Base Charges + every adjustment = the Avg Residential Bill printed
    on the page (within 2 cents), separately for 500 and 600 kWh.
If any check fails, the CSV is still written so you can inspect it, but the
script ends with an error message -- don't upload until it's resolved.

Requirements:
    pip install pdfplumber

Usage:
    python 5.1_get_ecrc_res_bill_data_maui.py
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
SCRIPT_DIR   = Path(__file__).resolve().parent
ECRC_DIR     = SCRIPT_DIR.parent
INPUT_FOLDER = ECRC_DIR / "res_bill"
OUTPUT_FILE  = INPUT_FOLDER / "csv_output" / "res_bill_history.csv"

HEADER_ROW = ['date', 'metric', 'rate', 'charge$_@500kwh', 'charge$_@600kwh', 'bill_order']

# ── Metric definitions ────────────────────────────────────────────────────────
# (metric_key, bill_order, line label regex, kind, in_500_table)
#   kind 'rate'  : line has 5 numbers: old rate, new rate, old charge, new charge, diff
#   kind 'total' : line has 3 numbers: old charge, new charge, diff
#   kind 'avg'   : line has 2 numbers: old charge, new charge
# Metric names match the Oahu script where the item is the same.
# bill_order follows the order of the 600 kWh table on the Maui page.
METRICS = [
    ("base_fuel/energy_charge_cents/kwh",               1, r"Base Fuel/Energy Charge",        "rate",  True),
    ("non_fuel_energy_charge_first_350kwh_cents/kwh",   2, r"First 350 kWhr",                 "rate",  True),
    ("non_fuel_energy_charge_next_850kwh_cents/kwh",    3, r"Next 850 kWhr",                  "rate",  True),
    ("customer_charge_$",                               4, r"Customer Charge",                "rate",  True),
    ("total_base_charges_$",                            5, r"Total Base Charges",             "total", True),
    ("rba_rate_adjustment_%_except_ecrc",               6, r"RBA Rate Adjustment",            "rate",  True),
    ("pbf_surcharge_cents/kwh",                         7, r"PBF Surcharge",                  "rate",  True),
    ("renewable_energy_infra_cost_recovery_cents/kwh",  8, r"Recovery Provision",             "rate",  False),
    ("solarsaver_adjustment_cents/kwh",                 9, r"SolarSaver Adjustment",          "rate",  True),
    ("refund_of_2018_interim_%_on_base",               10, r"Refund of 2018 Interim",         "rate",  True),
    ("purchased_power_adjustment_cents/kwh",           11, r"Purchased Power Adjustment",     "rate",  True),
    ("energy_cost_recovery_cents/kwh",                 12, r"Energy Cost Recovery",           "rate",  True),
    ("dsm_adjustment_cents/kwh",                       13, r"DSM Adjustment",                 "rate",  True),
    ("green_infrastructure_fee_$",                     14, r"Green Infrastructure Fee",       "rate",  True),
    ("avg_res_bill_$",                                 15, r"Avg Residential Bill at \d+ kwh", "avg",  True),
]
EXPECTED_COUNTS = {"rate": 5, "total": 3, "avg": 2}

# Items that add up to the average bill (everything except the base-rate
# components, which are already inside Total Base Charges)
BILL_PARTS = [
    "total_base_charges_$", "rba_rate_adjustment_%_except_ecrc", "pbf_surcharge_cents/kwh",
    "renewable_energy_infra_cost_recovery_cents/kwh", "solarsaver_adjustment_cents/kwh",
    "refund_of_2018_interim_%_on_base", "purchased_power_adjustment_cents/kwh",
    "energy_cost_recovery_cents/kwh", "dsm_adjustment_cents/kwh", "green_infrastructure_fee_$",
]

# Numbers with a decimal point, optional minus / parentheses / % / trailing dot.
# Whole numbers (e.g. the "500" in "at 500 kwh", the "2018" in a label) have no
# decimal point and are ignored.
NUM_RE  = re.compile(r"\(?-?\d[\d,]*\.\d+\)?%?\.?")
# Dates are usually 01/01/22, but some filings (e.g. Jan 2022) use 01-01-22.
DATE_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b")
# The PDF sometimes splits a number with a space, e.g. "11.50" comes out as
# "1 1.50". Rejoin a lone digit that is directly followed by a decimal number.
SPLIT_NUM_RE = re.compile(r"(?<![\d.,])(\d) (\d{1,3}\.\d+)")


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
    """Read one charge table (500 or 600 kWh). Returns (date, {metric: (rate, charge)})."""
    date = None
    for line in lines:
        if DATE_RE.search(line) and "effective date" not in line.lower():
            date = latest_date(line)
            break

    found = {}
    for metric, _, label, kind, in_500 in METRICS:
        if kwh == 500 and not in_500:
            continue
        pattern = re.compile(rf"^{label}\b", re.IGNORECASE)
        matches = [l for l in lines if pattern.search(l.strip())]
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

    split_at = next((i for i, l in enumerate(lines) if re.search(r"at 600 Kwh", l, re.I)
                     and "Charge" in l), None)
    if split_at is None:
        raise ValueError("Could not find the 'Charge ($) at 600 Kwh' table")

    warnings: list[str] = []
    date_500, t500 = parse_section(lines[:split_at], 500, warnings)
    date_600, t600 = parse_section(lines[split_at:], 600, warnings)

    date = date_500 or date_600
    if date_500 and date_600 and date_500 != date_600:
        warnings.append(f"500 and 600 kWh tables show different dates: {date_500:%m/%d/%Y} vs {date_600:%m/%d/%Y}")
    if date is None:
        warnings.append("no effective date found")

    # Rates should be the same in both tables
    for metric in t500:
        r500, r600 = t500[metric][0], t600.get(metric, (None, None))[0]
        if r500 is not None and r600 is not None and abs(r500 - r600) > 1e-9:
            warnings.append(f"rate for '{metric}' differs: {r500} (500 kWh) vs {r600} (600 kWh)")

    # Parts must add up to the printed average bill
    for kwh, table in ((500, t500), (600, t600)):
        if "avg_res_bill_$" in table:
            total = sum(table[m][1] for m in BILL_PARTS if m in table)
            printed = table["avg_res_bill_$"][1]
            if abs(total - printed) > 0.02:
                warnings.append(
                    f"{kwh} kWh: items add up to {total:.2f} but the page shows an "
                    f"average bill of {printed:.2f}"
                )

    rows = []
    for metric, order, _, _, _ in METRICS:
        rate = t600.get(metric, t500.get(metric, (None, None)))[0]
        rows.append({
            'date':            date.strftime('%m/%d/%Y') if date else '',
            'metric':          metric,
            'rate':            '' if rate is None else rate,
            'charge$_@500kwh': '' if metric not in t500 else t500[metric][1],
            'charge$_@600kwh': '' if metric not in t600 else t600[metric][1],
            'bill_order':      order,
        })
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
            "Expected this script in maui/ecrc/scripts/ with a res_bill/ "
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
            "Check them before running 5.2_upload_ecrc_res_bill_maui.py."
        )
    print("All checks passed.")


if __name__ == "__main__":
    main()
