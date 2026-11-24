#!/usr/bin/env python3
"""
4.6_upload_purchased_composite_oahu.py

Uploads purchased_composite.csv into Postgres (oahu.purchased_composite) via
a single `psql \\copy` transaction.

Connection info (host/db/user/password) is taken from the standard PG*
environment variables or ~/.pgpass -- nothing is hardcoded here.

On a successful upload, purchased_composite.csv is deleted and any source
PDFs still sitting in purchased_component\\ are archived to
purchased_component\\processed_page\\. Each of the three purchased_component
upload scripts (4.2/4.4/4.6) deletes its own CSV; whichever one runs last
(i.e. when none of the three CSVs remain) archives the PDFs and clears
csv_output\\_intermediate\\. If the upload fails, nothing is archived or
deleted -- fix the problem and rerun.

Usage:
    python 4.6_upload_purchased_composite_oahu.py
"""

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

CSV_PATH = CSV_DIR / "purchased_composite.csv"
TABLE = "oahu.purchased_composite"
COLUMNS = (
    'month, purchased_price_cents_per_kwh_fossil, '
    'purchased_price_cents_per_kwh_renewable, '
    'purchased_price_cents_per_kwh_composite, "date", '
    '"purchased_input_into_system_mix_%", "renewable/fossil_price"'
)


def build_transaction_sql() -> str:
    csv_path = CSV_PATH.resolve()
    return (
        "BEGIN;\n"
        f"\\copy {TABLE}({COLUMNS}) from '{csv_path}' CSV HEADER;\n"
        "COMMIT;\n"
    )


def main():
    if not CSV_PATH.exists():
        sys.exit(f"CSV not found: {CSV_PATH}")

    print(f"Uploading {CSV_PATH.name} -> {TABLE}")

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".sql", delete=False, encoding="utf-8"
    ) as f:
        f.write(build_transaction_sql())
        script_path = Path(f.name)

    try:
        result = subprocess.run(
            ["psql", "hnei_heco", "-v", "ON_ERROR_STOP=1", "-f", str(script_path)]
        )
    finally:
        script_path.unlink(missing_ok=True)

    if result.returncode != 0:
        sys.exit(
            f"psql exited with status {result.returncode}; "
            "transaction rolled back, nothing archived or deleted."
        )
    print("Done.")

    CSV_PATH.unlink()
    print(f"Removed {CSV_PATH}")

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
