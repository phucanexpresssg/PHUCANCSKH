"""Khảo sát giao diện Vexere để viết chức năng tra/giữ giường cho bot.

Mở 1 trình duyệt riêng (hồ sơ lưu ở data/vexere_profile, KHÔNG lưu mật khẩu).
Nhân viên tự đăng nhập, tự mở từng trang; mỗi trang bấm Enter trong cửa sổ đen để
chụp CẤU TRÚC trang (đã che tên, SĐT, số) vào data/vexere_khao_sat.txt.
"""

import re
import sys

from app import config
from app.zalo_export import mask

OUT = config.ROOT / "data" / "vexere_khao_sat.txt"
PROFILE = config.ROOT / "data" / "vexere_profile"
KEEP_ATTRS = {"id", "class", "name", "type", "role", "aria-label", "placeholder", "title", "href", "disabled",
              "aria-disabled", "aria-selected", "aria-checked", "value"}

# Lấy cấu trúc trang: bỏ script/style/svg/ảnh, chỉ giữ thuộc tính hữu ích, chữ rút gọn
JS = """(keep) => {
  const skip = new Set(['SCRIPT','STYLE','SVG','NOSCRIPT','IMG','PICTURE','VIDEO','IFRAME','LINK','META','PATH']);
  const walk = (el, depth) => {
    if (skip.has(el.tagName) || depth > 40) return '';
    const st = getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return '';
    let attrs = '';
    for (const a of el.attributes) {
      if (keep.includes(a.name) || a.name.startsWith('data-')) attrs += ` ${a.name}="${String(a.value).slice(0, 80)}"`;
    }
    const pad = '  '.repeat(depth);
    let own = '';
    for (const n of el.childNodes) if (n.nodeType === 3) own += n.textContent;
    own = own.replace(/\\s+/g, ' ').trim().slice(0, 60);
    let out = `${pad}<${el.tagName.toLowerCase()}${attrs}>${own ? ' ' + own : ''}\\n`;
    for (const c of el.children) out += walk(c, depth + 1);
    return out;
  };
  return walk(document.body, 0);
}"""


def clean(text: str) -> str:
    text = mask(text)
    return re.sub(r"\d{5,}", lambda m: "9" * len(m.group()), text)  # mã vé, số dài


def main() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Chưa cài playwright. Chạy file xem_vexere.bat (tự cài).")
        return
    url = config._get("VEXERE_URL") or (sys.argv[1] if len(sys.argv) > 1 else "")
    OUT.parent.mkdir(exist_ok=True)
    parts = []
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(PROFILE), headless=False, viewport=None,
                                                   args=["--start-maximized"])
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if url:
            page.goto(url)
        print("\nTrình duyệt đã mở. Anh/chị TỰ ĐĂNG NHẬP Vexere trên cửa sổ đó (gõ địa chỉ nếu cần).")
        print("Rồi lần lượt mở các trang: 1) danh sách chuyến  2) sơ đồ giường 1 chuyến  3) hộp giữ chỗ (KHÔNG bấm lưu).")
        print("Mỗi khi đang ở 1 trang cần chụp, quay lại cửa sổ đen này và bấm Enter. Gõ q rồi Enter để kết thúc.\n")
        n = 0
        while True:
            cmd = input(f"[{n} trang đã chụp] Enter = chụp trang hiện tại, q = xong: ").strip().lower()
            if cmd == "q":
                break
            page = ctx.pages[-1]  # tab đang mở mới nhất
            try:
                body = page.evaluate(JS, sorted(KEEP_ATTRS))
                frames = [f for f in page.frames if f != page.main_frame]
                for f in frames:
                    try:
                        body += f"\n--- KHUNG (iframe) {f.url[:100]} ---\n" + f.evaluate(JS, sorted(KEEP_ATTRS))
                    except Exception:
                        pass
            except Exception as e:
                print(f"  Lỗi chụp: {e}")
                continue
            n += 1
            parts.append(f"===== TRANG {n}: {page.title()} | {page.url.split('?')[0]} =====\n{clean(body)}")
            OUT.write_text("\n\n".join(parts), encoding="utf-8")
            print(f"  Đã chụp trang {n}.")
        ctx.close()
    print(f"\nXONG. File: {OUT}\nGửi file này cho người hỗ trợ kỹ thuật (đã che tên/SĐT, KHÔNG gửi vào nhóm chung).")


if __name__ == "__main__":
    main()
