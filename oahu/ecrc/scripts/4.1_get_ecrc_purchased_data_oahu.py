"""
get_ecrc_purchased_data_oahu.py

End-to-end pipeline for HECO ECRC "purchased energy component" filings.
Replaces the old purchased_1 / purchased_2 / purchased_3 scripts with a
single run:

  1. extract_all()  - parse each purchased_component PDF into a per-filing
                       long table (date, section, line, erc_name, value).
  2. combine()       - stack all per-filing tables into one.
  3. process()       - pair each ERC's price with its % of purchased energy
                       per date, and clean.

Plant names are read from the PDF itself, row by row, NOT looked up by line
number. HECO renumbers lines and adds plants from time to time (e.g. the
December 2026 filing moved PAR Hawaii On Peak from line 48 to 47 and replaced
"Unused" with AES Mountain View Solar / Waiawa Phase 2 Solar), so a fixed
line-number template attaches values to the wrong plants.

Which block a row belongs to comes from the section headers in the PDF:
  "PURCHASED ENERGY PRICE - ..."   -> price (cents/kWh)
  "PURCHASED ENERGY KWH MIX - ..." -> % of purchased
A block ends at the next header or at a "Subtotal"/"Total" row.

Usage:
    python 4.1_get_ecrc_purchased_data_oahu.py                  # run all steps
    python 4.1_get_ecrc_purchased_data_oahu.py --no-intermediate # skip writing per-stage debug CSVs

Intermediate CSVs (one per PDF, plus the combined table) are written to
csv_output/_intermediate/ for debugging a specific filing.
The final result is always csv_output/purchased_energy.csv.

It also writes csv_output/erc_list_from_filing.csv: every ERC in the output
with fossil/renewable (from the section header it sits under),
price_included_in_erc_filing ('no' when the price is 0) and erc_group
(see deduce_erc_group). 4.2 inserts the ones missing from oahu.erc_list.
"""

import argparse
import re
import statistics
from datetime import datetime
from pathlib import Path

import pdfplumber
import pandas as pd

# -------------------------------------------------
# PATHS
# -------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent / "purchased_component"
ERC_LIST_CSV = BASE_DIR / "erc_list.csv"
OUTPUT_DIR = BASE_DIR / "csv_output"
INTERMEDIATE_DIR = OUTPUT_DIR / "_intermediate"
FINAL_CSV = OUTPUT_DIR / "purchased_energy.csv"
# One row per ERC in this run, classified from the filing; 4.2 inserts the
# ones not yet in oahu.erc_list
ERC_LIST_FROM_FILING_CSV = OUTPUT_DIR / "erc_list_from_filing.csv"
ERC_LIST_COLUMNS = ["erc_name", "fossil/renewable", "price_included_in_erc_filing", "erc_group"]

EXTRACT_COLUMNS = ["date", "section", "fuel_type", "line", "erc_name", "value"]

# -------------------------------------------------
# REGEX HELPERS
# -------------------------------------------------
float_pattern = re.compile(r'^[+-]?\d+\.\d+$')
line_id_pattern = re.compile(r'^\d+(\.\d+)?[A-Za-z]?$')

# Section headers in the left-hand "PURCHASED ENERGY COMPONENT" box
PRICE_HEADER = "PURCHASED ENERGY PRICE"
PCT_HEADER = "PURCHASED ENERGY KWH MIX"

# Rows inside a price/% block that end the list of plants
END_OF_BLOCK_PREFIXES = ("SUBTOTAL", "TOTAL")

# Horizontal positions (PDF points) of the left box's line-number column
LINE_ID_X_MIN = 60
LINE_ID_X_MAX = 80
# Words whose vertical centres are this close belong to the same printed row
ROW_Y_TOLERANCE = 2.5


def mid_y(w):
    return (w["top"] + w["bottom"]) / 2.0


def extract_effective_date(text: str) -> str:
    """
    Extracts:  'Effective Date  - September 1, 2025'
    Returns:   '2025-09-01'
    """
    pat = re.compile(
        r"Effective\s+Date\s*-\s*([A-Za-z]+\s+\d{1,2},\s+\d{4})",
        re.IGNORECASE,
    )
    m = pat.search(text)
    if not m:
        return "Unknown_Date"

    raw = m.group(1).strip()
    try:
        dt = datetime.strptime(raw, "%B %d, %Y")
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return "Unknown_Date"


def group_rows(words: list[dict]) -> list[list[dict]]:
    """Group words into printed rows by vertical position, top to bottom."""
    rows: list[list[dict]] = []
    for w in sorted(words, key=mid_y):
        if rows and abs(mid_y(w) - mid_y(rows[-1][0])) <= ROW_Y_TOLERANCE:
            rows[-1].append(w)
        else:
            rows.append([w])
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


