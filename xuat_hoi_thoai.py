"""Xuất lịch sử chat Zalo OA ra file data/hoi_thoai_zalo.txt (đã che thông tin cá nhân).

Cách dùng:  py xuat_hoi_thoai.py [số_cuộc_chat=300] [số_tin_mỗi_cuộc=60]
"""

import sys

from app import config
from app.store import Store
from app.zalo_export import Exporter


def main() -> None:
    max_convs = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    max_msgs = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    if not (config.ZALO_APP_ID and config.ZALO_APP_SECRET):
        print("Chưa cấu hình Zalo OA trong file .env (ZALO_APP_ID, ZALO_APP_SECRET).")
        return
    out = config.ROOT / "data" / "hoi_thoai_zalo.txt"
    try:
        text, stats = Exporter(Store()).run(max_convs, max_msgs)
    except Exception as e:  # báo lỗi dễ hiểu cho nhân viên
        print(f"\nLỖI: {e}\nChụp màn hình này gửi cho người hỗ trợ kỹ thuật.")
        return
    out.parent.mkdir(exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"\nXONG: {stats.get('cuộc chat', 0)} cuộc chat, nhân viên {stats.get('NHÂN VIÊN', 0)} tin, "
          f"khách {stats.get('KHÁCH', 0)} tin.")
    print(f"File: {out}")


if __name__ == "__main__":
    main()
