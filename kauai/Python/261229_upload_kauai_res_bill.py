#!/usr/bin/env python3
"""
261229_upload_kauai_res_bill.py

Uploads the Kauai residential bill CSV written by
260608_extract_kauai_res_bill.py into kauai.res_bill.

Columns uploaded:  "date", "charge$_@500kwh"

The CSV is copied into a temporary staging table first, and only dates not
already in kauai.res_bill are inserted, so running the upload twice (or with
a leftover CSV) never creates duplicate rows. Everything runs in a single
transaction: if any step fails, nothing is saved.

Connection info (host/db/user/password) is taken from the standard PG*
environment variables or ~/.pgpass -- nothing is hardcoded here.

All paths are relative to this script (kauai/Python/ -> kauai/ERAC/), so the
kauai folder can be copied to another machine as-is.

On a successful upload:
  - the ERAC PDFs in kauai/ERAC/ are archived to kauai/ERAC/Processed/
  - kauai_residential_rates.csv is deleted
so the next extract run only picks up new filings. If the upload fails,
nothing is archived or deleted -- fix the problem and rerun.

Usage:
    python 261229_upload_kauai_res_bill.py
"""

import shutil
import subprocess
import sys
from pathlib import Path

KAUAI_DIR = Path(__file__).resolve().parent.parent
PDF_DIR = KAUAI_DIR / "ERAC"
PROCESSED_DIR = PDF_DIR / "Processed"
CSV_PATH = PDF_DIR / "kauai_residential_rates.csv"

TARGET_TABLE = "kauai.res_bill"

CREATE_STAGE_SQL = (
    "CREATE TEMP TABLE res_bill_stage "
    '("date" date, "charge$_@500kwh" numeric) ON COMMIT DROP;'
)

COPY_SQL = (
    '\\copy res_bill_stage("date", "charge$_@500kwh") '
    f"from '{CSV_PATH.as_posix()}' CSV HEADER"
)

INSERT_SQL = (
    f'INSERT INTO {TARGET_TABLE}("date", "charge$_@500kwh") '
    'SELECT s."date", s."charge$_@500kwh" '
    "FROM res_bill_stage s "
    f'WHERE NOT EXISTS (SELECT 1 FROM {TARGET_TABLE} t WHERE t."date" = s."date") '
    'ORDER BY s."date";'
)


def archive_pdfs():
    pdfs = sorted(PDF_DIR.glob("*.pdf"))
    if not pdfs:
        return

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    archived = 0
    for pdf in pdfs:
        dest = PROCESSED_DIR / pdf.name
        if dest.exists():
            print(f"  Skipped:  {pdf.name} (already in Processed\\ -- left in ERAC\\)")
            continue
        shutil.move(str(pdf), str(dest))
        archived += 1
        print(f"  Archived: {pdf.name} -> Processed\\")
    print(f"Archived {archived} PDF(s) to {PROCESSED_DIR}")


def main():
    if not CSV_PATH.exists():
        sys.exit(f"CSV not found: {CSV_PATH}\nRun 260608_extract_kauai_res_bill.py first.")

    print(f"Uploading {CSV_PATH}\n  -> {TARGET_TABLE} (new dates only)")
    result = subprocess.run([
        "psql", "hnei_heco", "-v", "ON_ERROR_STOP=1", "--single-transaction",
        "-c", CREATE_STAGE_SQL,
        "-c", COPY_SQL,
        "-c", INSERT_SQL,
    ])
    if result.returncode != 0:
        sys.exit(
            f"psql exited with status {result.returncode}; "
            "nothing saved, archived or deleted."
        )
    print("Done.")

    archive_pdfs()

    CSV_PATH.unlink()
    print(f"Removed {CSV_PATH}")


if __name__ == "__main__":
    main()
