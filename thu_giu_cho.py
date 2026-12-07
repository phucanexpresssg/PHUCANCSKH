"""Thử bot GIỮ CHỖ 1 giường trên Vexere bằng khách giả "TEST BOT". Giữ xong nhân viên HỦY vé test đó."""

import datetime as dt
import os

os.environ["VEXERE_ENABLED"] = "1"
os.environ["VEXERE_AUTO_HOLD"] = "1"

from app import vexere  # noqa: E402

if __name__ == "__main__":
    routes = list(vexere.ROUTES)
    for i, r in enumerate(routes, 1):
        print(f"  {i}. {r}")
    route = routes[int(input("Gõ số tuyến [1]: ").strip() or "1") - 1]
    tomorrow = (dt.date.today() + dt.timedelta(days=1)).strftime("%d/%m/%Y")
    date = input(f"Ngày đi [{tomorrow}]: ").strip() or tomorrow
    hour = input("Giờ chuyến [20:00]: ").strip() or "20:00"
    text, seats = vexere.check_seats(route, date, hour)
    print(text.split("\nSƠ ĐỒ CHỮ")[0])
    if not seats:
        raise SystemExit
    seat = input("Giường TRỐNG muốn giữ thử (ví dụ C11): ").strip()
    if input(f"Giữ thật giường {seat} cho khách giả TEST BOT 0900000000? Gõ CO để làm: ").strip().upper() != "CO":
        raise SystemExit("Đã hủy.")
    held, errors = vexere.hold_seats(route, date, hour, [seat], "TEST BOT", "0900000000", "", "TEST", "THU")
    print("ĐÃ GIỮ:", held, "| LỖI:", errors)
    if held and input("Thử luôn ghi chú MB_ lên vé test này? Gõ CO: ").strip().upper() == "CO":
        target = {"route": route, "date": vexere.normalize_date(date), "hour": vexere.normalize_hour(hour),
                  "seats": held, "phone": "0900000000"}
        print("GHI CHÚ:", vexere.write_note(target, "MB_00:00 TEST"))
    print("\n>>> Mở Vexere kiểm tra giường đó có tên TEST BOT, rồi HỦY vé test này.")
    vexere.shutdown()