# ============================================================================
# STEP 1: EXTRACT (one long DataFrame per PDF)
# ============================================================================
def extract_one_pdf(pdf_path: Path) -> pd.DataFrame:
    """
    Read every numbered row of the left-hand PURCHASED ENERGY COMPONENT box.

    Returns columns: date, section ('price', 'pct' or 'other'), line,
    erc_name, value. 'other' rows (subtotals, composite costs, lines 88-100)
    are kept only so the intermediate CSV shows everything that was read.
    """
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[0]
        raw_text = page.extract_text() or ""
        words = page.extract_words(
            x_tolerance=1,
            y_tolerance=3,
            keep_blank_chars=False,
        )

    effective_date = extract_effective_date(raw_text)
    print(f"  Effective Date = {effective_date}")

    # ---- Locate the left box's value column ----
    decimal_words = [w for w in words if float_pattern.match(w["text"])]
    left_xs = [w["x0"] for w in decimal_words if 100 < w["x0"] < 400]
    if not left_xs:
        print("  Left numeric column not found; no data extracted.")
        return pd.DataFrame(columns=EXTRACT_COLUMNS)

    left_val_x = statistics.mean(left_xs)
    tolerance_x = 20
    value_words = [w for w in decimal_words if abs(w["x0"] - left_val_x) <= tolerance_x]
    value_col_left = min(w["x0"] for w in value_words)
    value_ids = {id(w) for w in value_words}

    # Only words in the left box: everything up to the end of the value column
    value_col_right = max(w["x1"] for w in value_words)
    left_words = [w for w in words if w["x0"] < value_col_right and w["x0"] >= LINE_ID_X_MIN]

    # ---- Walk the rows top to bottom ----
    records: list[dict] = []
    section = None          # 'price', 'pct', 'other' or None (before first header)
    fuel_type = None        # 'Fossil' / 'Renewable', from the section header
    last_base_name = ""     # e.g. 'HRRV', for rows printed as '- Off Peak'

    for row in group_rows(left_words):
        first = row[0]
        has_id = (
            LINE_ID_X_MIN <= first["x0"] <= LINE_ID_X_MAX
            and line_id_pattern.match(first["text"])
        )
        rest = row[1:] if has_id else row

        values = [w["text"] for w in rest if id(w) in value_ids]
        name_words = [w["text"] for w in rest if id(w) not in value_ids and w["x1"] <= value_col_left]
        name = " ".join(name_words).strip()
        value = values[-1] if values else None

        if not has_id:
            upper = name.upper()
            if upper.startswith(PRICE_HEADER) or upper.startswith(PCT_HEADER):
                section = "price" if upper.startswith(PRICE_HEADER) else "pct"
                fuel_type = (
                    "Fossil" if "FOSSIL" in upper
                    else "Renewable" if "RENEWABLE" in upper
                    else None
                )
                last_base_name = ""
                continue
            if section in ("price", "pct") and name and value is not None:
                # Plant row whose line number is missing from the PDF
                # (e.g. Kawailoa PV in the April 2026 filing) -- keep it
                pass
            else:
                if value is not None and records and records[-1]["value"] is None:
                    # Continuation line holding the value of the row above (e.g. line 88)
                    records[-1]["value"] = value
                continue

        if section is None:
            continue  # rows above the first section header (dates etc.)

        line_id = first["text"] if has_id else ""

        if section in ("price", "pct"):
            if name.upper().startswith(END_OF_BLOCK_PREFIXES):
                section = "other"
            elif name.startswith("-"):
                # Name printed without the plant, e.g. '- Off Peak' under 'HRRV - On Peak'
                name = f"{last_base_name} {name}".strip()
            elif name:
                last_base_name = name.split(" - ")[0].strip()

        if not name and value is None:
            continue  # blank numbered row (e.g. lines 52, 72)

        records.append({
            "date": effective_date,
            "section": section,
            "fuel_type": fuel_type if section in ("price", "pct") else None,
            "line": line_id,
            "erc_name": name,
            "value": value,
        })

    df_out = pd.DataFrame(records, columns=EXTRACT_COLUMNS)
    n_price = (df_out["section"] == "price").sum()
    n_pct = (df_out["section"] == "pct").sum()
    print(f"  Read {n_price} price rows and {n_pct} % rows")
    return df_out


