"""Xóa toàn bộ dữ liệu của một khách theo yêu cầu (chính sách quyền riêng tư: xóa trong 30 ngày).

Xóa: lịch sử hội thoại, yêu cầu/phiếu trên trang điều hành, ảnh khách gửi, các ghi nhớ của bot về khách
(chuyến vừa đặt, ngày khách nói, đơn chờ thanh toán...), lịch sử đi xe theo SĐT, bài học chờ duyệt lấy từ khách đó.
KHÔNG xóa được: vé trên Vexere, hóa đơn đã xuất, tin nhắn trên Zalo/Facebook (nhân viên tự xử lý ở đó).
"""

import json
import logging

from . import customer_images
from .store import normalize_phone

log = logging.getLogger(__name__)
HISTORY_PREFIXES = ("", "openai|")


def _like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _handoffs(store, conv: str) -> list:
    with store._lock:
        return [dict(r) for r in store._db.execute("SELECT * FROM handoffs WHERE conv_key=?", (conv,)).fetchall()]


def _kv_keys(store, conv: str, phones: set[str]) -> list[str]:
    with store._lock:
        rows = store._db.execute(
            "SELECT key FROM kv WHERE key LIKE ? ESCAPE '\\' OR key LIKE ? ESCAPE '\\'",
            ("%:" + _like(conv), "%:" + _like(conv) + ":%")).fetchall()
        keys = [r["key"] for r in rows]
        for p in phones:
            keys += [r["key"] for r in store._db.execute(
                "SELECT key FROM kv WHERE key IN (?, ?)", (f"khach:{p}", f"moved:{p}")).fetchall()]
    return sorted(set(keys))


def _images(store, conv: str, handoffs: list) -> set[str]:
    names = set()
    for h in handoffs:
        try:
            names.update(n for n in (json.loads(h.get("details") or "{}") or {}).get("images") or [] if n)
        except (ValueError, AttributeError):
            pass
    try:
        names.update(it["n"] for it in json.loads(store.get_kv(f"imgs:{conv}") or "[]") if it.get("n"))
    except (ValueError, TypeError):
        pass
    return names


def _phones(store, conv: str, handoffs: list) -> set[str]:
    phones = set()
    for h in handoffs:
        cands = [h.get("customer_phone") or ""]
        try:
            d = json.loads(h.get("details") or "{}") or {}
            cands += [str(d.get("customer_phone", "")), str(d.get("phone", ""))]
        except (ValueError, AttributeError):
            pass
        phones.update(p for p in map(normalize_phone, cands) if p)
    try:
        last = json.loads(store.get_kv(f"lastpax:{conv}") or "{}") or {}
        p = normalize_phone(str(last.get("customer_phone", "") or last.get("phone", "")))
        if p:
            phones.add(p)
    except (ValueError, AttributeError):
        pass
    return phones


def find(store, who: str) -> tuple[str, set[str]]:
    """'zalo:…' / 'fb:…' hoặc SĐT -> (mã khách hoặc '', các SĐT liên quan)."""
    who = (who or "").strip()
    if who.startswith(("zalo:", "fb:")):
        return who, set()
    phone = normalize_phone(who)
    if not phone:
        raise ValueError("Nhập mã khách dạng zalo:… / fb:… hoặc số điện thoại 10 số")
    return store.find_conv_by_phone(phone) or "", {phone}


def preview(store, who: str) -> dict:
    conv, phones = find(store, who)
    hs = _handoffs(store, conv) if conv else []
    phones |= _phones(store, conv, hs) if conv else set()
    msgs = 0
    if conv:
        with store._lock:
            for pre in HISTORY_PREFIXES:
                r = store._db.execute("SELECT messages FROM conversations WHERE conv_key=?", (pre + conv,)).fetchone()
                if r:
                    try:
                        msgs += len(json.loads(r["messages"]))
                    except ValueError:
                        pass
    lessons = 0
    if conv:
        from . import lessons as L
        L._ensure(store)
        with store._lock:
            lessons = store._db.execute("SELECT COUNT(*) FROM lessons WHERE conv_key=? AND status!='approved'",
                                        (conv,)).fetchone()[0]
    return {"conv_key": conv, "phones": sorted(phones), "messages": msgs, "handoffs": len(hs),
            "images": len(_images(store, conv, hs)) if conv else 0,
            "memory_keys": len(_kv_keys(store, conv, phones)) if conv or phones else 0, "lessons": lessons}


def erase(store, who: str) -> dict:
    """Xóa hẳn dữ liệu khách. Trả về số lượng đã xóa."""
    info = preview(store, who)
    conv, phones = info["conv_key"], set(info["phones"])
    hs = _handoffs(store, conv) if conv else []
    imgs = _images(store, conv, hs) if conv else set()
    keys = _kv_keys(store, conv, phones) if conv or phones else []
    for name in imgs:
        p = customer_images.path_of(name)
        if p:
            p.unlink(missing_ok=True)
    for url in [u for u, n in customer_images._kept.items() if n in imgs]:
        customer_images._kept.pop(url, None)
    with store._lock:
        if conv:
            for pre in HISTORY_PREFIXES:
                store._db.execute("DELETE FROM conversations WHERE conv_key=?", (pre + conv,))
            store._db.execute("DELETE FROM handoffs WHERE conv_key=?", (conv,))
            try:
                store._db.execute("DELETE FROM lessons WHERE conv_key=? AND status!='approved'", (conv,))
                store._db.execute("UPDATE lessons SET conv_key='' WHERE conv_key=?", (conv,))
            except Exception:
                pass  # chưa có bảng bài học
        for k in keys:
            store._db.execute("DELETE FROM kv WHERE key=?", (k,))
        store._db.commit()
    log.info("Đã xóa dữ liệu khách theo yêu cầu: %s (%d phiếu, %d ảnh)", conv or "theo SĐT", len(hs), len(imgs))
    return info
