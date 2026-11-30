"""Tin xác nhận "thanh toán thành công", do NHÂN VIÊN ĐIỀU HÀNH gửi sau khi đã kiểm tra chuyển khoản.

Chọn mẫu theo số vé và loại vé:
- STANDARD: 1–3 vé, vé thường
- GROUP:    từ 4 vé trở lên
- NO_CHANGE: vé không hỗ trợ đổi/hủy (ví dụ vé khuyến mãi)
"""

HEADER = (
    "Vé đã được cập nhật thanh toán thành công. "
    "Đến ngày khởi hành bên em sẽ gọi lại hẹn giờ và xác nhận điểm đón."
)

FOOTER = (
    "📌 Không hỗ trợ mang thú cưng lên xe.\n"
    "📌 Miễn phí hành lý đi kèm bao gồm: 1 vali <10kg và 1 balo nhỏ.\n"
    "📑 Nếu anh/chị cần xuất vé điện tử vui lòng thông báo trước hoặc trong ngày khởi hành. "
    "Sau ngày khởi hành, Phúc An không hỗ trợ giải quyết các vấn đề phát sinh liên quan."
)

STANDARD = f"""{HEADER}
* Chính Sách Đổi /Trả Vé:
📌Thời gian hủy vé: Khách hàng cần thực hiện hủy vé trước ít nhất 6 tiếng so với giờ khởi hành ghi trên vé. Các trường hợp hủy vé sau thời gian quy định (dưới 6 tiếng trước giờ khởi hành) không được chấp nhận theo quy định.
📌Thời gian đổi vé: Khách hàng cần thực hiện đổi vé trước ít nhất 4 tiếng so với giờ khởi hành ghi trên vé. Các yêu cầu đổi vé sau thời gian quy định (dưới 4 tiếng trước giờ khởi hành) có thể không được chấp nhận.
⚠️ Lưu ý quan trọng:
📌 Chính sách đổi, hủy vé chỉ được sử dụng 1 lần
📌 Không hỗ trợ hủy vé đối với vé có sử dụng chương trình khuyến mãi.
{FOOTER}"""

GROUP = f"""{HEADER}
⚠️CHÍNH SÁCH ĐỔI, TRẢ VÉ:
📌Thời gian hủy vé: Khách hàng cần thực hiện hủy vé trước ít nhất 6 tiếng so với giờ khởi hành ghi trên vé đối với số lượng từ 01- 03 vé.
* Từ 04 - 10 vé: Thời gian hủy vé trước 03 ngày so với ngày khởi hành
* Từ 10 vé trở lên: Thời gian hủy vé trước 05 ngày so với ngày khởi hành
Các trường hợp hủy vé sau thời gian quy định không được chấp nhận
📌 Thời gian chuyển/đổi vé: Khách hàng cần thực hiện đổi vé trước ít nhất 4 tiếng so với giờ khởi hành ghi trên vé và chỉ áp dụng đổi 1 lần
⚠️Nhà xe không hỗ trợ hoàn tiền đối với vé chuyển/đổi.
⚠️ Lưu ý quan trọng:
📌 Không hỗ trợ hủy vé đối với vé có sử dụng chương trình khuyến mãi.
{FOOTER}"""

NO_CHANGE = f"""{HEADER}
⚠️ Lưu ý quan trọng:
📌 Không hỗ trợ đổi, hủy vé
{FOOTER} Giá vé trên hóa đơn sẽ chênh lệch so với thực tế."""


def pick_template(tickets: int, no_change: bool) -> str:
    if no_change:
        return NO_CHANGE
    return GROUP if tickets >= 4 else STANDARD


def ticket_note(transaction_time: str) -> str:
    """Ghi chú dán vào phần ghi chú của vé, ví dụ 'MB_09:35 30/11/2026'."""
    return f"MB_{transaction_time.strip()}"
