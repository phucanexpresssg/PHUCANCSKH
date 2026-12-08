"""Ảnh khách gửi (ảnh chuyển khoản...) lưu ở data/customer_images để nhân viên xem trên trang điều hành.

Ảnh có thông tin ngân hàng của khách: chỉ xem được khi đã đăng nhập trang điều hành, tự xóa sau 30 ngày.
"""

import logging
import re
import secrets
import time

from . import config

log = logging.getLogger(__name__)
DIR = config.ROOT / "data" / "customer_images"
KEEP_SECONDS = 30 * 86400
EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}
MIME = {v: k for k, v in EXT.items()}


def save(data: bytes, mime: str) -> str:
    """Lưu ảnh, trả về tên file (ngẫu nhiên)."""
    DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in DIR.iterdir():
        try:
            if now - old.stat().st_mtime > KEEP_SECONDS:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    name = f"{secrets.token_hex(12)}.{EXT.get(mime, 'jpg')}"
    (DIR / name).write_bytes(data)
    return name


def keep(url: str) -> str:
    """Tải ảnh khách gửi về máy. Lỗi => ''."""
    if not url:
        return ""
    from . import receipt
    try:
        got = receipt.download(url)
        return save(*got) if got else ""
    except Exception:
        log.exception("Không lưu được ảnh khách gửi")
        return ""


def path_of(name: str):
    if not re.fullmatch(r"[0-9a-f]{24}\.(jpg|png|webp|gif)", name or ""):
        return None
    p = DIR / name
    return p if p.exists() else None


def mime_of(name: str) -> str:
    return MIME.get(name.rsplit(".", 1)[-1], "image/jpeg")
