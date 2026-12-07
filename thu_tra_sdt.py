"""Thử tra lịch sử vé của 1 SĐT trên Vexere (chỉ xem, không đặt/hủy gì). Bấm đúp thu_tra_sdt.bat."""

import os
import sys

from app import customer_history, vexere

if __name__ == "__main__":
    os.environ.setdefault("VEXERE_HEADLESS", "0")  # hiện trình duyệt để nhân viên nhìn bot gõ SĐT
    phone = sys.argv[1] if len(sys.argv) > 1 else input("SĐT khách cần tra: ").strip()
    phone = customer_history.norm_phone(phone)
    if not phone:
        print("SĐT không hợp lệ.")
        sys.exit()
    print("\nĐang tra trên Vexere (10–30 giây)...\n")
    h = vexere.customer_lookup(phone)
    if not h:
        print("KHÔNG tra được. Xem dòng cảnh báo ở trên; nếu có file data\\vexere_tra_sdt_*.txt thì gửi file đó cho người "
              "cài bot (đã che SĐT/tên).")
    else:
        print(f"Lượt đã đi : {h['trips']}")
        print(f"Vé đã hủy  : {h['cancels']}")
        print(f"Vé sắp đi  : {h.get('upcoming', 0)}")
        v = customer_history.verdict(h)
        print("Bot sẽ xử lý:", {"TRUSTED": "khách quen => cho trả tại văn phòng (\"Dạ vâng ạ\")",
                                 "MANY_CANCELS": "đi ít mà hủy nhiều => khách đông, mời chuyển khoản",
                                 "NEW": "khách mới/đi ít => mời chuyển khoản trước"}[v])
        print("\nSo với kết quả tìm SĐT trên Vexere xem đếm đúng chưa.")
    vexere.shutdown()