def extract_all(pdf_folder: Path, keep_intermediate: bool) -> dict[str, pd.DataFrame]:
    """Extract every purchased_component PDF in pdf_folder into DataFrames."""
    pdf_names = sorted(
        f.name for f in pdf_folder.glob("*.pdf")
        if "purchased_component" in f.name.lower()
    )

    dfs: dict[str, pd.DataFrame] = {}
    for pdf_name in pdf_names:
        pdf_path = pdf_folder / pdf_name
        print(f"\nProcessing: {pdf_name}")
        df_out = extract_one_pdf(pdf_path)

        base = Path(pdf_name).stem
        dfs[base] = df_out

        if keep_intermediate:
            INTERMEDIATE_DIR.mkdir(parents=True, exist_ok=True)
            out_path = INTERMEDIATE_DIR / f"purchased_{base}.csv"
            df_out.to_csv(out_path, index=False, encoding="cp1252")
            print(f"  Saved intermediate: {out_path}")

    return dfs


# ============================================================================
# STEP 2: COMBINE (stack all filings)
# ============================================================================
def combine(dfs: dict[str, pd.DataFrame], keep_intermediate: bool) -> pd.DataFrame:
    print("\n" + "=" * 80)
    print("COMBINING EXTRACTED FILINGS")
    print("=" * 80)

    if not dfs:
        raise RuntimeError("No extracted filings to combine.")

    df_combined = pd.concat([dfs[b] for b in sorted(dfs)], ignore_index=True)
    dates = sorted(df_combined["date"].unique())
    print(f"Combined {len(dfs)} filing(s), {len(dates)} effective date(s)")

    with_values = df_combined[
        df_combined["section"].isin(["price", "pct"]) & df_combined["value"].notna()
    ]
    dup = with_values.duplicated(subset=["date", "section", "erc_name"], keep=False)
    if dup.any():
        print("WARNING: same ERC name appears twice in one block for these rows:")
        print(with_values[dup].to_string(index=False))

    if keep_intermediate:
        INTERMEDIATE_DIR.mkdir(parents=True, exist_ok=True)
        combined_path = INTERMEDIATE_DIR / "combined_purchased_data.csv"
        df_combined.to_csv(combined_path, index=False, encoding="cp1252")
        print(f"Saved intermediate: {combined_path}")

    print(f"Combined dimensions: {df_combined.shape[0]} rows x {df_combined.shape[1]} columns")
    return df_combined


# ============================================================================
# STEP 3: PROCESS (pair price with %, clean)
# ============================================================================
def process(df: pd.DataFrame) -> pd.DataFrame:
    print("\n" + "=" * 80)
    print("PROCESSING PURCHASED ENERGY DATA")
    print("=" * 80)

    df = df.copy()
    df["erc_name"] = df["erc_name"].str.strip()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")

    # ---- Price data ----
    df_price = df[(df["section"] == "price") & df["value"].notna()]
    df_price = df_price.rename(columns={"value": "price_cents_per_kwh"})
    df_price = df_price[["date", "erc_name", "price_cents_per_kwh"]]
    print(f"Price records: {len(df_price)}")

    # ---- Percentage data ----
    df_pct = df[(df["section"] == "pct") & df["value"].notna()]
    df_pct = df_pct.rename(columns={"value": "%_of_purchased"})
    df_pct = df_pct[["date", "erc_name", "%_of_purchased"]]
    print(f"Percentage records: {len(df_pct)}")

    # ---- Report names that appear in only one block ----
    price_keys = set(zip(df_price["date"], df_price["erc_name"]))
    pct_keys = set(zip(df_pct["date"], df_pct["erc_name"]))
    for label, keys in (("a price but no %", price_keys - pct_keys),
                        ("a % but no price", pct_keys - price_keys)):
        if keys:
            print(f"NOTE: dropped {len(keys)} row(s) with {label}:")
            for d, n in sorted(keys):
                print(f"  - {d}  '{n}'")

    # ---- Join ----
    df_final = pd.merge(df_price, df_pct, on=["erc_name", "date"], how="inner")
    df_final = df_final[["erc_name", "date", "price_cents_per_kwh", "%_of_purchased"]]
    df_final = df_final.sort_values(["date", "erc_name"]).reset_index(drop=True)
    print(f"Joined data: {len(df_final)} records")

    # ---- Clean up: drop 'Unused' rows that are zero or null ----
    price_empty = df_final["price_cents_per_kwh"].isna() | (df_final["price_cents_per_kwh"] == 0)
    pct_empty = df_final["%_of_purchased"].isna() | (df_final["%_of_purchased"] == 0)

    rows_before = len(df_final)
    df_final = df_final[
        ~(
            (df_final["erc_name"].str.upper() == "UNUSED")
            & price_empty
            & pct_empty
        )
    ]
    print(f"Removed {rows_before - len(df_final)} 'Unused' rows with zero or null values")

    return df_final


def deduce_erc_group(erc_name: str) -> str:
    """
    Group = plant name without its time-of-use / contract suffix, matching the
    existing groups in erc_list:
        'HRRV - Off Peak (excess)'                -> 'HRRV'
        'PAR Hawaii - On Peak'                    -> 'PAR Hawaii'
        'IES Downstream (fka Chevron) - Off Peak' -> 'IES Downstream'
        'Waiawa Phase 2 Solar'                    -> 'Waiawa Phase 2 Solar'
    """
    base = erc_name.split(" - ")[0]
    base = re.sub(r"\s*\([^)]*\)", "", base).strip()
    return base or erc_name.strip()


