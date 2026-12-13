"""Báo nhân viên điều hành khi có hội thoại cần người thật xử lý."""

import logging

import httpx

from . import config

log = logging.getLogger("phucan.notify")

REASON_LABELS = {
    "COMPLAINT": "Khiếu nại",
    "CARGO_INCIDENT": "Sự cố hàng hóa",
    "GROUP_BOOKING": "Đặt đoàn",
    "LAST_MINUTE": "Sát giờ chạy",
    "BOOKING_REQUEST": "Yêu cầu đặt vé",
    "API_ERROR": "Lỗi hệ thống",
    "CUSTOMER_REQUEST": "Khách muốn gặp người thật",
    "OUT_OF_SCOPE": "Ngoài phạm vi",
    "INVOICE_REQUEST": "Xuất hóa đơn",
    "INVOICE_FOLLOWUP": "Khách lấy hóa đơn",
    "BOT_PROMISED": "Bot đã hứa báo nhân viên",
    "TET_QUESTION": "Khách hỏi vé Tết",
    "CHANGE_TRIP": "Khách đổi chuyến – hủy giữ chỗ cũ",
    "PAYMENT_PROOF": "Ảnh chuyển khoản",
    "TET_CALLBACK": "Khách đặt vé Tết (gọi lại)",
    "SEAT_HOLD": "Bot đã giữ chỗ trên Vexere",
    "PAY_AT_OFFICE": "Khách quen trả tại văn phòng",
    "SYSTEM_ALERT": "Cảnh báo hệ thống",
    "TICKET_MOVE": "Dời vé",
}


BOOKING_LABELS = [
    ("customer_name", "Họ tên"), ("birth_year", "Năm sinh"), ("customer_phone", "SĐT"), ("route", "Chiều đi"),
    ("travel_date", "Ngày đi"), ("departure_time", "Giờ chuyến"), ("vehicle_type", "Loại xe"),
    ("rooms", "Số phòng/giường"), ("adults", "Người lớn"), ("children", "Trẻ em"),
    ("pickup_point", "Điểm đón"), ("dropoff_point", "Điểm trả"), ("estimated_price", "💰 Giá vé"),
    ("is_tet_deposit", "Cọc Tết"), ("invoice_needed", "Xuất hóa đơn"), ("notes", "Ghi chú"),
    ("vexere_hold", "🎫 Giữ chỗ Vexere"),
]


def format_booking(details: dict) -> str:
    lines = []
    for key, label in BOOKING_LABELS:
        v = details.get(key)
        if isinstance(v, bool):
            v = "Có" if v else ""
        if v:
            lines.append(f"{label}: {v}")
    return "\n".join(lines)


def format_handoff(handoff_id: int, conv_key: str, channel: str, data: dict, details: dict | None = None) -> str:
    lines = [
        f"🔔 CHUYỂN ĐIỀU HÀNH #{handoff_id} [{data.get('priority', 'NORMAL')}]",
        f"Lý do: {REASON_LABELS.get(data.get('reason_code'), data.get('reason_code'))}",
        f"Kênh: {channel} | Khách: {conv_key}",
    ]
    if data.get("customer_phone"):
        lines.append(f"SĐT: {data['customer_phone']}")
    if data.get("booking_code"):
        lines.append(f"Mã vé/vận đơn: {data['booking_code']}")
    lines.append(f"Tóm tắt: {data.get('summary', '')}")
    if details:
        lines.append("📋 PHIẾU ĐẶT VÉ\n" + format_booking(details))
    if data.get("reason_code") == "INVOICE_FOLLOWUP":
        lines.append("👉 Việc cần làm: vào nhóm Zalo XUẤT HÓA ĐƠN tìm file hóa đơn đúng tên + SĐT, rồi mở trang /admin bấm \"Gửi file\" ở yêu cầu này để bot gửi cho khách.")
    if data.get("reason_code") == "INVOICE_REQUEST":
        lines.append("👉 Việc cần làm: chụp thông tin vé trên Vexere, gửi kèm họ tên + năm sinh khách lên nhóm Zalo XUẤT HÓA ĐƠN; hóa đơn gửi qua Zalo của khách.")
    return "\n".join(lines)


def notify_staff(text: str) -> None:
    log.warning("HANDOFF\n%s", text)
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": config.TELEGRAM_CHAT_ID, "text": text},
            timeout=10,
        ).raise_for_status()
    except httpx.HTTPError as e:
        log.error("Không gửi được thông báo Telegram: %s", e)
