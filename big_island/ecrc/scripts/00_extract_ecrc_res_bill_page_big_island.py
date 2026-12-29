"""
Find and extract the page containing "CALCULATIONS OF THE AVERAGE RESIDENTIAL CUSTOMER BILL"
from every HELCO ECRC filing and save it as a separate file.

Folder layout (same as oahu/ecrc), all relative to this script in ecrc/scripts/:
    ecrc/raw_filings/        new full filings, e.g. helco_ecrc_2026_07.pdf
    ecrc/res_bill/           extracted pages, e.g. helco_ecrc_2026_07_res_bill.pdf
    ecrc/processed_filings/  full filings whose page was extracted

A filing is moved from raw_filings/ to processed_filings/ only after its page
has been saved. If the page isn't found (or anything fails), the filing stays
in raw_filings/ so you can see which ones need attention.

Requires: pip install PyPDF2
"""

import re
import shutil
import sys
from pathlib import Path
from PyPDF2 import PdfReader, PdfWriter

SEARCH_TEXT = "CALCULATIONS OF THE AVERAGE RESIDENTIAL CUSTOMER BILL"


def normalize(text: str) -> str:
    """Collapse all whitespace (spaces, newlines, tabs) into single spaces."""
    return re.sub(r'\s+', ' ', text).strip()


def text_matches(page_text: str) -> bool:
    """Try multiple matching strategies to catch different PDF extraction quirks."""
    upper = page_text.upper()
    norm  = normalize(upper)   # whitespace-collapsed version for robust matching

    # Strategy 1: direct match (works for clean PDFs)
    if SEARCH_TEXT in upper:
        return True

    # Strategy 2: normalize whitespace (catches extra spaces / line breaks mid-phrase)
    if SEARCH_TEXT in norm:
        return True

    # Strategy 3: core keywords present (drop AVERAGE — sometimes missing from extraction)
    if all(kw in upper for kw in ["CALCULATIONS", "RESIDENTIAL", "CUSTOMER", "BILL"]):
        return True

    # Strategy 4 & 5: HELCO PDFs label this page "ATTACHMENT 9" (newer) or
    # "ATTACHMENT 10" (older filings). PyPDF2 sometimes inserts extra spaces
    # (e.g. "ATTACHMENT  10"), so match on the normalized string.
    # Require both 500 KWH and 600 KWH tables to avoid false hits on the
    # ATTACHMENT 9A fuel-factor history page.
    helco_keywords = ["500 KWH", "600 KWH", "RESIDENTIAL", "CUSTOMER"]
    if "ATTACHMENT 9" in norm and all(kw in upper for kw in helco_keywords):
        return True
    if "ATTACHMENT 10" in norm and all(kw in upper for kw in helco_keywords):
        return True

    return False


def archive_filing(pdf_file: Path, processed_folder: Path) -> None:
    dest = processed_folder / pdf_file.name
    if dest.exists():
        print(f"           {pdf_file.name} already in processed_filings/ -- left in raw_filings/")
        return
    shutil.move(str(pdf_file), str(dest))


def find_and_extract_page(input_folder, output_folder, processed_folder) -> None:
    input_path = Path(input_folder)
    output_path = Path(output_folder)
    processed_path = Path(processed_folder)
    processed_path.mkdir(parents=True, exist_ok=True)

    # Create output folder if it doesn't exist
    output_path.mkdir(parents=True, exist_ok=True)

    pdf_files = list(input_path.glob("*.pdf"))

    if not pdf_files:
        print(f"No PDF files found in: {input_folder}")
        return

    print(f"Found {len(pdf_files)} PDF file(s). Processing...\n")

    success_count = 0
    skip_count = 0
    error_count = 0

    for pdf_file in sorted(pdf_files):
        try:
            reader = PdfReader(str(pdf_file))
            matched_page = None

            for i, page in enumerate(reader.pages):
                text = page.extract_text() or ""
                if text_matches(text):
                    matched_page = i
                    break

            if matched_page is None:
                print(f"  SKIPPED: {pdf_file.name}  (target text not found)")
                skip_count += 1
                continue

            writer = PdfWriter()
            writer.add_page(reader.pages[matched_page])

            output_filename = f"{pdf_file.stem}_res_bill.pdf"
            output_file = output_path / output_filename

            with open(output_file, "wb") as f:
                writer.write(f)

            print(f"  OK:      {pdf_file.name}  ->  {output_filename}  (page {matched_page + 1})")
            success_count += 1

            archive_filing(pdf_file, processed_path)

        except Exception as e:
            print(f"  ERROR:   {pdf_file.name}  ({e})")
            error_count += 1

    print(f"\nDone! {success_count} extracted, {skip_count} skipped, {error_count} error(s).")
    print(f"Output folder: {output_folder}")
    if skip_count or error_count:
        print(f"Filings that were skipped or failed are still in: {input_folder}")


if __name__ == "__main__":
    # Folders are found relative to this script (big_island/ecrc/scripts/),
    # so it works wherever the big_island folder is copied (laptop or server),
    # no matter which folder the script is run from.
    ECRC_DIR          = Path(__file__).resolve().parent.parent
    INPUT_FOLDER      = ECRC_DIR / "raw_filings"
    OUTPUT_FOLDER     = ECRC_DIR / "res_bill"
    PROCESSED_FOLDER  = ECRC_DIR / "processed_filings"

    if Path(__file__).resolve().parent.name != "scripts" or not INPUT_FOLDER.is_dir():
        sys.exit(
            f"Expected this script in big_island/ecrc/scripts/ with a raw_filings/ "
            f"folder next to scripts/.\n  Script is in: {Path(__file__).resolve().parent}\n"
            f"  Looked for:   {INPUT_FOLDER}"
        )

    find_and_extract_page(INPUT_FOLDER, OUTPUT_FOLDER, PROCESSED_FOLDER)
