"""Không để cuộc trò chuyện "chết" khi khách chưa đặt xong vé: khách im lâu thì bot nhắn nhắc nhẹ đúng bước đang dở.

- Mỗi lần bot trả lời khách => ghi mốc thời gian (touch).
- Khách im 10 phút => nhắc lần 1; im thêm 3 tiếng => nhắc lần 2; tối đa 2 lần, rồi thôi.
- Không nhắc: ban đêm (22h–7h), khách đã nói không đặt nữa, nhân viên đang xử lý (bot tạm dừng), vé đã xong.
"""

import datetime as dt
import json
import re
import time
from zoneinfo import ZoneInfo

PREFIX = "followup:"
DELAYS = [10 * 60, 3 * 3600]      # nhắc lần 1 sau 10 phút, lần 2 sau 3 tiếng (tính từ lần nhắn gần nhất)
GIVE_UP = 20 * 3600               # quá 20 tiếng thì thôi (Zalo/Facebook chỉ cho nhắn trong khung giờ nhất định)
QUIET = (22, 7)                   # không nhắn từ 22h tới 7h sáng
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

NO_NEED = re.compile(
    r"(?<!\w)(không|ko|k|khong|hông|hong)\s*(đặt|dat|đi|di|cần|can|mua)\s*(nữa|nua|đâu|dau)?(?!\w)|(?<!\w)thôi(?!\w)|"
    r"để sau|để mai|khi khác|lúc khác|hủy|huỷ|đặt chỗ khác|đặt bên khác|xem lại đã|suy nghĩ thêm|tính sau",
    re.IGNORECASE)


def touch(store, conv_key: str, channel: str) -> None:
    store.set_kv(PREFIX + conv_key, json.dumps({"ts": time.time(), "n": 0, "ch": channel}))


def stop(store, conv_key: str) -> None:
    store.set_kv(PREFIX + conv_key, "")


def quiet(now: float | None = None) -> bool:
    h = dt.datetime.fromtimestamp(now or time.time(), VN_TZ).hour
    return h >= QUIET[0] or h < QUIET[1]


def due(store, now: float | None = None) -> list[tuple[str, str, int]]:
    """[(conv_key, kênh, lần nhắc thứ mấy)] đến giờ nhắc."""
    now = now or time.time()
    if quiet(now):
        return []
    out = []
    for key, raw in store.kv_items(PREFIX):
        try:
            f = json.loads(raw or "null")
        except ValueError:
            continue
        if not f:
            continue
        n, age = f.get("n", 0), now - f.get("ts", 0)
        if age > GIVE_UP or n >= len(DELAYS):
            store.set_kv(key, "")
            continue
        if age >= DELAYS[n]:
            out.append((key[len(PREFIX):], f.get("ch", ""), n + 1))
    return out


def mark(store, conv_key: str, n: int) -> None:
    """Đã nhắc lần n: giữ mốc mới để tính lần sau."""
    raw = store.get_kv(PREFIX + conv_key)
    try:
        f = json.loads(raw or "null")
    except ValueError:
        f = None
    if f:
        f.update(n=n, ts=time.time())
        store.set_kv(PREFIX + conv_key, json.dumps(f))
