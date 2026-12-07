"""Tin mời thanh toán, do NHÂN VIÊN ĐIỀU HÀNH kích hoạt sau khi đã xác nhận vé.

Gửi bởi nhân viên (/admin/send-payment) hoặc bot sau khi đã giữ chỗ và khách xác nhận thông tin vé
(công cụ send_payment_info). Số tài khoản luôn nằm trong ảnh do hệ thống gửi, AI không tự viết.
"""

from . import config

IMAGE_PATH = "static/thong_tin_chuyen_khoan.jpg"


def image_path() -> str:
    """File ảnh tài khoản trên máy bot (tải thẳng lên Zalo/Facebook)."""
    p = config.ROOT / IMAGE_PATH
    return str(p) if p.exists() else ""


def image_url() -> str:
    """Đường dẫn công khai ảnh tài khoản (rỗng nếu chưa có địa chỉ công khai)."""
    from .seatmap import base_url
    root = base_url()
    return f"{root}/{IMAGE_PATH}" if root else ""


def format_vnd(amount: int) -> str:
    return f"{amount:,}".replace(",", ".") + "đ"


def build_message(amount: int) -> str:
    return (
        f"Anh/chị kiểm tra thông tin vé và thanh toán giúp em {format_vnd(amount)} ạ\n"
        "Nội dung chuyển khoản: \"SỐ ĐIỆN THOẠI ĐẶT VÉ\"\n"
        "✅ Sau khi chuyển khoản thành công, anh/chị vui lòng gửi ảnh chụp màn hình "
        "xác nhận thanh toán thành công.\n\n"
        "⚠️ Nếu anh/chị cần xuất vé điện tử vui lòng thông báo trước hoặc trong ngày khởi hành. "
        "Sau ngày khởi hành, Phúc An không hỗ trợ giải quyết các vấn đề phát sinh liên quan. "
        "Giá vé trên hóa đơn sẽ chênh lệch so với thực tế. ⚠️"
    )
