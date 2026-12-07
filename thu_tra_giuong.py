"""Thử tra giường trên Vexere (chỉ xem): py thu_tra_giuong.py "Sài Gòn - Nha Trang" 08/12/2026 20:00"""

import sys

from app import vexere

if __name__ == "__main__":
    if len(sys.argv) < 4:
        print('Cách dùng: thu_tra_giuong.bat "Sài Gòn - Nha Trang" 08/12/2026 20:00')
        print("Tuyến đã khai trong .env:", ", ".join(vexere.ROUTES) or "(chưa có - thêm dòng VEXERE_ROUTES)")
        sys.exit()
    print(vexere.check_seats(sys.argv[1], sys.argv[2], sys.argv[3]))
