"""Kho kiến thức nghiệp vụ: mỗi nhóm nghiệp vụ là một file markdown trong thư mục kien_thuc/.

Dòng nào còn chứa "[CẦN ĐIỀN" bị bỏ qua, để bot không bao giờ đọc chỗ trống cho khách.
Nếu một nhóm không còn nội dung thật, công cụ trả NOT_FOUND và bot chuyển điều hành.
"""

from pathlib import Path

from . import config

CATEGORY_FILES = {
    "TICKET_BOOKING": ["ve_va_dat_cho.md", "diem_don.md"],
    "CHANGE_CANCEL": ["doi_huy_ve.md"],
    "CARGO_SHIPPING": ["gui_hang.md"],
    "COMPLAINT_POLICY": ["khieu_nai.md"],
}
COMMON_FILE = "chung.md"
PLACEHOLDER = "[CẦN ĐIỀN"


def _clean(path: Path) -> str:
    if not path.exists():
        return ""
    lines = [
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if PLACEHOLDER not in line and not line.lstrip().startswith("<!--")
    ]
    return "\n".join(lines).strip()


def _has_content(text: str) -> bool:
    """Có ít nhất một dòng nội dung (không chỉ tiêu đề)."""
    return any(line.strip() and not line.lstrip().startswith("#") for line in text.splitlines())


def query(category: str, question: str, kb_dir: Path | None = None) -> str:
    kb_dir = kb_dir or config.KB_DIR
    filenames = CATEGORY_FILES.get(category)
    if filenames is None:
        return f"KB_ERROR: nhóm '{category}' không tồn tại."
    section = "\n\n".join(t for t in (_clean(kb_dir / f) for f in filenames) if t)
    if not _has_content(section):
        return (
            "NOT_FOUND: chưa có quy định cho nhóm này trong tài liệu. "
            "Không được tự trả lời; hãy báo khách em sẽ chuyển điều hành và gọi handoff_to_human."
        )
    common = _clean(kb_dir / COMMON_FILE)
    return f"Câu hỏi: {question}\n\n=== THÔNG TIN CHUNG ===\n{common}\n\n=== {category} ===\n{section}"


# ---------------- Kiểm tra điểm đón có trong danh sách (chặn bot ghi điểm đón tự bịa lên vé) ----------------
_SYN = [(r"\bvp\b", "van phong"), (r"\bq\.?\s*(\d+)\b", r"quan \1"), (r"\bnga tu\b", "nga 4"), (r"\bnga ba\b", "nga 3"),
        (r"\bnga hai\b", "nga 2"), (r"\bcx\b", "cay xang"), (r"\bbx\b", "ben xe"), (r"\bn([234])\b", r"nga \1"),
        (r"\bsg\b", "sai gon"), (r"\bnt\b", "nha trang")]
_STOP = {"diem", "don", "tai", "o", "gan", "truoc", "cua", "va", "hoac", "khu", "vuc", "cho", "em", "anh", "chi", "ra",
         "p", "phuong", "tp", "thanh", "pho", "cu", "moi", "so"}


def _norm(text: str) -> str:
    import re
    import unicodedata
    t = unicodedata.normalize("NFD", (text or "").lower()).replace("đ", "d").replace("đ", "d")
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9]+", " ", t)
    for pat, rep in _SYN:
        t = re.sub(pat, rep, t)
    return " ".join(t.split())


def pickup_known(pickup: str, kb_dir: Path | None = None) -> bool:
    """Điểm đón có trong tài liệu điểm đón không: mọi chữ chính của tên điểm phải nằm chung 1 dòng tài liệu.
    Trung chuyển tận nơi ở Nha Trang luôn hợp lệ."""
    p = _norm(pickup)
    if not p:
        return False
    if "trung chuyen" in p or "tan noi" in p:
        return True
    words = [w for w in p.split() if w not in _STOP]
    if not words:
        return False
    import re
    lines = [" " + _norm(seg) + " " for line in _clean((kb_dir or config.KB_DIR) / "diem_don.md").splitlines()
             for seg in re.split(r"[→;,:]", line)]  # so từng đoạn: tên điểm không ghép chữ của các điểm khác
    return any(all(f" {w} " in line for w in words) for line in lines)
