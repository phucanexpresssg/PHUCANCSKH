"""Thử tra giường trên Vexere (chỉ xem). Bấm đúp thu_tra_giuong.bat rồi trả lời các câu hỏi."""

import datetime as dt
import sys
from pathlib import Path

from app import vexere


def ask() -> tuple[str, str, str]:
    routes = list(vexere.ROUTES)
    print("Chọn tuyến:")
    for i, r in enumerate(routes, 1):
        print(f"  {i}. {r}")
    n = input("Gõ số tuyến rồi Enter [1]: ").strip() or "1"
    route = routes[int(n) - 1]
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).strftime("%d/%m/%Y")
    date = input(f"Ngày đi (dd/mm/yyyy) [{tomorrow}]: ").strip() or tomorrow
    hour = input("Giờ chuyến (ví dụ 20:00, 22:15) [20:00]: ").strip() or "20:00"
    return route, date, hour


if __name__ == "__main__":
    if not vexere.ROUTES:
        print("LỖI: chưa có mã tuyến. Chạy cap_nhat.bat để lấy bản mới.")
        sys.exit()
    route, date, hour = sys.argv[1:4] if len(sys.argv) >= 4 else ask()
    fixed = vexere.fix_route(route, hour)
    if fixed != route:
        base = route.replace(" (VIP)", "")
        vip = ", ".join(sorted(vexere.VIP_HOURS.get(base, ()))) or "?"
        normal = ", ".join(sorted(vexere.NORMAL_HOURS.get(base, ()))) or "?"
        print(f"\n⚠️ Giờ {hour} của chiều {base} là chuyến {'VIP' if '(VIP)' in fixed else 'XE THƯỜNG'}, nên bot tra "
              f"{fixed}.\n   (Chiều này: xe VIP chạy {vip}; xe thường chạy {normal}.)")
    print(f"\nĐang tra {route} • {hour} • {date} (mất khoảng 10–30 giây)...\n")
    text, seats = vexere.check_seats(route, date, hour)
    print(text)
    if seats:
        from app import seatmap
        out = seatmap.DIR / "thu_so_do.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(seatmap.render_png(seats, f"{route} • {hour} • {date}"))
        print(f"\nẢnh sơ đồ (giống ảnh gửi khách): {out}")
        import os
        if os.name == "nt":
            os.startfile(out)  # mở ảnh để so với Vexere
    if not seats:
        print("\n--- CHẨN ĐOÁN (gửi phần này + ảnh data\\vexere_chan_doan.png cho người cài bot, nhớ che tên/SĐT trên ảnh) ---")
        try:
            for k, v in vexere.diagnose(route, date, hour).items():
                print(f"{k}: {v}")
        except Exception as e:
            print("Không chẩn đoán được:", e)
        f = Path(__file__).parent / "data" / "vexere_bo_nho_mo_sai_chuyen.txt"
        if "WRONG_TRIP" in text and f.exists():
            print("\n--- TRANG VEXERE TỰ MỞ TUYẾN KHÁC (gửi thêm phần này + ảnh data\\vexere_mo_sai_chuyen.png) ---")
            print(f.read_text(encoding="utf-8"))
    vexere.shutdown()
