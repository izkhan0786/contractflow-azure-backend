import io
import json
import sys
from dataclasses import asdict

import pymupdf
from docx import Document as WordDocument

from app.domain.types import Page
from app.services.validation import DOCX, PDF


def extract(data: bytes, mime_type: str, max_pages: int) -> list[Page]:
    if mime_type == PDF:
        with pymupdf.open(stream=data, filetype="pdf") as document:
            if document.is_encrypted or not 1 <= len(document) <= max_pages:
                raise ValueError("Encrypted or oversized PDF")
            pages = []
            total = 0
            for index, page in enumerate(document, 1):
                text = page.get_text()
                if len(text.strip()) < 20:
                    if page.rect.width * page.rect.height > 5_000_000:
                        raise ValueError("PDF page dimensions exceed limit")
                    ocr = page.get_textpage_ocr(language="eng", dpi=150, full=True)
                    text = page.get_text(textpage=ocr)
                total += len(text)
                if total > 3_000_000:
                    raise ValueError("Document text exceeds extraction limit")
                pages.append(Page(f"page {index}", text))
            return pages
    if mime_type != DOCX:
        raise ValueError("Unsupported type")
    document = WordDocument(io.BytesIO(data))
    paragraphs = [p.text for p in document.paragraphs]
    for table in document.tables:
        paragraphs.extend(
            " | ".join(cell.text for cell in row.cells) for row in table.rows
        )
    if sum(map(len, paragraphs)) > 3_000_000 or len(paragraphs) > max_pages * 20:
        raise ValueError("Document text exceeds extraction limit")
    return [
        Page(f"section {index + 1}", "\n".join(paragraphs[start : start + 20]))
        for index, start in enumerate(range(0, len(paragraphs), 20))
    ]


def main() -> None:
    mime_type, maximum = sys.argv[1:]
    data = sys.stdin.buffer.read(50_000_001)
    if len(data) > 50_000_000:
        raise ValueError("Input exceeds limit")
    pages = extract(data, mime_type, int(maximum))
    sys.stdout.write(json.dumps([asdict(page) for page in pages]))


if __name__ == "__main__":
    main()
