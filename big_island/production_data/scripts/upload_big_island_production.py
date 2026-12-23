#!/usr/bin/env python3
"""
upload_big_island_production.py

Uploads the combined hourly generation CSV into big_island.production_mwh via
`psql \\copy`. Connection info (host/db/user/password) is taken from the
standard PG* environment variables or ~/.pgpass -- nothing is hardcoded here.

The combined CSV holds the full history, so it is copied into a temporary
staging table first and only (datetime, plant_name) pairs not already in
big_island.production_mwh are inserted. Re-running the upload is therefore
safe: it never duplicates rows. Everything runs in a single transaction.

Once the upload succeeds, any raw Excel files still sitting in raw_data\\
(the ones reshape_hourly_generation_data.py folded into the combined CSV)
are moved to processed_data\\. They're archived here, after the DB write is
confirmed, rather than at reshape time, so a raw file is never archived
unless its data actually made it into the database.

After a successful upload the combined CSV in csv_output\\ is also deleted, so
old months are not carried along (and re-checked) on every future upload. The
next reshape_hourly_generation_data.py run starts a fresh CSV holding only the
new raw files. If the upload fails, nothing is archived or deleted -- fix it
and rerun.

Usage:
    python upload_big_island_production.py
"""

import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "raw_data"
PROCESSED_DIR = BASE_DIR / "processed_data"
CSV_PATH = BASE_DIR / "csv_output" / "combined_big_island_production_data.csv"

TARGET_TABLE = "big_island.production_mwh"

CREATE_STAGE_SQL = (
    "CREATE TEMP TABLE production_stage "
    "(datetime timestamp, plant_name text, mwh double precision) ON COMMIT DROP;"
)

COPY_SQL = (
    '\\copy production_stage(datetime,plant_name,mwh) '
    f"from '{CSV_PATH.as_posix()}' CSV HEADER"
)

INSERT_SQL = (
    f"INSERT INTO {TARGET_TABLE}(datetime,plant_name,mwh) "
    "SELECT s.datetime, s.plant_name, s.mwh FROM production_stage s "
    f"WHERE NOT EXISTS (SELECT 1 FROM {TARGET_TABLE} t "
    "WHERE t.datetime = s.datetime AND t.plant_name = s.plant_name);"
)


def archive_raw_files():
    raw_files = sorted(RAW_DIR.glob("*.xlsx")) + sorted(RAW_DIR.glob("*.xls"))
    if not raw_files:
        return

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    for path in raw_files:
        dest = PROCESSED_DIR / path.name
        if dest.exists():
            print(f"  Skipped:  {path.name} (already in processed_data\\ -- left in raw_data\\)")
            continue
        path.rename(dest)
        print(f"  Archived: {path.name} -> processed_data\\")


def main():
    if not CSV_PATH.exists():
        sys.exit(f"CSV not found: {CSV_PATH}")

    print(f"Uploading {CSV_PATH}\n  -> {TARGET_TABLE} (new rows only)")
    result = subprocess.run([
        "psql", "hnei_heco", "-v", "ON_ERROR_STOP=1", "--single-transaction",
        "-c", CREATE_STAGE_SQL,
        "-c", COPY_SQL,
        "-c", INSERT_SQL,
    ])
    if result.returncode != 0:
        sys.exit(f"psql exited with status {result.returncode}; nothing archived or deleted.")
    print("Done.")

    archive_raw_files()

    CSV_PATH.unlink()
    print(f"  Removed:  {CSV_PATH.name}")


if __name__ == "__main__":
    main()
