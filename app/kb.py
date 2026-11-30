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
