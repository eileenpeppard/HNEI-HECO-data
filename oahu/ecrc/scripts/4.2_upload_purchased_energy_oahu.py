#!/usr/bin/env python3
"""
4.2_upload_purchased_energy_oahu.py

Uploads purchased_energy.csv into Postgres (oahu.purchased_energy) via a
single `psql \\copy` transaction.

New plants: 4.1 writes erc_list_from_filing.csv, one row per ERC in the
filing(s) with fossil/renewable, price_included_in_erc_filing and erc_group
already worked out from the PDF. This script reads the erc_names already in
oahu.erc_list and, in the same transaction as the purchased_energy upload,
inserts only the ERCs that are not there yet. After a successful upload those
rows are also appended to purchased_component\\erc_list.csv so 4.1's name
check stays in step with the database.

Connection info (host/db/user/password) is taken from the standard PG*
environment variables or ~/.pgpass -- nothing is hardcoded here.

On a successful upload, purchased_energy.csv and erc_list_from_filing.csv are
deleted and any source PDFs still sitting in purchased_component\\ are
archived to purchased_component\\processed_page\\. Each of the three
purchased_component upload scripts (4.2/4.4/4.6) deletes its own CSV;
whichever one runs last (i.e. when none of the three CSVs remain) archives the
PDFs and clears csv_output\\_intermediate\\. If the upload fails, nothing is
archived or deleted -- fix the problem and rerun.

Usage:
    python 4.2_upload_purchased_energy_oahu.py
"""

import csv
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PDF_DIR = Path(__file__).resolve().parent.parent / "purchased_component"
PROCESSED_DIR = PDF_DIR / "processed_page"
CSV_DIR = PDF_DIR / "csv_output"
INTERMEDIATE_DIR = CSV_DIR / "_intermediate"
ALL_PURCHASED_CSVS = [
    CSV_DIR / "purchased_energy.csv",
    CSV_DIR / "purchased_cost_components.csv",
    CSV_DIR / "purchased_composite.csv",
]

CSV_PATH = CSV_DIR / "purchased_energy.csv"
TABLE = "oahu.purchased_energy"
COLUMNS = 'erc_name, "date", price_cents_per_kwh, "%_of_purchased"'

# ERC reference list
ERC_FROM_FILING_CSV = CSV_DIR / "erc_list_from_filing.csv"   # written by 4.1
LOCAL_ERC_LIST_CSV = PDF_DIR / "erc_list.csv"
ERC_TABLE = "oahu.erc_list"
ERC_FIELDS = ["erc_name", "fossil/renewable", "price_included_in_erc_filing", "erc_group"]
ERC_COLUMNS = 'erc_name, "fossil/renewable", price_included_in_erc_filing, erc_group'
CSV_ENCODING = "cp1252"


def read_erc_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding=CSV_ENCODING) as f:
        return list(csv.DictReader(f))


