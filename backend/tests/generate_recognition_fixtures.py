"""Create deterministic, fictitious files for local OCR acceptance.

The scan PDF has raster content only. No original or generated fixture is
written outside the caller's synthetic fixture directory.
"""
from pathlib import Path
import sys

import fitz


def create_fixtures(directory):
    directory.mkdir(parents=True, exist_ok=True)
    text_pdf = directory / "01-company-text.pdf"
    scan_pdf = directory / "02-tax-scanned.pdf"
    picture = directory / "03-driver.png"
    invalid = directory / "04-broken.pdf"
    contact = directory / "05-contact.txt"

    def page_with_lines(lines):
        pdf = fitz.open()
        height = max(360, 86 + 31 * len(lines))
        page = pdf.new_page(width=560, height=height)
        page.draw_rect(fitz.Rect(26, 20, 533, height - 20), color=(0.17, 0.24, 0.35), width=1)
        for index, line in enumerate(["SYNTHETIC OCR FIXTURE", *lines]):
            page.insert_text((42, 54 + 31 * index), line, fontsize=19, fontname="hebo")
        return pdf

    with page_with_lines([
        "CALIFORNIA SECRETARY OF STATE",
        "ARTICLES OF ORGANIZATION",
        "ENTITY NAME: EXAMPLE CEDAR LLC",
        "ENTITY NO: B12345678901",
        "DATE FILED: 01/17/2024",
        "BUSINESS ADDRESS: 100 SAMPLE AVENUE",
        "SAMPLE CITY, CA 90000",
    ]) as pdf:
        pdf.save(text_pdf)
    with page_with_lines([
        "INTERNAL REVENUE SERVICE",
        "EMPLOYER IDENTIFICATION NUMBER",
        "EIN: 99-0012345",
        "LEGAL NAME: EXAMPLE CEDAR LLC",
    ]) as tax, fitz.open() as scanned:
        pix = tax[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        page = scanned.new_page(width=560, height=360)
        page.insert_image(page.rect, pixmap=pix)
        scanned.save(scan_pdf)
    with page_with_lines([
        "CALIFORNIA DRIVER LICENSE",
        "LN SAMPLE",
        "FN AVERY",
        "DL NO: T8765432",
        "DOB: 03/14/1989",
        "ISSUED: 01/04/2024",
        "EXP: 01/04/2030",
    ]) as driver:
        driver[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).save(picture)
    invalid.write_bytes(b"SYNTHETIC BROKEN PDF")
    contact.write_text("Email: synthetic-contact@example.invalid\nPhone: (202) 555-0102\n", encoding="utf-8")
    return text_pdf, scan_pdf, picture, contact, invalid


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Specify the synthetic fixture directory")
    create_fixtures(Path(sys.argv[1]))
