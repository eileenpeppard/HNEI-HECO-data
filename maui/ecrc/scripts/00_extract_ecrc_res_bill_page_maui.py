"""
00_extract_ecrc_res_bill_page_maui.py

Finds the "Calculations of the Average Residential Customer Bill" page
(Attachment 7 in 2026 filings) in every Maui Electric (Maui Division) ECRC
filing and saves it as a separate one-page PDF.

The page number varies from filing to filing (11, 14, 15 and 16 in 2026), so
the page is found by its title and its two charge tables, not by number.

Folder layout (same as oahu/ecrc and big_island/ecrc), relative to this
script in maui/ecrc/scripts/:
    ecrc/raw_filings/        new full filings, e.g. maui_ecrc_2026_12.pdf
    ecrc/res_bill/           extracted pages, e.g. maui_ecrc_2026_12_res_bill.pdf
    ecrc/processed_filings/  full filings whose page was extracted

A filing is moved from raw_filings/ to processed_filings/ only after its page
has been saved. If the page isn't found (or anything fails), the filing stays
in raw_filings/ so you can see which ones need attention.

Next step: 5.1_get_ecrc_res_bill_data_maui.py

Requires: pip install pdfplumber PyPDF2

Usage:
    python 00_extract_ecrc_res_bill_page_maui.py
"""

import logging
import re
import shutil
import sys
from pathlib import Path

import pdfplumber
from PyPDF2 import PdfReader, PdfWriter

logging.getLogger("pdfminer").setLevel(logging.ERROR)   # hide harmless colour warnings

SCRIPT_DIR        = Path(__file__).resolve().parent
ECRC_DIR          = SCRIPT_DIR.parent
INPUT_FOLDER      = ECRC_DIR / "raw_filings"
OUTPUT_FOLDER     = ECRC_DIR / "res_bill"
PROCESSED_FOLDER  = ECRC_DIR / "processed_filings"

TITLE = "AVERAGE RESIDENTIAL CUSTOMER BILL"


def is_res_bill_page(text: str) -> bool:
    """
    The residential bill page has the title plus both charge tables.
    Requiring the charge tables avoids the cover letter (which mentions the
    attachment by name) and the fuel-factor history page (which also lists
    500/600 kWh bills).
    """
    norm = re.sub(r"\s+", " ", text.upper())
    return (
        TITLE in norm
        and "CHARGE ($) AT 500 KWH" in norm
        and "CHARGE ($) AT 600 KWH" in norm
    )


def find_page(pdf_file: Path) -> list[int]:
    with pdfplumber.open(pdf_file) as pdf:
        return [i for i, page in enumerate(pdf.pages)
                if is_res_bill_page(page.extract_text() or "")]


def archive_filing(pdf_file: Path) -> None:
    dest = PROCESSED_FOLDER / pdf_file.name
    if dest.exists():
        print(f"           {pdf_file.name} already in processed_filings/ -- left in raw_filings/")
        return
    shutil.move(str(pdf_file), str(dest))


def main() -> None:
    if SCRIPT_DIR.name != "scripts" or not INPUT_FOLDER.is_dir():
        sys.exit(
            "Expected this script in maui/ecrc/scripts/ with a raw_filings/ "
            f"folder next to scripts/.\n  Script is in: {SCRIPT_DIR}\n"
            f"  Looked for:   {INPUT_FOLDER}"
        )

    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)
    PROCESSED_FOLDER.mkdir(parents=True, exist_ok=True)

    pdf_files = sorted(INPUT_FOLDER.glob("*.pdf"))
    if not pdf_files:
        print(f"No PDF files found in: {INPUT_FOLDER}")
        return

    print(f"Found {len(pdf_files)} PDF file(s). Processing...\n")
    ok = skipped = errors = 0

    for pdf_file in pdf_files:
        try:
            pages = find_page(pdf_file)
            if not pages:
                print(f"  SKIPPED: {pdf_file.name}  (residential bill page not found)")
                skipped += 1
                continue
            if len(pages) > 1:
                print(f"  SKIPPED: {pdf_file.name}  (more than one matching page: "
                      f"{[p + 1 for p in pages]} -- check by hand)")
                skipped += 1
                continue

            writer = PdfWriter()
            writer.add_page(PdfReader(str(pdf_file)).pages[pages[0]])
            out_name = f"{pdf_file.stem}_res_bill.pdf"
            with open(OUTPUT_FOLDER / out_name, "wb") as f:
                writer.write(f)

            print(f"  OK:      {pdf_file.name}  ->  {out_name}  (page {pages[0] + 1})")
            ok += 1
            archive_filing(pdf_file)

        except Exception as e:
            print(f"  ERROR:   {pdf_file.name}  ({e})")
            errors += 1

    print(f"\nDone! {ok} extracted, {skipped} skipped, {errors} error(s).")
    print(f"Pages saved to: {OUTPUT_FOLDER}")
    if skipped or errors:
        print(f"Filings that were skipped or failed are still in: {INPUT_FOLDER}")


if __name__ == "__main__":
    main()
