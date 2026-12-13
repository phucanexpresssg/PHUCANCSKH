"""Thử bot đọc DANH SÁCH CHUYẾN trong 1 ngày trên Vexere (để thấy cả chuyến sáng/trưa tăng cường).
Bấm đúp thu_lich_chuyen.bat rồi trả lời các câu hỏi. Chỉ xem, không giữ chỗ."""

import datetime as dt
from pathlib import Path

from app import vexere

if __name__ == "__main__":
    routes = list(vexere.ROUTES)
    print("Chọn tuyến:")
    for i, r in enumerate(routes, 1):
        print(f"  {i}. {r}")
    route = routes[int(input("Gõ số tuyến rồi Enter [1]: ").strip() or "1") - 1]
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).strftime("%d/%m/%Y")
    date = input(f"Ngày đi (dd/mm/yyyy) [{tomorrow}]: ").strip() or tomorrow
    print(f"\nĐang đọc các chuyến {route} ngày {date} (mất khoảng 10–60 giây)...\n")
    times = vexere.day_trips(route, date) or []
    print("CÁC CHUYẾN BOT ĐỌC ĐƯỢC:", ", ".join(times) if times else "(không đọc được)")
    f = Path(__file__).parent / "data" / "vexere_lich_chuyen.txt"
    if f.exists():
        print("\n--- Các ô có giờ bot thấy trên trang (gửi phần này cho người cài bot nếu danh sách trên bị sai) ---")
        print(f.read_text(encoding="utf-8"))
    vexere.shutdown()
