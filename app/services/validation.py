import io
import re
import zipfile
from pathlib import PurePath

from app.core.errors import AppError

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

INJECTION = re.compile(
    r"(ignore|disregard|override|forget)\s+(all\s+)?"
    r"(previous|prior|above|system|developer|instructions)|"
    r"(system|developer)\s*(prompt|message)|"
    r"\b(jailbreak|exfiltrate|reveal secrets)\b|"
    r"<\s*/?\s*(system|assistant|instruction)\b",
    re.IGNORECASE,
)


def validate_file(filename: str, data: bytes, maximum: int) -> tuple[str, str]:
    if len(data) == 0 or len(data) > maximum:
        raise AppError(413, "file_size", "File is empty or exceeds the size limit")
    if (
        filename != PurePath(filename).name
        or "\\" in filename
        or any(ord(c) < 32 for c in filename)
        or len(filename) > 255
    ):
        raise AppError(422, "filename", "Invalid filename")
    extension = PurePath(filename).suffix.lower()
    if extension == ".pdf" and data.startswith(b"%PDF-"):
        return filename, PDF
    if extension == ".docx" and data.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if (
                    len(names) > 2000
                    or len(set(names)) != len(names)
                    or sum(x.file_size for x in archive.infolist()) > 100_000_000
                    or not {"[Content_Types].xml", "word/document.xml"} <= set(names)
                    or any(
                        n.startswith(("/", "\\"))
                        or ".." in n.split("/")
                        or n.lower().endswith(("vbaproject.bin", ".exe"))
                        for n in names
                    )
                    or any(
                        x.flag_bits & 1 or x.file_size > 1000 * max(x.compress_size, 1)
                        for x in archive.infolist()
                    )
                ):
                    raise ValueError("Unsafe archive")
        except (zipfile.BadZipFile, ValueError) as exc:
            raise AppError(422, "invalid_docx", "Invalid Word document") from exc
        return filename, DOCX
    raise AppError(415, "file_type", "Only valid PDF and DOCX files are accepted")


def safe_passage(text: str) -> bool:
    return bool(text.strip()) and not INJECTION.search(text)
