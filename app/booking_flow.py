"""Đơn bot tự đặt trên Vexere, theo các bước:

1. Bot giữ chỗ và gửi khách thông tin vé (chưa báo điều hành).
2. Khách xác nhận (nhắn "đúng rồi", thả cảm xúc) hoặc 5 phút không trả lời => bot gửi thông tin chuyển khoản.
3. Khách gửi ảnh chuyển khoản => phiếu đầy đủ (khách, chuyến, giường, GIÁ VÉ, giao dịch) lên trang điều hành,
   nhân viên kiểm tra tiền đã vào và bấm xác nhận.
"""

import json
import threading
import time

PAY_AFTER_SECONDS = 5 * 60   # khách im 5 phút sau khi nhận thông tin vé => tự gửi thanh toán
KEEP_SECONDS = 24 * 3600     # đơn quá 1 ngày chưa có ảnh chuyển khoản thì bỏ theo dõi
PREFIX = "booking:"
MIN_SEAT_PRICE, MAX_SEAT_PRICE = 150_000, 2_000_000

_lock = threading.Lock()


def valid_amount(amount, seats: int) -> int:
    """Tổng tiền hợp lý thì trả lại, không thì 0 (để nhân viên gửi thanh toán)."""
    try:
        amount = int(amount or 0)
    except (TypeError, ValueError):
        return 0
    seats = max(1, seats)
    return amount if amount % 1000 == 0 and MIN_SEAT_PRICE * seats <= amount <= MAX_SEAT_PRICE * seats else 0


def start(store, conv_key: str, channel: str, details: dict, amount: int) -> None:
    with _lock:
        store.set_kv(PREFIX + conv_key, json.dumps(
            {"channel": channel, "details": details, "amount": amount, "ts": time.time(), "pay_sent": False},
            ensure_ascii=False))


def get(store, conv_key: str) -> dict | None:
    raw = store.get_kv(PREFIX + conv_key)
    if not raw:
        return None
    try:
        b = json.loads(raw)
    except ValueError:
        return None
    return b if time.time() - b.get("ts", 0) <= KEEP_SECONDS else None


def claim_payment(store, conv_key: str) -> dict | None:
    """Đánh dấu đã gửi thanh toán (chỉ 1 lần mỗi đơn). Trả về đơn nếu bên gọi được quyền gửi, None nếu không."""
    with _lock:
        b = get(store, conv_key)
        if not b or b["pay_sent"]:
            return None
        b["pay_sent"], b["pay_ts"] = True, time.time()
        store.set_kv(PREFIX + conv_key, json.dumps(b, ensure_ascii=False))
        return b


def due(store) -> list[str]:
    """Các khách đã nhận thông tin vé quá 5 phút mà chưa được gửi thanh toán."""
    now, out = time.time(), []
    for key, raw in store.kv_items(PREFIX):
        try:
            b = json.loads(raw or "null")
        except ValueError:
            continue
        if b and not b.get("pay_sent") and PAY_AFTER_SECONDS <= now - b.get("ts", 0) <= KEEP_SECONDS:
            out.append(key[len(PREFIX):])
    return out


def office(store, conv_key: str) -> dict | None:
    """Khách quen trả tại văn phòng: không tự gửi thanh toán nữa. Trả về đơn (nếu có)."""
    with _lock:
        b = get(store, conv_key)
        if b:
            b["pay_sent"], b["office"] = True, True
            store.set_kv(PREFIX + conv_key, json.dumps(b, ensure_ascii=False))
        return b


def finish(store, conv_key: str) -> dict | None:
    """Khách đã gửi ảnh chuyển khoản: lấy đơn ra (để gắn vào phiếu điều hành) và ngừng theo dõi."""
    with _lock:
        b = get(store, conv_key)
        if b:
            store.set_kv(PREFIX + conv_key, "")
        return b
