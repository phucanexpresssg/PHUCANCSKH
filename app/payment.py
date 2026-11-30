"""Tin mời thanh toán, do NHÂN VIÊN ĐIỀU HÀNH kích hoạt sau khi đã xác nhận vé.

Bot không bao giờ tự gửi số tài khoản: chỉ đường dẫn /admin/send-payment mới gửi.
"""

from . import config

IMAGE_PATH = "static/thong_tin_chuyen_khoan.jpg"


def image_url() -> str:
    return f"{config.PUBLIC_BASE_URL.rstrip('/')}/{IMAGE_PATH}"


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
