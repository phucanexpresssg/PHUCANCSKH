"""Tìm số điện thoại khách trong tên file hoặc nội dung file hóa đơn (PDF)."""

import io
import re

from .store import normalize_phone

_PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){9}(?!\d)")


def phones_in(text: str) -> list[str]:
    out = []
    for m in _PHONE.finditer(text or ""):
        p = normalize_phone(m.group(0))
        if p and p not in out:
            out.append(p)
    return out


def pdf_text(content: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:5])
    except Exception:
        return ""


def find_phones(filename: str, content: bytes) -> list[str]:
    """Ưu tiên SĐT trong tên file, sau đó trong nội dung PDF."""
    found = phones_in(filename)
    if found:
        return found
    if filename.lower().endswith(".pdf") or content[:4] == b"%PDF":
        return phones_in(pdf_text(content))
    return []
