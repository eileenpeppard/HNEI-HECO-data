#!/usr/bin/env python3
"""
5.2_upload_ecrc_res_bill_molokai.py

Uploads the Maui Electric (Molokai Division) residential bill CSV written by
5.1_get_ecrc_res_bill_data_molokai.py into molokai.res_bill_detail
(the Molokai page shows bills at 400 and 500 kWh, so the charge columns
are @400kwh and @500kwh -- not @500/@600 like Oahu, Big Island and Maui):

    "date", metric, rate, "charge$_@400kwh", "charge$_@500kwh", bill_order

Folder layout (same as oahu/ecrc), all relative to this script:
    molokai/ecrc/
        scripts/                  <- this script and steps 1-2
        raw_filings/              new full filings
        processed_filings/        full filings whose page was extracted (step 1)
        res_bill/                 *_res_bill.pdf pages (step 1)
        res_bill/csv_output/      res_bill_history.csv (step 2)
        res_bill/processed_page/  pages that have been uploaded (this script)

Steps for a full run:
    1. 00_extract_ecrc_res_bill_page_molokai.py
         raw_filings/*.pdf  ->  res_bill/*_res_bill.pdf   (filing -> processed_filings/)
    2. 5.1_get_ecrc_res_bill_data_molokai.py
         res_bill/*_res_bill.pdf  ->  res_bill/csv_output/res_bill_history.csv
    3. 5.2_upload_ecrc_res_bill_molokai.py   (this script)
         res_bill_history.csv  ->  molokai.res_bill_detail

No duplicates: the CSV is copied into a temporary staging table first, and
only (date, metric) pairs not already in molokai.res_bill_detail are
inserted (repeated rows inside the CSV are collapsed too). Everything runs in
one transaction: if any step fails, nothing is saved.

Connection info (host/db/user/password) is taken from the standard PG*
environment variables or ~/.pgpass -- nothing is hardcoded here.

On a successful upload, the *_res_bill.pdf pages in res_bill/ are moved to
res_bill/processed_page/ and res_bill_history.csv is deleted. If the upload
fails, nothing is archived or deleted -- fix it and rerun.

Usage:
    python 5.2_upload_ecrc_res_bill_molokai.py
"""

import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent         # molokai/ecrc/scripts
ECRC_DIR = SCRIPT_DIR.parent                           # molokai/ecrc
PAGE_DIR = ECRC_DIR / "res_bill"
PROCESSED_PAGES_DIR = PAGE_DIR / "processed_page"
CSV_PATH = PAGE_DIR / "csv_output" / "res_bill_history.csv"

TARGET_TABLE = "molokai.res_bill_detail"
COLUMNS = '"date", metric, rate, "charge$_@400kwh", "charge$_@500kwh", bill_order'

# Staged as text, then converted explicitly: the CSV writes dates as MM/DD/YYYY
# and leaves rate/charge blank for rows that have none.
CREATE_STAGE_SQL = (
    "CREATE TEMP TABLE res_bill_stage ("
    '"date" text, metric text, rate text, '
    '"charge$_@400kwh" text, "charge$_@500kwh" text, bill_order text'
    ") ON COMMIT DROP;"
)

COPY_SQL = (
    f"\\copy res_bill_stage({COLUMNS}) "
    f"from '{CSV_PATH.as_posix()}' CSV HEADER"
)

INSERT_SQL = f"""
INSERT INTO {TARGET_TABLE}({COLUMNS})
SELECT DISTINCT ON (d, s.metric)
       d,
       s.metric,
       NULLIF(s.rate, '')::numeric,
       NULLIF(s."charge$_@400kwh", '')::numeric,
       NULLIF(s."charge$_@500kwh", '')::numeric,
       NULLIF(s.bill_order, '')::integer
FROM res_bill_stage s
CROSS JOIN LATERAL (SELECT to_date(s."date", 'MM/DD/YYYY') AS d) dt
WHERE NOT EXISTS (
    SELECT 1 FROM {TARGET_TABLE} t
    WHERE t."date" = dt.d AND t.metric = s.metric
)
ORDER BY d, s.metric;
""".strip()


def archive_pages():
    pages = sorted(PAGE_DIR.glob("*_res_bill.pdf"))
    if not pages:
        print("No *_res_bill.pdf pages to archive.")
        return

    PROCESSED_PAGES_DIR.mkdir(parents=True, exist_ok=True)
    archived = 0
    for page in pages:
        dest = PROCESSED_PAGES_DIR / page.name
        if dest.exists():
            print(f"  Skipped:  {page.name} (already in processed_page/ -- left in res_bill/)")
            continue
        shutil.move(str(page), str(dest))
        archived += 1
        print(f"  Archived: {page.name} -> processed_page/")
    print(f"Archived {archived} page(s) to {PROCESSED_PAGES_DIR}")


def main():
    if SCRIPT_DIR.name != "scripts" or not PAGE_DIR.is_dir():
        sys.exit(
            "Expected this script in molokai/ecrc/scripts/ with a res_bill/ "
            f"folder next to scripts/.\n  Script is in: {SCRIPT_DIR}\n"
            f"  Looked for:   {PAGE_DIR}"
        )

    if not CSV_PATH.exists():
        sys.exit(
            f"CSV not found: {CSV_PATH}\n"
            "Run 5.1_get_ecrc_res_bill_data_molokai.py first."
        )

    print(f"Uploading {CSV_PATH}\n  -> {TARGET_TABLE} (new date/metric rows only)")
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

    archive_pages()

    CSV_PATH.unlink()
    print(f"Removed {CSV_PATH}")


if __name__ == "__main__":
    main()