def build_erc_list(df_combined: pd.DataFrame, df_final: pd.DataFrame) -> pd.DataFrame:
    """
    Classify every ERC in the final output, from the filing itself:
      fossil/renewable             - FOSSIL / RENEWABLE section header it sits under
      price_included_in_erc_filing - 'yes' if any price > 0, 'no' if the price is 0
      erc_group                    - deduce_erc_group()
    """
    fuel = (
        df_combined[df_combined["section"].isin(["price", "pct"]) & df_combined["fuel_type"].notna()]
        .assign(erc_name=lambda d: d["erc_name"].str.strip())
        .sort_values("date")
        .groupby("erc_name")["fuel_type"]
        .last()                      # most recent filing wins
    )
    max_price = df_final.groupby("erc_name")["price_cents_per_kwh"].max()

    df_list = pd.DataFrame({"erc_name": sorted(df_final["erc_name"].unique())})
    df_list["fossil/renewable"] = df_list["erc_name"].map(fuel)
    df_list["price_included_in_erc_filing"] = df_list["erc_name"].map(
        lambda n: "yes" if max_price.get(n, 0) > 0 else "no"
    )
    df_list["erc_group"] = df_list["erc_name"].map(deduce_erc_group)
    return df_list[ERC_LIST_COLUMNS]


def compare_with_erc_list(df_final: pd.DataFrame, df_erc_from_filing: pd.DataFrame) -> None:
    print("\n" + "=" * 80)
    print("COMPARING ERC NAMES WITH REFERENCE LIST")
    print("=" * 80)

    try:
        df_erc_list = pd.read_csv(ERC_LIST_CSV, encoding="cp1252")
    except FileNotFoundError:
        print(f"ERC list file not found: {ERC_LIST_CSV}")
        return

    print(f"Loaded ERC list: {len(df_erc_list)} reference names")

    names_in_data = set(df_final["erc_name"].str.strip().unique())
    names_in_list = set(df_erc_list["erc_name"].str.strip().unique())

    names_not_in_list = names_in_data - names_in_list
    names_not_in_data = names_in_list - names_in_data

    if names_not_in_list:
        print(f"\nWARNING: {len(names_not_in_list)} names in DATA but NOT in reference list:")
        for name in sorted(names_not_in_list):
            print(f"  - '{name}'")
        print("\nThese will be added to oahu.erc_list (and erc_list.csv) by 4.2 as:")
        new_rows = df_erc_from_filing[df_erc_from_filing["erc_name"].isin(names_not_in_list)]
        print(new_rows.to_string(index=False))
    else:
        print("\nAll names in data are in the reference list")

    if names_not_in_data:
        print(f"\nINFO: {len(names_not_in_data)} names in REFERENCE LIST but not in data:")
        for name in sorted(names_not_in_data):
            print(f"  - '{name}'")
    else:
        print("\nAll reference names appear in the data")

    if names_in_data == names_in_list:
        print("\nPERFECT MATCH: All names match exactly!")


# ============================================================================
# MAIN
# ============================================================================
def main():
    parser = argparse.ArgumentParser(description="Extract, combine, and process HECO purchased energy filings.")
    parser.add_argument(
        "--no-intermediate",
        action="store_true",
        help="Skip writing per-PDF and combined debug CSVs to csv_output/_intermediate/",
    )
    args = parser.parse_args()
    keep_intermediate = not args.no_intermediate

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    dfs = extract_all(BASE_DIR, keep_intermediate)
    df_combined = combine(dfs, keep_intermediate)
    df_final = process(df_combined)

    df_final.to_csv(FINAL_CSV, index=False, encoding="cp1252")
    print(f"\nOutput saved to: {FINAL_CSV}")
    print(f"Final dimensions: {df_final.shape[0]} rows x {df_final.shape[1]} columns")
    print(f"Date range: {df_final['date'].min()} to {df_final['date'].max()}")
    print(f"Unique ERC names: {df_final['erc_name'].nunique()}")

    df_erc_from_filing = build_erc_list(df_combined, df_final)
    df_erc_from_filing.to_csv(ERC_LIST_FROM_FILING_CSV, index=False, encoding="cp1252")
    print(f"ERC classifications saved to: {ERC_LIST_FROM_FILING_CSV}")

    compare_with_erc_list(df_final, df_erc_from_filing)

    print("\n" + "=" * 80)
    print("PIPELINE COMPLETE")
    print("=" * 80)


if __name__ == "__main__":
    main()
