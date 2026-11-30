"""Chat thử với trợ lý ngay trên máy, không cần Facebook/Zalo.

Cách dùng:
    python chat_cli.py              # giả lập khách nhắn Inbox
    python chat_cli.py FB_COMMENT   # giả lập kênh bình luận công khai
Gõ /moi để bắt đầu hội thoại mới, /thoat để thoát.
"""

import sys
import uuid

from app.agent import Agent
from app.store import Store


def main() -> None:
    channel = sys.argv[1] if len(sys.argv) > 1 else "FB_INBOX"
    store = Store("data/chat_cli.db")
    agent = Agent(store)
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
        answer = agent.reply(conv, channel, text)
        if answer is None:
            print("Bot: (đang tạm dừng, chờ nhân viên điều hành. Gõ /moi để thử khách khác)\n")
        else:
            print(f"Bot: {answer}\n")


if __name__ == "__main__":
    main()
