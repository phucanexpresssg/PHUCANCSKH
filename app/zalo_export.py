"""Xuất lịch sử chat Zalo OA (đã che thông tin cá nhân) để tham khảo cách nhân viên trả lời khách.

Dùng quyền truy cập Zalo OA mà bot đang dùng (token lưu trong data/phucan.db).
Tin bot/hệ thống đã gửi được đánh dấu BOT; tin còn lại phía OA là NHÂN VIÊN.
"""

import json
import re
import time
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .channels.zalo import TOKEN_ERRORS, ZaloClient
from .store import Store

RECENT_URL = "https://openapi.zalo.me/v2.0/oa/listrecentchat"
CONV_URL = "https://openapi.zalo.me/v2.0/oa/conversation"
PAGE = 10  # Zalo trả tối đa 10 mục mỗi lần
TZ = ZoneInfo("Asia/Ho_Chi_Minh")

_PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")
_LONG_NUM = re.compile(r"(?<!\d)\d{8,}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_SURNAMES = ("Nguyễn|Trần|Lê|Phạm|Hoàng|Huỳnh|Phan|Vũ|Võ|Đặng|Bùi|Đỗ|Hồ|Ngô|Dương|Lý|Trương|Tưởng|Đinh|Đoàn|"
             "Lâm|Mai|Trịnh|Lưu|Tô|Tạ|Cao|Châu|Thái|Lương|Phùng|Hà|Kiều|Văn|Quách|La|Từ|Tăng|Diệp|Triệu")
# Họ người Việt + 1–4 chữ tiếp theo (có thể viết thường/IN HOA): "Nguyễn Văn An", "TRƯƠNG NHẬT XUÂN MAI"
_FULLNAME = re.compile(r"(?<!\w)(?i:" + _SURNAMES + r")(?:\s+[^\W\d_]{1,7}){1,4}(?!\w)")
NON_TEXT = {"photo": "(ảnh)", "image": "(ảnh)", "sticker": "(sticker)", "gif": "(ảnh động)",
            "file": "(tệp)", "voice": "(ghi âm)", "audio": "(ghi âm)", "video": "(video)",
            "link": "(liên kết)", "location": "(vị trí)"}


def mask(text: str, names: list[str] | None = None) -> str:
    """Che SĐT, số tài khoản/số dài, email và tên khách xuất hiện trong tin."""
    out = _PHONE.sub(lambda m: re.sub(r"\D", "", m.group())[:2] + "xx…", text or "")
    out = _LONG_NUM.sub("[số đã che]", out)
    out = _EMAIL.sub("[email đã che]", out)
    for n in names or []:
        if n and len(n.strip()) >= 3:  # chỉ khớp nguyên từ, tránh che nhầm giữa chữ ("nhân" -> "n[tên]")
            out = re.sub(r"(?<!\w)" + re.escape(n.strip()) + r"(?!\w)", "[tên khách]", out, flags=re.IGNORECASE)
    return _FULLNAME.sub(lambda m: m.group() if _is_place(m.group()) else "[họ tên]", out)


_PLACES: str | None = None


def _is_place(text: str) -> bool:
    """Tên đường/địa danh có trong tài liệu nhà xe (Lê Hồng Phong, Mai Chí Thọ...) thì không che."""
    global _PLACES
    if _PLACES is None:
        from . import config
        _PLACES = " ".join(f.read_text(encoding="utf-8") for f in config.ROOT.joinpath("kien_thuc").glob("*.md")).lower()
        _PLACES = " ".join(_PLACES.split())
    t = " ".join(text.lower().split())
    words = t.split()
    # đúng cả cụm, hoặc bỏ bớt chữ cuối vẫn là địa danh (ví dụ "Lê Hồng Phong giúp")
    return any(" ".join(words[:k]) in _PLACES for k in range(len(words), 1, -1) if len(words[:k]) >= 2
               and " ".join(words[:k]) not in {"nguyễn văn", "nguyễn thị", "trần văn", "trần thị", "lê văn", "lê thị"})


