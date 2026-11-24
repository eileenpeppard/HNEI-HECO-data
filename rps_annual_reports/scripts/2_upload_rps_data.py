#!/usr/bin/env python3
"""
2_upload_rps_data.py

Uploads csv_output\\rps_status_report.csv (built by 1_get_rps_data.py) into
Postgres (hnei_heco database, statewide.rps_status_reports) via a single
`psql \\copy` transaction.

Connection info (host/user/password) is taken from the standard PG*
environment variables or ~/.pgpass -- nothing is hardcoded here.

The table must already exist. If the upload fails (for example, a year that
is already in the table and its primary key rejects), the whole transaction
is rolled back, so nothing is half-loaded.

On success, writes csv_output\\upload_complete.txt holding a hash of the
uploaded CSV. 3_archive_pdfs.py checks it before archiving anything.

Usage:
    python 2_upload_rps_data.py
"""

import csv
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

CSV_PATH = BASE_DIR / "csv_output" / "rps_status_report.csv"
MARKER_PATH = BASE_DIR / "csv_output" / "upload_complete.txt"

DATABASE = "hnei_heco"
TABLE = "statewide.rps_status_reports"
COLUMNS = '"date", utility, source, generation_mwh'


def build_transaction_sql() -> str:
    # psql wants forward slashes in the \copy path, even on Windows.
    csv_path = CSV_PATH.resolve().as_posix()
    return (
        "BEGIN;\n"
        f"\\copy {TABLE}({COLUMNS}) from '{csv_path}' CSV HEADER;\n"
        "COMMIT;\n"
    )


def csv_years() -> list[str]:
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        return sorted({row["date"][:4] for row in csv.DictReader(f)})


def csv_hash() -> str:
    return hashlib.sha256(CSV_PATH.read_bytes()).hexdigest()


def main():
    if not CSV_PATH.exists():
        sys.exit(f"CSV not found: {CSV_PATH}\nRun 1_get_rps_data.py first.")
    MARKER_PATH.unlink(missing_ok=True)

    years = csv_years()
    if not years:
        sys.exit(f"{CSV_PATH.name} has no data rows; nothing to upload.")

    print(f"Uploading {CSV_PATH.name} ({years[0]}-{years[-1]}) -> {TABLE}")

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".sql", delete=False, encoding="utf-8"
    ) as f:
        f.write(build_transaction_sql())
        script_path = Path(f.name)

    try:
        result = subprocess.run(
            ["psql", DATABASE, "-v", "ON_ERROR_STOP=1", "-f", str(script_path)]
        )
    finally:
        script_path.unlink(missing_ok=True)

    if result.returncode != 0:
        sys.exit(f"psql exited with status {result.returncode}; transaction rolled back.")
    MARKER_PATH.write_text(csv_hash() + "\n", encoding="utf-8")
    print("Done. Run 3_archive_pdfs.py to archive the uploaded PDFs.")


if __name__ == "__main__":
    main()
