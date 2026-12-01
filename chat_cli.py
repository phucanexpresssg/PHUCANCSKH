"""Chat thử với trợ lý ngay trên máy, không cần Facebook/Zalo.

Cách dùng:
    python chat_cli.py              # giả lập khách nhắn Inbox
    python chat_cli.py FB_COMMENT   # giả lập kênh bình luận công khai
Gõ /moi để bắt đầu hội thoại mới, /thoat để thoát.
"""

import os
import sys
import uuid

from app import config
from app.agent import create_agent
from app.store import Store


def check_setup() -> bool:
    if config.PROVIDER == "openai":
        key_name, prefix, model = "OPENAI_API_KEY", "sk-", config.OPENAI_MODEL
    else:
        key_name, prefix, model = "ANTHROPIC_API_KEY", "sk-ant-", config.CLAUDE_MODEL
    key = os.getenv(key_name, "").strip()
    if not key:
        if not (config.ROOT / ".env").exists():
            print("LỖI: không tìm thấy file .env trong thư mục", config.ROOT)
            if (config.ROOT / ".env.txt").exists():
                print("Notepad đã lưu nhầm thành .env.txt. Hãy đổi tên file đó thành .env (bỏ đuôi .txt).")
            else:
                print(f"Hãy chạy cai_dat.bat để tạo file .env, rồi điền {key_name}.")
            return False
        print(f"LỖI: chưa có khóa API. Mở file .env bằng Notepad, điền vào dòng")
        print(f"{key_name}={prefix}...   (dán liền sau dấu =, không có dấu cách, không có ngoặc kép)")
        print("rồi bấm Ctrl+S để lưu và chạy lại.")
        return False
    if not key.startswith(prefix):
        print(f"CẢNH BÁO: khóa {key_name} thường bắt đầu bằng '{prefix}'. Kiểm tra lại đã dán đúng khóa chưa.")
    print(f"AI: {config.PROVIDER} | Model: {model} | Khóa API: {key[:8]}...{key[-4:]}")
    return True


def main() -> None:
    if not check_setup():
        return
    channel = sys.argv[1] if len(sys.argv) > 1 else "FB_INBOX"
    store = Store("data/chat_cli.db")
    agent = create_agent(store)
    conv = f"cli:{uuid.uuid4().hex[:8]}"
    print(f"Kênh giả lập: {channel}. Gõ /moi để đổi khách, /thoat để thoát.\n")
    while True:
        try:
            text = input("Khách: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/thoat":
            break
        if text == "/moi":
            conv = f"cli:{uuid.uuid4().hex[:8]}"
            print("--- Hội thoại mới ---\n")
            continue
        try:
            answer = agent.reply(conv, channel, text)
        except Exception as e:  # hiện lỗi ngắn gọn thay vì cả trang lỗi kỹ thuật
            print(f"\nLỖI: {type(e).__name__}: {e}\n")
            print("Chụp màn hình dòng LỖI ở trên gửi cho người hỗ trợ kỹ thuật.\n")
            continue
        if answer is None:
            print("Bot: (đang tạm dừng, chờ nhân viên điều hành. Gõ /moi để thử khách khác)\n")
        else:
            print(f"Bot: {answer}\n")


if __name__ == "__main__":
    main()
