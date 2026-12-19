"""VPS Linux: nạp phiên đăng nhập Vexere (data/vexere_state.json, xuất từ máy Windows) vào trình duyệt của bot.

Hồ sơ trình duyệt chép từ Windows không dùng được trên Linux (bị mã hóa theo máy), nên xóa đi và tạo lại từ file này.
Nạp xong file bị xóa (chứa phiên đăng nhập). Chạy khi bot ĐANG TẮT.
"""

import json
import shutil
import sys
import time

from app import config, vexere

STATE = config.ROOT / "data" / "vexere_state.json"
KEEP_DAYS = 30


def fix_cookies(cookies: list[dict], now: float | None = None) -> list[dict]:
    """Cookie phiên (expires=-1) sẽ mất khi trình duyệt tắt => cho sống KEEP_DAYS ngày để bot khởi động lại vẫn còn."""
    now = time.time() if now is None else now
    out = []
    for c in cookies:
        c = dict(c)
        if c.get("expires", -1) in (-1, None) or c["expires"] <= 0:
            c["expires"] = now + KEEP_DAYS * 86400
        out.append(c)
    return out


def main() -> int:
    if not STATE.exists():
        print(f"[LOI] Không thấy {STATE}. Trên máy văn phòng chạy gui_dang_nhap_vexere.bat.")
        return 1
    state = json.loads(STATE.read_text(encoding="utf-8"))
    for d in vexere.PROFILE.parent.glob("vexere_profile*"):
        shutil.rmtree(d, ignore_errors=True)
    from playwright.sync_api import sync_playwright
    ok = False
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(vexere.PROFILE), headless=True)
        try:
            if state.get("cookies"):
                ctx.add_cookies(fix_cookies(state["cookies"]))
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for o in state.get("origins", []):
                items = o.get("localStorage") or []
                if items:
                    page.goto(o["origin"], wait_until="domcontentloaded", timeout=60000)
                    page.evaluate("items => { for (const it of items) localStorage.setItem(it.name, it.value); }", items)
            page.goto(vexere.BASE_URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector("#bms-header", state="attached", timeout=30000)
                ok = True
            except Exception:
                page.screenshot(path=str(config.ROOT / "data" / "vexere_can_dang_nhap.png"))
        finally:
            ctx.close()
    STATE.unlink(missing_ok=True)
    if ok:
        print("[OK] Bot trên VPS đã đăng nhập Vexere.")
        return 0
    print("[LOI] Vexere không nhận phiên đăng nhập này. Trên máy văn phòng chạy xem_vexere.bat đăng nhập lại, "
          "rồi chạy gui_dang_nhap_vexere.bat.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
