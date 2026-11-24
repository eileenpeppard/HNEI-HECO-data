"""
Extract the "Renewable Portfolio Standard Status Report" table from Hawaiian Electric's
annual RPS reports (heco_YYYY_rps_report.pdf) into a long-format CSV.

Output columns: date, utility, source, generation_mwh
  - date:    December 31 of the report year (YYYY-MM-DD)
  - utility: heco (O'ahu), helco (Hawai'i), meco (Maui County)
  - source:  row label from the table, snake_case
  - generation_mwh: net megawatt hours

The consolidated TOTAL column and the prior-year TOTAL column are not collected, and the
RPS PERCENTAGE rows are skipped. total_fossil_fuel = total_generation - total_renewable
(only for years whose table reports TOTAL GENERATION, i.e. 2022 onward).

Several reports are scanned, so the OCR text has misread separators (e.g. "2.134,587",
"274 167"). Values are placed by x position and every row and column is checked against
the table's own totals. If any check fails, the mismatches are printed and no CSV is
written.

Reads PDFs from ..\inputs and writes ..\csv_output\rps_status_report.csv.

Usage: py scripts\1_get_rps_data.py [YEAR ...]
  (default: every heco_YYYY_rps_report.pdf in inputs\; _revised copies are not read)
"""

import re
import sys
from pathlib import Path

import pandas as pd
import pdfplumber

BASE_DIR = Path(__file__).resolve().parent.parent  # rps_annual_reports\
INPUT_DIR = BASE_DIR / "inputs"
OUTPUT_DIR = BASE_DIR / "csv_output"
OUTPUT_FILE = OUTPUT_DIR / "rps_status_report.csv"

UTILITIES = ["heco", "helco", "meco"]
COLUMNS = UTILITIES + ["total", "prior_total"]

# Row label prefix (lowercase) -> source name. Checked in order, so "total generation"
# must come before the bare "total" row.
ROW_LABELS = [
    ("biomass", "biomass_solid_waste"),
    ("geothermal", "geothermal"),
    ("photovo", "photovoltaic_and_solar_thermal"),
    ("hydro", "hydro"),
    ("wind", "wind"),
    ("biofue", "biofuels"),  # 2016 OCR reads "Biofue Is"
    ("customer", "customer_sited_grid_connected"),
    ("total generation", "total_generation"),
    ("total sale", "total_sales"),
    ("subtotal", None),  # 2015 report
    ("rps", None),
    ("(not counting", None),
    ("water heating", None),
    ("total", "total_renewable"),
]
RESOURCE_ROWS = [src for _, src in ROW_LABELS[:7]]

# Values the OCR gets wrong, read by eye from the scanned page image.
# {year: {source: {column: value}}}
CORRECTIONS = {
    2020: {
        # OCR word boxes span two columns, so the TOTAL lands in the prior-year column
        "geothermal": {"helco": 9_640, "total": 9_640, "prior_total": 0},
    },
    2021: {
        # OCR reads several 5s as 6s on this scan
        "biomass_solid_waste": {"heco": 366_365},
        "photovoltaic_and_solar_thermal": {"heco": 372_154},
        "wind": {"helco": 154_904, "meco": 272_054},
        "biofuels": {"helco": 46_485},
        "customer_sited_grid_connected": {"heco": 985_130},
        "total_sales": {"heco": 6_169_654},
    },
    2022: {
        # Prior-year column (not output); fixed so the cross-year check passes
        "photovoltaic_and_solar_thermal": {"prior_total": 390_353},
    },
}

NUMBER = re.compile(r"^[\d.,\-]+$")
LABEL_MAX_X = 250  # numbers left of this are footnote markers, not table values
MERGE_GAP = 5  # OCR splits like "274 167" are a few px apart; real columns are ~20+


def find_table_page(pdf):
    for page in pdf.pages:
        text = (page.extract_text() or "").lower()
        if "status report" in text and "net megawatt hours" in text:
            return page
    raise ValueError("status report table not found")


def group_lines(words):
    """Group words into lines by vertical position, top to bottom."""
    lines = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if lines and abs(w["top"] - lines[-1][0]["top"]) < 4:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def number_cells(line):
    """Numeric tokens on a line, with OCR-split neighbors merged. Returns [(x1, y, int)]."""
    tokens = [w for w in line if w["x0"] > LABEL_MAX_X and NUMBER.match(w["text"])]
    merged = []
    for w in tokens:
        # A split looks like a short leading digit group ("274" "167"); a leading "0" is
        # its own cell (a zero value next to the following column).
        prev = merged[-1]["text"] if merged else ""
        if (merged and w["x0"] - merged[-1]["x1"] < MERGE_GAP
                and re.fullmatch(r"[1-9]\d{0,2}", prev)):
            merged[-1] = {**merged[-1], "text": merged[-1]["text"] + w["text"], "x1": w["x1"]}
        else:
            merged.append(dict(w))
    return [(m["x1"], (m["top"] + m["bottom"]) / 2, int(re.sub(r"\D", "", m["text"])))
            for m in merged]


def label_for(line):
    text = " ".join(w["text"] for w in line if w["x0"] < LABEL_MAX_X).lower()
    for prefix, source in ROW_LABELS:
        if text.startswith(prefix):
            return prefix, source
    return None


