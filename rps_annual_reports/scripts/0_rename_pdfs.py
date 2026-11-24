#!/usr/bin/env python3
"""
0_rename_pdfs.py

Renames newly downloaded RPS report PDFs in inputs\\ to the standard
heco_YYYY_rps_report.pdf name that 1_get_rps_data.py expects.

The year is the first 4-digit 20xx number in the file name. If the name
contains "revised", the new name keeps it: heco_YYYY_rps_report_revised.pdf.
The extension is lowercased. Files already in the standard form are left
alone, and a rename that would overwrite an existing file is skipped.

Usage:
    python 0_rename_pdfs.py            # rename
    python 0_rename_pdfs.py --dry-run  # show what would be renamed
"""

import re
import sys
from pathlib import Path

INPUT_DIR = Path(__file__).resolve().parent.parent / "inputs"

STANDARD = re.compile(r"^heco_\d{4}_rps_report(_revised)?\.pdf$")
YEAR = re.compile(r"(?<!\d)(20\d{2})(?!\d)")


def new_name_for(name: str) -> str | None:
    year = YEAR.search(name)
    if not year:
        return None
    suffix = "_revised" if "revised" in name.lower() else ""
    return f"heco_{year.group(1)}_rps_report{suffix}.pdf"


def main():
    dry_run = "--dry-run" in sys.argv[1:]
    renamed = 0
    for pdf in sorted(INPUT_DIR.iterdir()):
        if pdf.suffix.lower() != ".pdf" or STANDARD.match(pdf.name):
            continue
        new_name = new_name_for(pdf.name)
        if new_name is None:
            print(f"  skipped (no year in name): {pdf.name}")
            continue
        target = INPUT_DIR / new_name
        # On Windows a case-only rename (.PDF -> .pdf) "exists" as the same file
        if target.exists() and not target.samefile(pdf):
            print(f"  skipped (already exists): {pdf.name} -> {new_name}")
            continue
        print(f"{pdf.name} -> {new_name}")
        if not dry_run:
            pdf.rename(target)
        renamed += 1

    action = "Would rename" if dry_run else "Renamed"
    print(f"{action} {renamed} PDF(s) in {INPUT_DIR}")


if __name__ == "__main__":
    main()
