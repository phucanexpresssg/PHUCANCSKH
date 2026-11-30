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
}


def format_handoff(handoff_id: int, conv_key: str, channel: str, data: dict) -> str:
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