def existing_erc_names_in_db() -> set[str]:
    """erc_names already in oahu.erc_list (read-only query)."""
    result = subprocess.run(
        ["psql", "hnei_heco", "-v", "ON_ERROR_STOP=1", "-At",
         "-c", f"SELECT erc_name FROM {ERC_TABLE};"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        sys.exit(
            f"Could not read {ERC_TABLE} (psql status {result.returncode}):\n"
            f"{result.stderr}\nNothing uploaded."
        )
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def write_new_erc_csv(rows: list[dict]) -> Path:
    f = tempfile.NamedTemporaryFile(
        mode="w", suffix=".csv", delete=False, newline="", encoding=CSV_ENCODING
    )
    with f:
        writer = csv.DictWriter(f, fieldnames=ERC_FIELDS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in ERC_FIELDS})
    return Path(f.name)


def build_transaction_sql(new_erc_csv: Path | None) -> str:
    csv_path = CSV_PATH.resolve()
    sql = "BEGIN;\n"
    if new_erc_csv is not None:
        # New plants go in first, before the rows that refer to them
        sql += f"\\copy {ERC_TABLE}({ERC_COLUMNS}) from '{new_erc_csv.resolve()}' CSV HEADER;\n"
    sql += f"\\copy {TABLE}({COLUMNS}) from '{csv_path}' CSV HEADER;\n"
    sql += "COMMIT;\n"
    return sql


def append_to_local_erc_list(rows: list[dict]) -> None:
    """Keep purchased_component\\erc_list.csv in step with oahu.erc_list."""
    local_names = set()
    if LOCAL_ERC_LIST_CSV.exists():
        local_names = {r["erc_name"].strip() for r in read_erc_rows(LOCAL_ERC_LIST_CSV)}
    to_add = [r for r in rows if r["erc_name"].strip() not in local_names]
    if not to_add:
        return

    needs_newline = False
    if LOCAL_ERC_LIST_CSV.exists() and LOCAL_ERC_LIST_CSV.stat().st_size > 0:
        with open(LOCAL_ERC_LIST_CSV, "rb") as f:
            f.seek(-1, 2)
            needs_newline = f.read(1) != b"\n"

    with open(LOCAL_ERC_LIST_CSV, "a", newline="", encoding=CSV_ENCODING) as f:
        if needs_newline:
            f.write("\r\n")
        writer = csv.DictWriter(f, fieldnames=ERC_FIELDS)
        for r in to_add:
            writer.writerow({k: r[k] for k in ERC_FIELDS})
    print(f"Added {len(to_add)} plant(s) to {LOCAL_ERC_LIST_CSV.name}")


def main():
    if not CSV_PATH.exists():
        sys.exit(f"CSV not found: {CSV_PATH}")

    # ---- Which plants are new to oahu.erc_list? ----
    new_erc_rows: list[dict] = []
    if ERC_FROM_FILING_CSV.exists():
        in_db = existing_erc_names_in_db()
        new_erc_rows = [
            r for r in read_erc_rows(ERC_FROM_FILING_CSV)
            if r["erc_name"].strip() not in in_db
        ]
        if new_erc_rows:
            print(f"New plants to add to {ERC_TABLE}:")
            for r in new_erc_rows:
                print("  - " + ", ".join(f"{k}={r[k]}" for k in ERC_FIELDS))
        else:
            print(f"No new plants for {ERC_TABLE}")
    else:
        print(f"{ERC_FROM_FILING_CSV.name} not found (rerun 4.1 to create it); "
              f"{ERC_TABLE} will not be checked for new plants")

    new_erc_csv = write_new_erc_csv(new_erc_rows) if new_erc_rows else None

    print(f"Uploading {CSV_PATH.name} -> {TABLE}")

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".sql", delete=False, encoding="utf-8"
    ) as f:
        f.write(build_transaction_sql(new_erc_csv))
        script_path = Path(f.name)

    try:
        result = subprocess.run(
            ["psql", "hnei_heco", "-v", "ON_ERROR_STOP=1", "-f", str(script_path)]
        )
    finally:
        script_path.unlink(missing_ok=True)
        if new_erc_csv is not None:
            new_erc_csv.unlink(missing_ok=True)

    if result.returncode != 0:
        sys.exit(
            f"psql exited with status {result.returncode}; "
            "transaction rolled back, nothing archived or deleted."
        )
    print("Done.")

    if new_erc_rows:
        print(f"Added {len(new_erc_rows)} plant(s) to {ERC_TABLE}")
        append_to_local_erc_list(new_erc_rows)

    CSV_PATH.unlink()
    print(f"Removed {CSV_PATH}")
    if ERC_FROM_FILING_CSV.exists():
        ERC_FROM_FILING_CSV.unlink()
        print(f"Removed {ERC_FROM_FILING_CSV}")

    # Only archive the PDFs / clear intermediates once all three purchased
    # CSVs (4.2/4.4/4.6) have been uploaded and removed.
    remaining = [p.name for p in ALL_PURCHASED_CSVS if p.exists()]
    if remaining:
        print(f"PDFs left in place; still to upload: {', '.join(remaining)}")
        return

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(PDF_DIR.glob("*.pdf"))
    for pdf in pdfs:
        shutil.move(str(pdf), str(PROCESSED_DIR / pdf.name))
    print(f"Archived {len(pdfs)} PDF(s) to {PROCESSED_DIR}")

    if INTERMEDIATE_DIR.exists():
        shutil.rmtree(INTERMEDIATE_DIR)
        print(f"Removed {INTERMEDIATE_DIR}")


if __name__ == "__main__":
    main()
