import io

import pymupdf
from docx import Document as WordDocument

from app.providers.local import LocalOCR
from app.services.validation import DOCX, PDF


async def test_word_extraction_includes_tables() -> None:
    word = WordDocument()
    word.add_paragraph("Contract number 1001")
    table = word.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Invoice"
    table.cell(0, 1).text = "July 1"
    stream = io.BytesIO()
    word.save(stream)
    pages = await LocalOCR(10).extract(stream.getvalue(), DOCX)
    assert pages[0].location == "section 1"
    assert "Invoice | July 1" in pages[0].text


async def test_ocr_fallback_for_image_only_pdf() -> None:
    with pymupdf.open() as source:
        page = source.new_page(width=500, height=150)
        page.insert_text((25, 60), "PROJECT DEADLINE JULY 1", fontsize=24)
        png = page.get_pixmap(dpi=200).tobytes("png")
    with pymupdf.open() as scanned:
        page = scanned.new_page(width=500, height=150)
        page.insert_image(page.rect, stream=png)
        data = scanned.tobytes()
    result = await LocalOCR(10).extract(data, PDF)
    assert "PROJECT DEADLINE" in result[0].text.upper()
