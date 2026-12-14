import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _get(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


# Nhà cung cấp AI: "claude" (mặc định) hoặc "openai"
PROVIDER = _get("PHUCAN_PROVIDER", "claude").lower()
CLAUDE_MODEL = _get("PHUCAN_MODEL", "claude-opus-5-5")
CLAUDE_EFFORT = _get("PHUCAN_EFFORT", "low")
# Model OpenAI (khi PHUCAN_PROVIDER=openai). Đổi sang model tài khoản OpenAI của nhà xe dùng được.
OPENAI_MODEL = _get("PHUCAN_OPENAI_MODEL", "gpt-5-mini")

FB_PAGE_ID = _get("FB_PAGE_ID")
FB_PAGE_ACCESS_TOKEN = _get("FB_PAGE_ACCESS_TOKEN")
# Nhiều Page: FB_PAGE_TOKENS=ID_PAGE_1:TOKEN_1,ID_PAGE_2:TOKEN_2
FB_PAGES: dict[str, str] = {}
for _item in _get("FB_PAGE_TOKENS").split(","):
    _pid, _, _tok = _item.strip().partition(":")
    # chịu được lỗi dán thừa (vd "FB_PAGE_TOKENS=FB_PAGE_TOKENS=123:..."): ID Page chỉ lấy dãy số cuối
    _pid = ([""] + __import__("re").findall(r"\d{5,}", _pid))[-1]
    _tok = _tok.strip().strip('"').strip("'").strip()
    if _pid and _tok:
        FB_PAGES[_pid] = _tok
if FB_PAGE_ID and FB_PAGE_ACCESS_TOKEN:
    FB_PAGES.setdefault(FB_PAGE_ID, FB_PAGE_ACCESS_TOKEN)


def fb_token(page_id: str = "") -> str:
    """Token của đúng Page; không rõ Page thì dùng token mặc định / Page đầu tiên."""
    if page_id and page_id in FB_PAGES:
        return FB_PAGES[page_id]
    return FB_PAGE_ACCESS_TOKEN or next(iter(FB_PAGES.values()), "")
FB_APP_SECRET = _get("FB_APP_SECRET")
FB_VERIFY_TOKEN = _get("FB_VERIFY_TOKEN")
FB_GRAPH_VERSION = _get("FB_GRAPH_VERSION", "v21.0")

ZALO_APP_ID = _get("ZALO_APP_ID")
ZALO_APP_SECRET = _get("ZALO_APP_SECRET")
ZALO_OA_SECRET = _get("ZALO_OA_SECRET")
ZALO_REFRESH_TOKEN = _get("ZALO_REFRESH_TOKEN")
# Mã xác thực tên miền do Zalo cấp (phần ký tự trong thẻ meta / tên file zalo_verifier...html)
ZALO_SITE_VERIFICATION = _get("ZALO_SITE_VERIFICATION")
ZALO_VERIFY_SIGNATURE = _get("ZALO_VERIFY_SIGNATURE", "true").lower() == "true"

TELEGRAM_BOT_TOKEN = _get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _get("TELEGRAM_CHAT_ID")

ADMIN_TOKEN = _get("ADMIN_TOKEN")
# Tài khoản nhận tiền của nhà xe, dùng để đối chiếu ảnh chuyển khoản khách gửi
PAYMENT_BANK = _get("PAYMENT_BANK", "MB")
PAYMENT_ACCOUNT_NAME = _get("PAYMENT_ACCOUNT_NAME", "NGUYEN THI PHUONG DUNG")
PAYMENT_ACCOUNT_NUMBER = _get("PAYMENT_ACCOUNT_NUMBER", "0978253953")
# Địa chỉ công khai của máy chủ bot, ví dụ https://bot.phucanexpress.vn (để gửi ảnh cho khách)
PUBLIC_BASE_URL = _get("PUBLIC_BASE_URL")
HANDOFF_PAUSE_HOURS = float(_get("HANDOFF_PAUSE_HOURS", "12"))
# Nhân viên nhắn tay cho khách (Zalo OA / hộp thư Page) => bot im với khách đó trong bao nhiêu giờ
# Khách nhắn nhiều tin liền nhau: chờ bấy nhiêu giây sau tin cuối rồi gộp lại trả lời 1 lần
MESSAGE_DEBOUNCE_SECONDS = float(_get("MESSAGE_DEBOUNCE_SECONDS", "6"))
# Câu trả lời dài hơn số ký tự này thì tự rút gọn lại (0 = tắt)
MAX_REPLY_CHARS = int(_get("MAX_REPLY_CHARS", "280")) or 10**9
STAFF_REPLY_PAUSE_HOURS = float(_get("STAFF_REPLY_PAUSE_HOURS", "1"))
# Khách im lâu khi đặt vé dở => bot tự nhắn nhắc (1 = bật, mặc định tắt)
FOLLOWUP_ENABLED = _get("FOLLOWUP_ENABLED", "0") == "1"
CONVERSATION_RESET_HOURS = float(_get("CONVERSATION_RESET_HOURS", "24"))
DB_PATH = str(ROOT / _get("DB_PATH", "data/phucan.db"))
KB_DIR = ROOT / "kien_thuc"


def _version() -> str:
    """Mã bản code đang chạy (để biết máy đã chạy cap_nhat.bat chưa)."""
    import subprocess
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%h %cd", "--date=format:%d/%m %H:%M"],
                             cwd=ROOT, capture_output=True, text=True, timeout=5).stdout.strip()
        return out or "?"
    except Exception:
        return "?"


VERSION = _version()
