"""Máy Windows: xuất phiên đăng nhập Vexere của bot ra data/vexere_state.json để nạp sang VPS Linux.

File này chứa phiên đăng nhập (như chìa khóa tài khoản Vexere): chỉ gửi thẳng lên VPS, KHÔNG gửi Zalo/email.
Phải TẮT bot trước (trình duyệt của bot đang mở thì không đọc được hồ sơ).
"""

import sys

from app import config, vexere

STATE = config.ROOT / "data" / "vexere_state.json"


def main() -> int:
    if not vexere.PROFILE.exists():
        print("[LOI] Máy này chưa đăng nhập Vexere cho bot. Chạy xem_vexere.bat, đăng nhập, đóng lại rồi chạy lại.")
        return 1
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            ctx = p.chromium.launch_persistent_context(str(vexere.PROFILE), headless=True)
        except Exception as e:
            print(f"[LOI] Không mở được hồ sơ Vexere (bot hoặc xem_vexere còn đang chạy?): {str(e).splitlines()[0]}")
            return 1
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(vexere.BASE_URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector("#bms-header", state="attached", timeout=30000)
            except Exception:
                print("[LOI] Phiên Vexere trên máy này đã hết. Chạy xem_vexere.bat, đăng nhập lại, đóng rồi chạy lại.")
                return 1
            STATE.parent.mkdir(parents=True, exist_ok=True)
            ctx.storage_state(path=str(STATE))
        finally:
            ctx.close()
    print(f"[OK] Đã xuất phiên đăng nhập Vexere: {STATE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