class Exporter:
    def __init__(self, store: Store, client: ZaloClient | None = None, pause: float = 0.15):
        self.store = store
        self.client = client or ZaloClient(store)
        self.pause = pause

    def _get(self, url: str, data: dict, retried: bool = False) -> list[dict]:
        r = httpx.get(url, params={"data": json.dumps(data)},
                      headers={"access_token": self.client._token()}, timeout=20)
        body = r.json()
        err = body.get("error", 0)
        if err in TOKEN_ERRORS and not retried:
            self.client._refresh()
            return self._get(url, data, retried=True)
        if err != 0:
            raise RuntimeError(f"Zalo trả lỗi: {body}")
        if self.pause:
            time.sleep(self.pause)
        return body.get("data") or []

    def recent_items(self, max_convs: int) -> list[dict]:
        items, offset = [], 0
        while len(items) < max_convs * 2 and offset < 10000:
            page = self._get(RECENT_URL, {"offset": offset, "count": PAGE})
            if not page:
                break
            items += page
            offset += PAGE
            if len({i for it in items for i in (it.get("from_id"), it.get("to_id"))}) > max_convs + 1:
                break
        return items

    @staticmethod
    def oa_id(items: list[dict]) -> str:
        """ID của OA là ID xuất hiện trong hầu hết các tin (gửi hoặc nhận)."""
        c = Counter()
        for it in items:
            c.update({str(it.get("from_id")), str(it.get("to_id"))})
        return c.most_common(1)[0][0] if c else ""

    def user_messages(self, user_id: str, max_msgs: int) -> list[dict]:
        msgs, offset = [], 0
        while len(msgs) < max_msgs:
            page = self._get(CONV_URL, {"user_id": user_id, "offset": offset, "count": PAGE})
            if not page:
                break
            msgs += page
            offset += PAGE
            if len(page) < PAGE:
                break
        return sorted(msgs[:max_msgs], key=lambda m: m.get("time") or 0)

    def run(self, max_convs: int = 300, max_msgs: int = 60, progress=print) -> tuple[str, dict]:
        items = self.recent_items(max_convs)
        oa = self.oa_id(items)
        users: list[str] = []
        for it in items:
            for uid in (str(it.get("from_id")), str(it.get("to_id"))):
                if uid and uid != oa and uid != "None" and uid not in users:
                    users.append(uid)
        users = users[:max_convs]
        bot_hashes = self.store.bot_sent_hashes()
        stats = Counter()
        blocks = []
        for n, uid in enumerate(users, 1):
            progress(f"Đang tải cuộc chat {n}/{len(users)}...")
            try:
                msgs = self.user_messages(uid, max_msgs)
            except RuntimeError as e:
                progress(f"  bỏ qua: {e}")
                continue
            names = sorted({m.get("from_display_name", "") for m in msgs if str(m.get("from_id")) == uid}
                           | {m.get("to_display_name", "") for m in msgs if str(m.get("to_id")) == uid},
                           key=len, reverse=True)
            lines = []
            for m in msgs:
                raw = m.get("message")
                text = raw if isinstance(raw, str) and raw.strip() else NON_TEXT.get(m.get("type"), "(không phải chữ)")
                from_user = str(m.get("from_id")) == uid
                if from_user:
                    who = "KHÁCH"
                elif Store.text_hash(text) in bot_hashes:
                    who = "BOT"
                else:
                    who = "NHÂN VIÊN"
                stats[who] += 1
                t = datetime.fromtimestamp((m.get("time") or 0) / 1000, TZ).strftime("%d/%m %H:%M")
                lines.append(f"[{t}] {who}: {mask(text, names)}")
            if lines:
                blocks.append(f"=== Khách {len(blocks) + 1} ({len(lines)} tin) ===\n" + "\n".join(lines))
        stats["cuộc chat"] = len(blocks)
        head = (f"LỊCH SỬ CHAT ZALO OA – xuất lúc {datetime.now(TZ):%d/%m/%Y %H:%M}\n"
                f"{len(blocks)} cuộc chat | khách {stats['KHÁCH']} tin | nhân viên {stats['NHÂN VIÊN']} tin | "
                f"bot {stats['BOT']} tin\nĐã che SĐT, số tài khoản, email và tên khách. "
                "KHÔNG gửi file này vào nhóm chung.\n\n")
        return head + "\n\n".join(blocks) + "\n", dict(stats)
