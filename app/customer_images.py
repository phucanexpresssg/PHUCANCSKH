"""Ảnh khách gửi (ảnh chuyển khoản...) lưu ở data/customer_images để nhân viên xem trên trang điều hành.

Ảnh có thông tin ngân hàng của khách: chỉ xem được khi đã đăng nhập trang điều hành, tự xóa sau 30 ngày.
"""

import json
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


_kept: dict[str, str] = {}  # url -> tên file đã lưu (cùng 1 ảnh không lưu 2 lần)
RECENT_SECONDS = 3 * 86400


def keep(url: str) -> str:
    """Tải ảnh khách gửi về máy (thử 2 lần). Lỗi => ''."""
    if not url:
        return ""
    if url in _kept and path_of(_kept[url]):
        return _kept[url]
    from . import receipt
    for attempt in range(2):
        try:
            got = receipt.download(url)
            if got:
                name = save(*got)
                if len(_kept) > 200:
                    _kept.pop(next(iter(_kept)))
                _kept[url] = name
                return name
        except Exception:
            log.exception("Không lưu được ảnh khách gửi")
        if attempt == 0:
            time.sleep(1.5)
    log.warning("Không tải được ảnh khách gửi (giữ link gốc để nhân viên mở): %s", url[:80])
    return ""


def remember(store, conv: str, urls: list[str]) -> list[str]:
    """Lưu MỌI ảnh khách gửi vào danh sách ảnh gần đây của khách (trang điều hành luôn xem được),
    kể cả ảnh gửi kèm chữ hay gửi nhiều ảnh liền. Ảnh tải lỗi thì giữ link gốc."""
    names = []
    try:
        items = json.loads(store.get_kv(f"imgs:{conv}") or "[]")
    except ValueError:
        items = []
    now = time.time()
    for url in [u for u in urls if u]:
        name = keep(url)
        names.append(name)
        key = __import__("hashlib").sha1(url.encode()).hexdigest()[:16]
        if not any(it.get("k") == key for it in items):
            items.append({"k": key, "n": name, "u": "" if name else url, "t": now})
    items = [it for it in items if now - it.get("t", 0) < RECENT_SECONDS][-30:]
    store.set_kv(f"imgs:{conv}", json.dumps(items))
    return [n for n in names if n]


def recent(store, conv: str, since: float = 0) -> tuple[list[str], list[str]]:
    """(tên ảnh đã lưu, link gốc của ảnh tải lỗi) khách gửi từ thời điểm since."""
    try:
        items = json.loads(store.get_kv(f"imgs:{conv}") or "[]")
    except ValueError:
        return [], []
    items = [it for it in items if it.get("t", 0) >= since]
    return ([it["n"] for it in items if it.get("n") and path_of(it["n"])],
            [it["u"] for it in items if not it.get("n") and it.get("u")])


def path_of(name: str):
    if not re.fullmatch(r"[0-9a-f]{24}\.(jpg|png|webp|gif)", name or ""):
        return None
    p = DIR / name
    return p if p.exists() else None


def mime_of(name: str) -> str:
    return MIME.get(name.rsplit(".", 1)[-1], "image/jpeg")
