#!/usr/bin/env python3
"""
3_archive_pdfs.py

After a successful 2_upload_rps_data.py run, moves the uploaded PDFs from
inputs\\ to archive\\ and deletes the CSV output.

"Successful" means csv_output\\upload_complete.txt exists and matches the
current CSV (2_upload_rps_data.py writes it only after psql commits). If the
marker is missing, or the CSV changed after the upload (e.g. 1_get_rps_data.py
was re-run), nothing is moved or deleted.

The uploaded PDFs are heco_YYYY_rps_report.pdf, plus any
heco_YYYY_rps_report_revised.pdf, for each year in the CSV. Other PDFs stay
in inputs\\.

Usage:
    python 3_archive_pdfs.py
"""

import csv
import hashlib
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

INPUT_DIR = BASE_DIR / "inputs"
ARCHIVE_DIR = BASE_DIR / "archive"
CSV_PATH = BASE_DIR / "csv_output" / "rps_status_report.csv"
MARKER_PATH = BASE_DIR / "csv_output" / "upload_complete.txt"


def upload_succeeded() -> bool:
    if not (CSV_PATH.exists() and MARKER_PATH.exists()):
        return False
    uploaded_hash = MARKER_PATH.read_text(encoding="utf-8").strip()
    return uploaded_hash == hashlib.sha256(CSV_PATH.read_bytes()).hexdigest()


def uploaded_pdf_names() -> list[str]:
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        years = sorted({row["date"][:4] for row in csv.DictReader(f)})
    names = []
    for year in years:
        names.append(f"heco_{year}_rps_report.pdf")
        if (INPUT_DIR / f"heco_{year}_rps_report_revised.pdf").exists():
            names.append(f"heco_{year}_rps_report_revised.pdf")
    return names


def main():
    if not upload_succeeded():
        sys.exit(
            "No successful upload found for the current CSV; nothing archived.\n"
            "Run 2_upload_rps_data.py first."
        )

    ARCHIVE_DIR.mkdir(exist_ok=True)
    archived = 0
    for name in uploaded_pdf_names():
        pdf = INPUT_DIR / name
        if not pdf.exists():
            print(f"  (not in inputs\\, skipped: {name})")
            continue
        if (ARCHIVE_DIR / name).exists():
            print(f"  (already in archive\\, left in inputs\\: {name})")
            continue
        shutil.move(str(pdf), str(ARCHIVE_DIR / name))
        archived += 1
    print(f"Archived {archived} PDF(s) to {ARCHIVE_DIR}")

    CSV_PATH.unlink()
    MARKER_PATH.unlink()
    print(f"Removed {CSV_PATH}")

    left = sorted(p.name for p in INPUT_DIR.glob("*.pdf"))
    if left:
        print(f"Left in inputs\\: {', '.join(left)}")


if __name__ == "__main__":
    main()
