"""Lịch sử đi xe của khách (theo SĐT) để quyết định có cho giữ vé chưa thanh toán (trả tại văn phòng/lên xe) không.

Nguồn:
- Bot tự đếm: mỗi lần nhân viên bấm "Xác nhận đã thanh toán" trên /admin => +1 lượt đi của SĐT đó.
- Nhân viên ghi tay trên /admin (khách quen đi nhiều / khách hay hủy) => ghi đè số đếm.
- (Sau này) đọc từ Vexere khi đã khảo sát được trang hiện số lượt đi/hủy của khách.
"""

import json
import re

TRUSTED_TRIPS = 3       # đi từ 3 lượt => cho thanh toán tại văn phòng / lên xe
MANY_CANCELS = 2        # hủy từ 2 lần (hoặc hủy nhiều hơn số lượt đi) => "hủy nhiều"


def norm_phone(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("84") and len(d) == 11:
        d = "0" + d[2:]
    return d if re.fullmatch(r"0\d{9}", d) else ""


def _key(phone: str) -> str:
    return f"khach:{phone}"


def get(store, phone: str) -> dict | None:
    """{'trips': int, 'cancels': int, 'source': str} hoặc None nếu chưa có dữ liệu."""
    phone = norm_phone(phone)
    if not phone:
        return None
    raw = store.get_kv(_key(phone))
    if not raw:
        return None
    try:
        h = json.loads(raw)
    except ValueError:
        return None
    return {"trips": int(h.get("trips", 0)), "cancels": int(h.get("cancels", 0)), "source": h.get("source", "bot")}


def _save(store, phone: str, h: dict) -> None:
    store.set_kv(_key(phone), json.dumps(h, ensure_ascii=False))


def add_trip(store, phone: str) -> None:
    phone = norm_phone(phone)
    if not phone:
        return
    h = get(store, phone) or {"trips": 0, "cancels": 0, "source": "bot"}
    h["trips"] += 1
    _save(store, phone, h)


def set_manual(store, phone: str, trips: int, cancels: int) -> None:
    phone = norm_phone(phone)
    if not phone:
        raise ValueError("SĐT không hợp lệ")
    _save(store, phone, {"trips": max(0, int(trips)), "cancels": max(0, int(cancels)), "source": "nhân viên"})


def lookup(store, phone: str) -> dict | None:
    """Ưu tiên: số nhân viên ghi tay > tra SĐT trên Vexere > bot tự đếm."""
    from . import vexere
    phone = norm_phone(phone)
    if not phone:
        return None
    mine = get(store, phone)
    if mine and mine["source"] == "nhân viên":
        return mine
    online = vexere.customer_lookup(phone)
    if online:
        return {"trips": max(online["trips"], (mine or {}).get("trips", 0)), "cancels": online["cancels"],
                "source": "Vexere"}
    return mine


def verdict(h: dict | None) -> str:
    """TRUSTED: khách quen; MANY_CANCELS: đi ít mà hủy nhiều; NEW: đi ít / chưa có dữ liệu."""
    if not h:
        return "NEW"
    if h["trips"] >= TRUSTED_TRIPS and h["cancels"] <= h["trips"]:
        return "TRUSTED"
    if h["cancels"] >= MANY_CANCELS or h["cancels"] > h["trips"]:
        return "MANY_CANCELS"
    return "NEW"