def parse_table(page):
    """Return {source: {column: value}} for one report's status table."""
    labels = []  # (y center, source or None for skipped rows)
    cells = []  # (x1, y center, value)
    in_table = False
    for line in group_lines(page.extract_words()):
        text = " ".join(w["text"] for w in line).lower()
        if text.startswith("electrical energy generated"):
            in_table = True  # skip title/header numbers such as the years
            continue
        if not in_table:
            continue
        if line[0]["text"] == "1" and len(line) > 1 and line[1]["text"].lower() == "renewable":
            break  # footnotes
        label = label_for(line)
        if label:
            labels.append(((line[0]["top"] + line[0]["bottom"]) / 2, label[1]))
        cells.extend(number_cells(line))

    # Scanned pages put numbers a little above or below their label, so attach each
    # number to the vertically nearest label rather than to the text line it is on.
    rows = {}
    for x, y, value in cells:
        dist, source = min((abs(ly - y), src) for ly, src in labels)
        if source:
            rows.setdefault(source, []).append((dist, x, value))

    # The renewable TOTAL row has all five columns filled; use it to locate them.
    col_x = []
    for _, x, _ in sorted(rows["total_renewable"]):
        if all(abs(x - cx) > 10 for cx in col_x):
            col_x.append(x)
    col_x.sort()
    if len(col_x) != len(COLUMNS):
        raise ValueError(f"expected {len(COLUMNS)} columns in TOTAL row, got {col_x}")

    table = {}
    for source, row_cells in rows.items():
        values = {}
        # Nearest-to-label first, so stray scan marks lose to the real value.
        for _, x, value in sorted(row_cells):
            col = COLUMNS[min(range(len(col_x)), key=lambda i: abs(col_x[i] - x))]
            values.setdefault(col, value)
        table[source] = values
    return table


TOLERANCE = 3  # the reports' own totals are off by 1-2 MWh from rounding


def check_table(year, table):
    problems = []
    for source, values in table.items():
        island_sum = sum(values.get(u, 0) for u in UTILITIES)
        if values.get("total") is None or abs(island_sum - values["total"]) > TOLERANCE:
            problems.append(f"{source}: islands sum {island_sum:,} != total {values.get('total')}")
    for col in UTILITIES + ["total", "prior_total"]:
        resource_sum = sum(table.get(src, {}).get(col, 0) for src in RESOURCE_ROWS)
        reported = table["total_renewable"].get(col)
        if reported is None or abs(resource_sum - reported) > TOLERANCE:
            problems.append(f"{col}: resources sum {resource_sum:,} != TOTAL {reported}")
    for p in problems:
        print(f"  CHECK FAILED {year} {p}")
    return not problems


def main(years):
    # Remove any earlier CSV first, so a failed run can't leave an old one to be uploaded.
    OUTPUT_FILE.unlink(missing_ok=True)

    records = []
    totals_by_year = {}
    all_ok = True
    for year in years:
        path = INPUT_DIR / f"heco_{year}_rps_report.pdf"
        with pdfplumber.open(path) as pdf:
            table = parse_table(find_table_page(pdf))
        for source, fixes in CORRECTIONS.get(year, {}).items():
            table[source].update(fixes)
        ok = check_table(year, table)
        print(f"{path.name}: {len(table)} rows, checks {'passed' if ok else 'FAILED'}")
        all_ok = all_ok and ok
        totals_by_year[year] = table

        date = f"{year}-12-31"
        for source, values in table.items():
            for utility in UTILITIES:
                if utility in values:
                    records.append((date, utility, source, values[utility]))
        if "total_generation" in table:
            for utility in UTILITIES:
                fossil = table["total_generation"][utility] - table["total_renewable"][utility]
                records.append((date, utility, "total_fossil_fuel", fossil))

    # Cross-check each year's TOTAL column against the next report's prior-year column.
    for year in years:
        nxt = totals_by_year.get(year + 1)
        if not nxt:
            continue
        for source, values in totals_by_year[year].items():
            prior = nxt.get(source, {}).get("prior_total")
            if prior is not None and prior != values.get("total"):
                print(f"  CHECK FAILED {year} {source}: total {values.get('total')} "
                      f"!= {year + 1} report prior-year {prior}")
                all_ok = False

    if not all_ok:
        sys.exit(
            "Checks failed; CSV not written. Compare the flagged values with the PDF, then "
            "add fixes to CORRECTIONS (OCR misreads) or ROW_LABELS (new/renamed rows)."
        )

    df = pd.DataFrame(records, columns=["date", "utility", "source", "generation_mwh"])
    OUTPUT_DIR.mkdir(exist_ok=True)
    df.to_csv(OUTPUT_FILE, index=False)
    print(f"Wrote {len(df)} rows to {OUTPUT_FILE}")


def input_years():
    """Years of the heco_YYYY_rps_report.pdf files in inputs\\ (revised copies excluded)."""
    years = []
    for pdf in INPUT_DIR.glob("heco_*_rps_report.pdf"):
        match = re.fullmatch(r"heco_(\d{4})_rps_report\.pdf", pdf.name)
        if match:
            years.append(int(match.group(1)))
    return sorted(years)


if __name__ == "__main__":
    years = [int(y) for y in sys.argv[1:]] or input_years()
    if not years:
        sys.exit(f"No heco_YYYY_rps_report.pdf files in {INPUT_DIR}")
    main(years)
