"""Bot học nhân viên.

Khi nhân viên nhắn tay cho khách (Zalo OA / hộp thư Page), hệ thống ghi lại cặp
"khách hỏi -> nhân viên trả lời" thành BÀI HỌC CHỜ DUYỆT. Quản lý xem trên /admin,
sửa cho gọn (xóa tên/thông tin riêng của khách) rồi bấm duyệt. Chỉ bài đã duyệt
mới được đưa cho bot làm mẫu khi khách hỏi câu tương tự.

- Số dài (SĐT, số tài khoản: từ 8 chữ số) tự che thành [số] trước khi lưu.
- Bài chờ duyệt / bỏ qua tự xóa sau 30 ngày (có chứa tin của khách).
- Bài học chỉ là mẫu cách trả lời: tài liệu, giá, lịch chuyến và công cụ luôn đứng trên.
"""

import json
import re
import time
import unicodedata

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conv_key TEXT NOT NULL DEFAULT '',
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
"""
STATUSES = ("pending", "approved", "rejected")
CUSTOMER_WINDOW = 2 * 3600   # tin nhân viên trả lời trong 2 giờ sau tin khách mới ghép thành bài
MERGE_WINDOW = 15 * 60       # nhân viên nhắn nhiều tin liền nhau => gộp vào cùng 1 bài
PURGE_AFTER = 30 * 86400
MIN_ANSWER = 12              # bỏ tin quá ngắn ("dạ", "ok ạ")
_LONG_NUM = re.compile(r"(?<![\d])(?:\+?\d[\s.\-]?){8,}(?![\d])")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")
_STOP = {"a", "ah", "ak", "ad", "da", "dạ", "vay", "nhe", "nha", "anh", "chi", "em", "minh", "toi", "ban", "cho", "hoi",
         "la", "co", "khong", "ko", "k", "thi", "ma", "va", "voi", "cua", "duoc", "di", "nao", "gi", "sao", "the",
         "nay", "do", "o", "oi", "shop", "nha", "xe", "ben", "lam", "can", "muon", "biet", "u", "uh", "vang", "roi"}


def _ensure(store) -> None:
    if getattr(store, "_lessons_ready", False):
        return
    with store._lock:
        store._db.executescript(_SCHEMA)
        store._db.commit()
    store._lessons_ready = True


def mask(text: str) -> str:
    text = _EMAIL.sub("[email]", text or "")
    return _LONG_NUM.sub(lambda m: "[số]" + (" " if m.group(0).endswith(" ") else ""), text).strip()


def _words(text: str) -> set[str]:
    t = unicodedata.normalize("NFD", (text or "").lower().replace("đ", "d"))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return {w for w in re.findall(r"[a-z0-9]+", t) if len(w) >= 2 and w not in _STOP}


# ---------------- ghi lại ----------------
def record_customer(store, conv: str, text: str) -> None:
    """Nhớ vài tin gần nhất của khách (để ghép với câu nhân viên trả lời)."""
    text = (text or "").strip()
    if not text or text.startswith("(Khách gửi"):
        return
    try:
        old = json.loads(store.get_kv(f"lastcust:{conv}") or "{}")
    except ValueError:
        old = {}
    texts = old.get("texts", []) if time.time() - old.get("t", 0) < CUSTOMER_WINDOW else []
    texts = (texts + [text[:500]])[-3:]
    store.set_kv(f"lastcust:{conv}", json.dumps({"t": time.time(), "texts": texts}, ensure_ascii=False))


def record_staff(store, conv: str, text: str) -> int | None:
    """Nhân viên vừa nhắn tay cho khách => tạo/gộp bài học chờ duyệt. Trả id bài (hoặc None nếu bỏ qua)."""
    text = (text or "").strip()
    if len(text) < MIN_ANSWER:
        return None
    try:
        last = json.loads(store.get_kv(f"lastcust:{conv}") or "{}")
    except ValueError:
        return None
    if not last.get("texts") or time.time() - last.get("t", 0) > CUSTOMER_WINDOW:
        return None  # không biết khách hỏi gì => không học
    _ensure(store)
    question, answer, now = mask("\n".join(last["texts"])), mask(text), time.time()
    with store._lock:
        row = store._db.execute(
            "SELECT id, question, answer, updated_at FROM lessons WHERE conv_key=? AND status='pending' "
            "ORDER BY id DESC LIMIT 1", (conv,)).fetchone()
        if row and now - row["updated_at"] < MERGE_WINDOW and row["question"] == question:
            store._db.execute("UPDATE lessons SET answer=?, updated_at=? WHERE id=?",
                              (f"{row['answer']}\n{answer}", now, row["id"]))
            store._db.commit()
            return row["id"]
        cur = store._db.execute(
            "INSERT INTO lessons (conv_key, question, answer, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'pending', ?, ?)", (conv, question, answer, now, now))
        store._db.commit()
        return cur.lastrowid


# ---------------- quản trị ----------------
def list_lessons(store, status: str = "pending") -> list[dict]:
    _ensure(store)
    with store._lock:
        store._db.execute("DELETE FROM lessons WHERE status!='approved' AND created_at<?",
                          (time.time() - PURGE_AFTER,))
        store._db.commit()
        rows = store._db.execute("SELECT * FROM lessons WHERE status=? ORDER BY id DESC LIMIT 300",
                                 (status,)).fetchall()
    return [dict(r) for r in rows]


def count_pending(store) -> int:
    _ensure(store)
    with store._lock:
        return store._db.execute("SELECT COUNT(*) FROM lessons WHERE status='pending'").fetchone()[0]


def add(store, question: str, answer: str) -> int:
    """Quản lý tự viết bài học (đã duyệt luôn)."""
    _ensure(store)
    now = time.time()
    with store._lock:
        cur = store._db.execute(
            "INSERT INTO lessons (conv_key, question, answer, status, created_at, updated_at) "
            "VALUES ('', ?, ?, 'approved', ?, ?)", (mask(question), mask(answer), now, now))
        store._db.commit()
        return cur.lastrowid


def update(store, lesson_id: int, question: str | None = None, answer: str | None = None,
           status: str | None = None) -> bool:
    _ensure(store)
    if status is not None and status not in STATUSES:
        raise ValueError("trạng thái không hợp lệ")
    with store._lock:
        row = store._db.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
        if not row:
            return False
        q = mask(question) if question is not None else row["question"]
        a = mask(answer) if answer is not None else row["answer"]
        if not q.strip() or not a.strip():
            raise ValueError("câu hỏi và câu trả lời không được để trống")
        store._db.execute("UPDATE lessons SET question=?, answer=?, status=?, updated_at=? WHERE id=?",
                          (q, a, status or row["status"], time.time(), lesson_id))
        store._db.commit()
    return True


def delete(store, lesson_id: int) -> bool:
    _ensure(store)
    with store._lock:
        cur = store._db.execute("DELETE FROM lessons WHERE id=?", (lesson_id,))
        store._db.commit()
    return cur.rowcount > 0


# ---------------- bot dùng ----------------
def relevant(store, text: str, k: int = 3) -> list[dict]:
    """Bài đã duyệt giống câu khách hỏi nhất (trùng ít nhất 2 từ có nghĩa)."""
    words = _words(text)
    if len(words) < 2:
        return []
    _ensure(store)
    with store._lock:
        rows = store._db.execute("SELECT id, question, answer FROM lessons WHERE status='approved'").fetchall()
    scored = []
    for r in rows:
        qw = _words(r["question"])
        common = len(words & qw)
        if common >= 2 and common / max(1, min(len(words), len(qw))) >= 0.4:
            scored.append((common / len(words | qw), dict(r)))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:k]]


def note(store, text: str) -> str:
    found = relevant(store, text)
    if not found:
        return ""
    items = "\n".join(f"- Khách: {r['question'][:300]}\n  Nhân viên: {r['answer'][:500]}" for r in found)
    return ("[KINH NGHIỆM NHÂN VIÊN (quản lý đã duyệt) cho câu hỏi tương tự — học CÁCH trả lời, giọng văn:\n"
            f"{items}\n"
            "Nếu khác tài liệu, giá, lịch chuyến hoặc kết quả công cụ thì THEO tài liệu/công cụ. Không chép tên, SĐT, "
            "ngày giờ, số giường của khách cũ; không hứa đã giữ chỗ/đã nhận tiền nếu chưa gọi công cụ.]\n")
