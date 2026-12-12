"""Lưu hội thoại, trạng thái tạm dừng bot, danh sách chuyển giao và token (SQLite)."""

import json
import re
import sqlite3
import threading
import time

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    conv_key TEXT PRIMARY KEY,
    messages TEXT NOT NULL,
    updated_at REAL NOT NULL,
    paused_until REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS handoffs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_key TEXT NOT NULL,
    channel TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    priority TEXT NOT NULL,
    customer_phone TEXT,
    booking_code TEXT,
    summary TEXT NOT NULL,
    created_at REAL NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS seen_events (
    event_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_sent (
    text_hash TEXT PRIMARY KEY,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def normalize_phone(text: str) -> str:
    """'+84 901 234 567' / '84901234567' / '0901.234.567' -> '0901234567'."""
    d = re.sub(r"\D", "", text or "")
    if d.startswith("84") and len(d) == 11:
        d = "0" + d[2:]
    return d if len(d) == 10 and d.startswith("0") else ""


class Store:
    def __init__(self, path: str | None = None):
        self._db = sqlite3.connect(path or config.DB_PATH, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(_SCHEMA)
            cols = {r["name"] for r in self._db.execute("PRAGMA table_info(handoffs)")}
            if "details" not in cols:  # nâng cấp cơ sở dữ liệu cũ
                self._db.execute("ALTER TABLE handoffs ADD COLUMN details TEXT")
            if "resolved_at" not in cols:
                self._db.execute("ALTER TABLE handoffs ADD COLUMN resolved_at REAL")
            self._db.commit()

    # ---------- hội thoại ----------
    def load_messages(self, conv_key: str) -> list:
        with self._lock:
            row = self._db.execute(
                "SELECT messages, updated_at FROM conversations WHERE conv_key=?", (conv_key,)
            ).fetchone()
        if row is None:
            return []
        if time.time() - row["updated_at"] > config.CONVERSATION_RESET_HOURS * 3600:
            return []  # im lặng lâu: bắt đầu hội thoại mới
        return json.loads(row["messages"])

    def load_previous(self, conv_key: str, max_days: float = 14) -> list:
        """Lịch sử lần nhắn trước dù đã quá hạn reset (để hiểu khách nói vé nào); quá max_days thì bỏ."""
        with self._lock:
            row = self._db.execute(
                "SELECT messages, updated_at FROM conversations WHERE conv_key=?", (conv_key,)
            ).fetchone()
        if row is None or time.time() - row["updated_at"] > max_days * 86400:
            return []
        try:
            return json.loads(row["messages"])
        except ValueError:
            return []

    def save_messages(self, conv_key: str, messages: list) -> None:
        with self._lock:
            self._db.execute(
                """INSERT INTO conversations (conv_key, messages, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(conv_key) DO UPDATE SET messages=excluded.messages,
                   updated_at=excluded.updated_at""",
                (conv_key, json.dumps(messages, ensure_ascii=False), time.time()),
            )
            self._db.commit()

    # ---------- tạm dừng bot (nhân viên đang xử lý) ----------
    def pause(self, conv_key: str, hours: float | None = None) -> None:
        until = time.time() + 3600 * (config.HANDOFF_PAUSE_HOURS if hours is None else hours)
        with self._lock:
            self._db.execute(
                """INSERT INTO conversations (conv_key, messages, updated_at, paused_until)
                   VALUES (?, '[]', ?, ?)
                   ON CONFLICT(conv_key) DO UPDATE SET paused_until=excluded.paused_until""",
                (conv_key, time.time(), until),
            )
            self._db.commit()

    def resume(self, conv_key: str) -> None:
        with self._lock:
            self._db.execute("UPDATE conversations SET paused_until=0 WHERE conv_key=?", (conv_key,))
            self._db.execute("UPDATE conversations SET messages='[]' WHERE conv_key IN (?, ?)",
                             (conv_key, "openai|" + conv_key))
            # danh sách Khách đặt vé Tết giữ nguyên, nhân viên tự gọi và tự đánh dấu
            self._db.execute("UPDATE handoffs SET resolved=1, resolved_at=? WHERE conv_key=? AND resolved=0 "
                             "AND reason_code != 'TET_CALLBACK'", (time.time(), conv_key))
            self._db.commit()

    def is_paused(self, conv_key: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT paused_until FROM conversations WHERE conv_key=?", (conv_key,)
            ).fetchone()
        return bool(row) and row["paused_until"] > time.time()

    # ---------- chuyển giao ----------
    def add_handoff(self, conv_key: str, channel: str, data: dict, details: dict | None = None) -> int:
        with self._lock:
            cur = self._db.execute(
                """INSERT INTO handoffs (conv_key, channel, reason_code, priority, customer_phone,
                   booking_code, summary, created_at, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    conv_key,
                    channel,
                    data.get("reason_code", "OUT_OF_SCOPE"),
                    data.get("priority", "NORMAL"),
                    data.get("customer_phone"),
                    data.get("booking_code"),
                    data.get("summary", ""),
                    time.time(),
                    json.dumps(details, ensure_ascii=False) if details else None,
                ),
            )
            self._db.commit()
            return cur.lastrowid

    def find_conv_by_phone(self, phone: str) -> str | None:
        """Tìm khách (conv_key) gần nhất đã cung cấp SĐT này cho bot (qua yêu cầu chuyển điều hành / phiếu đặt vé)."""
        want = normalize_phone(phone)
        if not want:
            return None
        with self._lock:
            rows = self._db.execute(
                "SELECT conv_key, customer_phone, details FROM handoffs ORDER BY created_at DESC LIMIT 2000"
            ).fetchall()
        for r in rows:
            cands = [r["customer_phone"] or ""]
            if r["details"]:
                try:
                    cands.append(str(json.loads(r["details"]).get("customer_phone", "")))
                except ValueError:
                    pass
            if any(normalize_phone(c) == want for c in cands):
                return r["conv_key"]
        return None

    def latest_handoff(self, conv_key: str) -> dict | None:
        with self._lock:
            r = self._db.execute(
                "SELECT * FROM handoffs WHERE conv_key=? ORDER BY created_at DESC LIMIT 1", (conv_key,)
            ).fetchone()
        if not r:
            return None
        d = dict(r)
        d["details"] = json.loads(d["details"]) if d.get("details") else None
        return d

    def list_handoffs(self, include_resolved: bool = False, status: str = "") -> list[dict]:
        """status: 'pending' (chưa xử lý), 'done' (đã xử lý); bỏ trống thì theo include_resolved."""
        if status == "done":
            sql = "SELECT * FROM handoffs WHERE resolved=1 ORDER BY COALESCE(resolved_at, created_at) DESC"
        elif status == "pending" or not include_resolved:
            sql = "SELECT * FROM handoffs WHERE resolved=0 ORDER BY created_at DESC"
        else:
            sql = "SELECT * FROM handoffs ORDER BY created_at DESC"
        with self._lock:
            rows = self._db.execute(sql + " LIMIT 200").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["details"] = json.loads(d["details"]) if d.get("details") else None
            out.append(d)
        return out

    def count_handoffs(self, conv_key: str) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM handoffs WHERE conv_key=?", (conv_key,)).fetchone()[0]

    def count_pending(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM handoffs WHERE resolved=0").fetchone()[0]

    def set_handoff_done(self, handoff_id: int, done: bool) -> str | None:
        """Đánh dấu 1 yêu cầu đã/chưa xử lý. Trả về conv_key (None nếu không có)."""
        with self._lock:
            r = self._db.execute("SELECT conv_key FROM handoffs WHERE id=?", (handoff_id,)).fetchone()
            if not r:
                return None
            self._db.execute("UPDATE handoffs SET resolved=?, resolved_at=? WHERE id=?",
                             (1 if done else 0, time.time() if done else None, handoff_id))
            self._db.commit()
            return r["conv_key"]

    def has_pending(self, conv_key: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM handoffs WHERE conv_key=? AND resolved=0 "
                                    "AND reason_code != 'TET_CALLBACK' LIMIT 1", (conv_key,)).fetchone() is not None

    def pending_handoff(self, conv_key: str, reason_code: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM handoffs WHERE conv_key=? AND reason_code=? AND resolved=0 "
                                 "ORDER BY created_at DESC LIMIT 1", (conv_key, reason_code)).fetchone()
        return dict(r) if r else None

    def get_handoff(self, handoff_id: int) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM handoffs WHERE id=?", (handoff_id,)).fetchone()
        return dict(r) if r else None

    def update_handoff(self, handoff_id: int, summary: str, customer_phone: str | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE handoffs SET summary=?, customer_phone=COALESCE(?, customer_phone) WHERE id=?",
                             (summary, customer_phone or None, handoff_id))
            self._db.commit()

    def add_handoff_image(self, handoff_id: int, name: str) -> None:
        """Gắn thêm 1 ảnh khách gửi vào phiếu (details.images)."""
        with self._lock:
            r = self._db.execute("SELECT details FROM handoffs WHERE id=?", (handoff_id,)).fetchone()
            if not r:
                return
            d = json.loads(r["details"] or "null") or {}
            d["images"] = (d.get("images") or []) + [name]
            self._db.execute("UPDATE handoffs SET details=? WHERE id=?", (json.dumps(d, ensure_ascii=False), handoff_id))
            self._db.commit()

    def unpause(self, conv_key: str, fresh_start: bool = True) -> None:
        """Bật lại bot cho khách. fresh_start: xóa lịch sử chat để bot không nhắc lại việc cũ đã xử lý xong."""
        with self._lock:
            self._db.execute("UPDATE conversations SET paused_until=0 WHERE conv_key=?", (conv_key,))
            if fresh_start:
                self._db.execute("UPDATE conversations SET messages='[]' WHERE conv_key IN (?, ?)",
                                 (conv_key, "openai|" + conv_key))
            self._db.commit()

    def delete_handoff(self, handoff_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM handoffs WHERE id=?", (handoff_id,))
            self._db.commit()
            return cur.rowcount > 0

    # ---------- chống xử lý trùng sự kiện webhook ----------
    def first_time_seen(self, event_id: str) -> bool:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO seen_events (event_id, created_at) VALUES (?, ?)", (event_id, time.time())
                )
                self._db.execute("DELETE FROM seen_events WHERE created_at < ?", (time.time() - 3 * 86400,))
                self._db.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    # ---------- đánh dấu tin do bot/hệ thống gửi (để tách khỏi tin nhân viên khi xuất hội thoại) ----------
    @staticmethod
    def text_hash(text: str) -> str:
        import hashlib
        return hashlib.sha1(" ".join((text or "").split()).encode("utf-8")).hexdigest()

    def mark_bot_sent(self, text: str) -> None:
        if not (text or "").strip():
            return
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO bot_sent (text_hash, created_at) VALUES (?, ?)",
                             (self.text_hash(text), time.time()))
            self._db.commit()

    def is_bot_sent(self, text: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM bot_sent WHERE text_hash=?",
                                    (self.text_hash(text),)).fetchone() is not None

    def bot_sent_hashes(self) -> set[str]:
        """Mã băm mọi tin bot đã gửi: lấy từ bảng bot_sent và lịch sử hội thoại còn lưu."""
        with self._lock:
            out = {r[0] for r in self._db.execute("SELECT text_hash FROM bot_sent")}
            rows = self._db.execute("SELECT messages FROM conversations").fetchall()
        for r in rows:
            try:
                msgs = json.loads(r["messages"])
            except ValueError:
                continue
            for m in msgs:
                if not isinstance(m, dict) or m.get("role") != "assistant":
                    continue
                c = m.get("content")
                parts = [c] if isinstance(c, str) else [b.get("text", "") for b in c or [] if isinstance(b, dict)]
                for t in parts:
                    if t and t.strip():
                        out.add(self.text_hash(t))
        return out

    # ---------- lưu token ----------
    def get_kv(self, key: str) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def kv_items(self, prefix: str) -> list[tuple[str, str]]:
        with self._lock:
            rows = self._db.execute("SELECT key, value FROM kv WHERE key LIKE ? AND value != ''",
                                    (prefix.replace("%", "") + "%",)).fetchall()
        return [(r["key"], r["value"]) for r in rows]

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._db.commit()
