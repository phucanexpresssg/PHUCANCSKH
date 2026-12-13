"""Vòng xử lý tin nhắn: gọi Claude, chạy công cụ, lưu hội thoại."""

import datetime as dt
import logging
import json
import re
import threading
import time
from collections import defaultdict
from zoneinfo import ZoneInfo

import anthropic

from . import booking_flow, config, customer_history, followup, kb, lessons, payment, receipt, seatmap, vexere
from .notify import format_handoff, notify_staff
from .prompt import SYSTEM_PROMPT
from .store import Store

log = logging.getLogger("phucan.agent")

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_TOOL_ROUNDS = 8
SHORTEN_PROMPT = (
    "Bạn rút gọn tin nhắn của nhân viên CSKH nhà xe gửi khách qua Zalo/Messenger. "
    "Viết lại NGẮN GỌN, tối đa 2 câu (khoảng 40 chữ), mở đầu bằng \"Dạ\", xưng em gọi anh/chị. "
    "Giữ đúng ý chính và mọi con số, giờ, giá, địa chỉ, SĐT quan trọng; giữ tối đa 1 câu hỏi. "
    "Bỏ phần chào hỏi, giải thích, lặp ý, liệt kê không cần thiết. Không thêm thông tin mới. "
    "Giữ cách trình bày: mỗi thông tin 1 dòng gạch đầu dòng, dòng trống giữa các phần, câu hỏi ở dòng cuối. "
    "Chỉ trả về tin nhắn đã rút gọn, không markdown."
)
# Các lý do chuyển giao mà bot vẫn tiếp tục trò chuyện với khách (không tạm dừng)
GROUP_LINK = "https://zalo.me/g/ggwrcd055?joinSrc=9"  # nhóm Zalo ưu đãi vé, mời khách cuối cuộc trò chuyện
NO_PAUSE_REASONS = {"INVOICE_REQUEST", "INVOICE_FOLLOWUP", "TET_CALLBACK", "PAY_AT_OFFICE", "BOOKING_REQUEST"}
# Các model có hỗ trợ chuyển model dự phòng phía máy chủ khi bị từ chối
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}

MSG_SYSTEM_ERROR = (
    "Dạ hệ thống bên em đang bận một chút, anh/chị nhắn lại giúp em sau ít phút nha ạ."
)

TOOLS = [
    {
        "name": "query_knowledge_base",
        "description": (
            "Tra cứu quy định và Q&A của Phúc An Express theo nhóm nghiệp vụ. "
            "Trả về nội dung tài liệu, hoặc NOT_FOUND / KB_ERROR nếu chưa có quy định."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "Câu hỏi nghiệp vụ đã tóm tắt rõ ý của khách."},
                "category": {
                    "type": "string",
                    "enum": list(kb.CATEGORY_FILES),
                    "description": "Nhóm nghiệp vụ để lọc đúng phần tài liệu.",
                },
            },
            "required": ["question", "category"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "handoff_to_human",
        "description": (
            "Chuyển hội thoại cho nhân viên điều hành: khiếu nại, sự cố hàng, yêu cầu đặt vé/giữ chỗ, "
            "đặt đoàn >= 5 vé, sát giờ chạy < 60 phút, tài liệu NOT_FOUND/lỗi, câu hỏi về nhà xe mà tài liệu không có, "
            "hoặc khách muốn gặp người thật. Sau khi gọi, bot tạm ngừng trả lời khách này "
            "(trừ TET_CALLBACK, INVOICE_*: bot vẫn tiếp tục). TET_CALLBACK = đưa khách vào danh sách Khách đặt vé Tết để gọi lại."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "reason_code": {
                    "type": "string",
                    "enum": [
                        "COMPLAINT",
                        "CARGO_INCIDENT",
                        "GROUP_BOOKING",
                        "LAST_MINUTE",
                        "BOOKING_REQUEST",
                        "API_ERROR",
                        "CUSTOMER_REQUEST",
                        "OUT_OF_SCOPE",
                        "INVOICE_REQUEST",
                        "INVOICE_FOLLOWUP",
                        "TET_CALLBACK",
                    ],
                },
                "priority": {
                    "type": "string",
                    "enum": ["NORMAL", "HIGH", "URGENT"],
                    "description": "URGENT: xe sắp chạy/khách đang chờ ở bến, mất hàng, an toàn hành khách.",
                },
                "customer_phone": {"type": "string", "description": "SĐT khách nếu đã có, để trống nếu chưa."},
                "booking_code": {"type": "string", "description": "Mã vé/mã vận đơn nếu có, để trống nếu chưa."},
                "summary": {
                    "type": "string",
                    "description": "VIẾT TIẾNG VIỆT, 1-3 câu: khách cần gì (tuyến, ngày, số vé, điểm đón...), đã trả lời gì, vì sao chuyển.",
                },
            },
            "required": ["reason_code", "priority", "customer_phone", "booking_code", "summary"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "submit_booking_request",
        "description": (
            "Gửi PHIẾU ĐẶT VÉ cho điều hành khi khách đã chốt chuyến/loại xe và đã xác nhận lại thông tin. "
            "Điều hành sẽ kiểm tra giường trống, giữ chỗ và gửi thông tin thanh toán. "
            "Trường nào khách chưa cung cấp thì để chuỗi rỗng. Sau khi gửi, bot tạm ngừng trả lời khách này."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string", "description": "Họ tên khách (bắt buộc)."},
                "birth_year": {"type": "string", "description": "Năm sinh của khách, ví dụ '1990' (bắt buộc)."},
                "customer_phone": {"type": "string", "description": "SĐT đặt vé (bắt buộc)."},
                "route": {"type": "string", "description": "Chiều đi, ví dụ 'Sài Gòn → Nha Trang', 'Ninh Hòa → Vũng Tàu'."},
                "travel_date": {"type": "string", "description": "Ngày đi dạng DD/MM/YYYY."},
                "departure_time": {"type": "string", "description": "Giờ chuyến ghi trên vé, ví dụ '20h00'. Chiều về ghi giờ ở NHA TRANG (20h30, 21h00, 21h30) kể cả khách lên ở Ninh Hòa/Ninh Diêm."},
                "vehicle_type": {
                    "type": "string",
                    "enum": ["Xe 32 giường", "Xe VIP - 1 người/phòng", "Xe VIP - phòng đôi", "Chưa chọn"],
                    "description": "Loại xe khách đã chọn (xe thường = Xe 32 giường). PHẢI hỏi khách trước; chỉ để 'Chưa chọn' khi khách nhờ điều hành tư vấn.",
                },
                "rooms": {"type": "string", "description": "Số giường/phòng cần đặt."},
                "adults": {"type": "string", "description": "Số người lớn."},
                "children": {"type": "string", "description": "Trẻ em và tuổi từng bé, ví dụ '1 bé 8 tuổi'; không có thì để rỗng."},
                "pickup_point": {"type": "string", "description": "Tên điểm đón ĐÚNG như trong danh sách điểm đón của nhà xe (hoặc 'Trung chuyển Nha Trang: <địa chỉ>'). Không ghi địa chỉ nhà khách."},
                "dropoff_point": {"type": "string", "description": "Điểm trả nếu khách nói."},
                "estimated_price": {"type": "string", "description": "Giá/tiền cọc tạm tính theo bảng giá, ví dụ '700.000đ'."},
                "is_tet_deposit": {"type": "boolean", "description": "Có phải đặt cọc vé Tết không."},
                "invoice_needed": {"type": "boolean", "description": "Khách có cần xuất hóa đơn không."},
                "notes": {"type": "string", "description": "Ghi chú thêm (hành lý nhiều, gửi kèm xe máy...)."},
            },
            "required": [
                "customer_name", "birth_year", "customer_phone", "route", "travel_date", "departure_time", "vehicle_type",
                "rooms", "adults", "children", "pickup_point", "dropoff_point", "estimated_price",
                "is_tet_deposit", "invoice_needed", "notes",
            ],
            "additionalProperties": False,
        },
        "strict": True,
    },
]

CHECK_SEATS_TOOL = {
    "name": "check_seats",
    "description": (
        "Tra sơ đồ giường TRỐNG theo thời gian thực trên hệ thống bán vé (chỉ xem, không giữ chỗ). "
        "Gọi khi khách đã chọn chiều đi, ngày đi, loại xe và giờ chuyến. Trả về số giường trống và SƠ ĐỒ để gửi khách."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "route": {"type": "string", "enum": [
                "Sài Gòn - Nha Trang", "Sài Gòn - Nha Trang (VIP)", "Nha Trang - Sài Gòn",
                "Nha Trang - Sài Gòn (VIP)", "Vũng Tàu - Nha Trang (VIP)", "Nha Trang - Vũng Tàu (VIP)"],
                "description": "Tuyến trên hệ thống: xe thường = tên không có (VIP); xe VIP phòng = có (VIP). "
                               "Hệ thống CHỈ có tuyến chính: khách đi chặng giữa (vd Sài Gòn → Cam Ranh/Phan Rang, "
                               "Cam Ranh → Sài Gòn, Vũng Tàu → Phan Rang) thì chọn tuyến chính chứa chặng đó. "
                               "Khách Ninh Hòa/Ninh Diêm cùng tuyến với Nha Trang."},
            "travel_date": {"type": "string", "description": "Ngày đi dạng DD/MM/YYYY."},
            "departure_time": {"type": "string", "description": "Giờ chuyến dạng HH:MM theo GIỜ GHI TRÊN VÉ: chiều đi là giờ Sài Gòn/Vũng Tàu (20:00, 22:15, 22:30); chiều về là giờ ở NHA TRANG (20:30, 21:00, 21:30) kể cả khách lên ở Ninh Hòa/Ninh Diêm."},
        },
        "required": ["route", "travel_date", "departure_time"],
        "additionalProperties": False,
    },
    "strict": True,
}
HOLD_SEATS_TOOL = {
    "name": "hold_seats",
    "description": (
        "GIỮ CHỖ trên hệ thống bán vé cho các giường khách đã chọn (chưa thanh toán, chưa xuất vé). "
        "Gọi khi khách đã chọn đủ giường từ sơ đồ check_seats (số giường = số người; phòng đôi VIP: 1 phòng/2 người) "
        "VÀ đã có họ tên + năm sinh của TỪNG hành khách, SĐT người đặt, điểm đón. Giường vừa bị người khác đặt mất thì "
        "sau khi khách chọn lại, gọi lại với ĐỦ danh sách giường (hệ thống không giữ lại giường đã giữ)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "route": CHECK_SEATS_TOOL["input_schema"]["properties"]["route"],
            "travel_date": {"type": "string", "description": "Ngày đi DD/MM/YYYY (đúng ngày đã tra check_seats)."},
            "departure_time": {"type": "string", "description": "Giờ xuất bến HH:MM (đúng giờ đã tra check_seats)."},
            "seats": {"type": "array", "items": {"type": "string"}, "description": "Mã giường khách chọn, ví dụ [\"A7\", \"B5\"]."},
            "customer_name": {"type": "string", "description": "Họ tên người đặt (người liên hệ)."},
            "customer_phone": {"type": "string", "description": "SĐT người đặt."},
            "birth_year": {"type": "string", "description": "Năm sinh người đặt."},
            "passengers": {"type": "array", "description": "TẤT CẢ hành khách (kể cả người đặt), theo thứ tự giường.",
                           "items": {"type": "object", "properties": {"name": {"type": "string"},
                                                                      "birth_year": {"type": "string"}},
                                     "required": ["name", "birth_year"], "additionalProperties": False}},
            "double_room": {"type": "boolean", "description": "true nếu xe VIP và 2 người ở chung 1 phòng đôi (mỗi mã phòng = 2 người, 700.000đ/phòng)."},
            "pickup_point": {"type": "string", "description": "Điểm đón trong danh sách."},
            "ticket_price": {"type": "string", "description": "Giá vé theo tài liệu, ví dụ \"330.000đ/giường x 2 = 660.000đ\" "
                                                             "(xe thường 330.000đ/giường; VIP 450.000đ/phòng 1 người, 700.000đ/phòng 2 người)."},
            "total_amount": {"type": "integer", "description": "TỔNG tiền khách phải trả (VND, số nguyên), ví dụ 660000."},
        },
        "required": ["route", "travel_date", "departure_time", "seats", "customer_name", "customer_phone",
                     "birth_year", "passengers", "double_room", "pickup_point", "ticket_price", "total_amount"],
        "additionalProperties": False,
    },
    "strict": True,
}
SEND_PAYMENT_TOOL = {
    "name": "send_payment_info",
    "description": (
        "GỬI KHÁCH THÔNG TIN CHUYỂN KHOẢN (ảnh tài khoản + số tiền đã tính lúc giữ chỗ). Hệ thống tự gửi, em KHÔNG "
        "tự viết số tài khoản. Gọi khi em đã giữ chỗ (hold_seats HELD), đã gửi khách thông tin vé, và khách XÁC NHẬN "
        "đúng (\"đúng rồi\", \"ok\", \"chuẩn\", sticker/like) hoặc hỏi cách thanh toán. Khách muốn sửa thông tin thì KHÔNG gọi."
    ),
    "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
    "strict": True,
}
CHECK_CUSTOMER_TOOL = {
    "name": "check_customer_history",
    "description": (
        "Khách muốn THANH TOÁN TẠI VĂN PHÒNG, LÊN XE MỚI TRẢ, hoặc xin giữ vé chưa chuyển khoản: gửi phiếu cho NHÂN VIÊN "
        "xác nhận (kèm lịch sử đi xe của khách). Bot KHÔNG tự đồng ý hay từ chối. Làm đúng theo kết quả trả về."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"customer_phone": {"type": "string", "description": "SĐT đặt vé của khách."},
                       "method": {"type": "string", "enum": ["văn phòng", "lên xe"],
                                  "description": "Khách muốn trả tại văn phòng hay trả khi lên xe."}},
        "required": ["customer_phone", "method"],
        "additionalProperties": False,
    },
    "strict": True,
}
TOOLS.append(CHECK_CUSTOMER_TOOL)
MY_TICKETS_TOOL = {
    "name": "lookup_my_tickets",
    "description": (
        "Tra trên hệ thống bán vé các vé của CHÍNH khách đang nhắn (theo SĐT đặt vé): ngày, giờ, tuyến, giường, trạng thái, "
        "giá, mã vé. Gọi khi khách hỏi về vé mình đã đặt (mấy giờ, giường số mấy, mã vé, vé còn không, đã hủy chưa)."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"customer_phone": {"type": "string", "description": "SĐT đặt vé khách đưa."}},
        "required": ["customer_phone"],
        "additionalProperties": False,
    },
    "strict": True,
}
TRIPS_DAY_TOOL = {
    "name": "check_trips_on_date",
    "description": (
        "Xem NGÀY khách muốn đi (hoặc muốn DỜI vé sang) có những chuyến nào và mỗi chuyến còn bao nhiêu giường trống, "
        "đọc trên hệ thống bán vé, GỒM CẢ CHUYẾN SÁNG/TRƯA/TĂNG CƯỜNG chỉ có ở một số ngày. Gọi khi: khách hỏi ngày cụ "
        "thể có những chuyến nào / mấy giờ; khách muốn đi buổi sáng, trưa hoặc giờ không có trong lịch tối cố định; "
        "khách muốn dời vé sang ngày khác; hoặc hỏi ngày đó còn chuyến/chỗ không. KHÔNG tự nói \"không có chuyến "
        "sáng/trưa\" khi chưa gọi công cụ này."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "direction": {"type": "string", "enum": ["Sài Gòn → Nha Trang", "Nha Trang → Sài Gòn",
                                                      "Vũng Tàu → Nha Trang", "Nha Trang → Vũng Tàu"]},
            "travel_date": {"type": "string", "description": "Ngày DD/MM/YYYY."},
        },
        "required": ["direction", "travel_date"],
        "additionalProperties": False,
    },
    "strict": True,
}
_ROUTE_ENUM = ["Sài Gòn - Nha Trang", "Sài Gòn - Nha Trang (VIP)", "Nha Trang - Sài Gòn",
               "Nha Trang - Sài Gòn (VIP)", "Vũng Tàu - Nha Trang (VIP)", "Nha Trang - Vũng Tàu (VIP)"]
MOVE_TICKET_TOOL = {
    "name": "move_ticket",
    "description": (
        "DỜI VÉ của chính khách sang ngày/chuyến/giường khác (dùng nút M trên hệ thống bán vé). Chỉ gọi khi: đã tra vé "
        "cũ bằng lookup_my_tickets (biết tuyến, ngày, giờ, giường cũ), khách đã chọn ngày + chuyến mới (check_trips_on_date) "
        "và giường mới trên sơ đồ (check_seats). Mỗi lần dời 1 giường. KHÔNG dùng để hủy vé."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "customer_phone": {"type": "string", "description": "SĐT đặt vé (chủ vé)."},
            "customer_name": {"type": "string", "description": "Họ tên trên vé."},
            "old_route": {"type": "string", "enum": _ROUTE_ENUM},
            "old_date": {"type": "string", "description": "Ngày đi trên vé cũ DD/MM/YYYY."},
            "old_time": {"type": "string", "description": "Giờ chuyến trên vé cũ HH:MM."},
            "old_seat": {"type": "string", "description": "Giường trên vé cũ, ví dụ B10."},
            "new_route": {"type": "string", "enum": _ROUTE_ENUM},
            "new_date": {"type": "string", "description": "Ngày đi mới DD/MM/YYYY."},
            "new_time": {"type": "string", "description": "Giờ chuyến mới HH:MM."},
            "new_seat": {"type": "string", "description": "Giường mới khách chọn trên sơ đồ."},
            "pickup_point": {"type": "string", "description": "Điểm đón trên vé (để gửi lại thông tin vé), không rõ thì để trống."},
            "ticket_price": {"type": "string", "description": "Giá vé, ví dụ 330.000đ."},
        },
        "required": ["customer_phone", "customer_name", "old_route", "old_date", "old_time", "old_seat",
                     "new_route", "new_date", "new_time", "new_seat", "pickup_point", "ticket_price"],
        "additionalProperties": False,
    },
    "strict": True,
}
if vexere.enabled():
    TOOLS.append(CHECK_SEATS_TOOL)
    TOOLS.append(MY_TICKETS_TOOL)
    TOOLS.append(TRIPS_DAY_TOOL)
    TOOLS.append(MOVE_TICKET_TOOL)
if vexere.auto_hold_enabled():
    TOOLS.append(HOLD_SEATS_TOOL)
    TOOLS.append(SEND_PAYMENT_TOOL)



def explain_error(e: Exception) -> str:
    """Lý do lỗi dễ hiểu cho trang điều hành (đã che khóa API)."""
    raw = re.sub(r"(sk-[\w-]{0,8})[\w*-]+", r"\1…", f"{type(e).__name__}: {e}")[:250]
    low = raw.lower()
    if isinstance(e, _Refused):
        hint = "AI từ chối hoặc vòng xử lý quá dài; nhắn lại khách là được."
    elif "credit" in low or "balance" in low or "quota" in low or "billing" in low:
        hint = "TÀI KHOẢN AI HẾT TIỀN: nạp thêm tiền cho khóa API (Anthropic/OpenAI)."
    elif "authentication" in low or "api key" in low or "401" in low or "permission" in low:
        hint = "KHÓA API SAI hoặc đã bị thu hồi: kiểm tra khóa trong file .env rồi khởi động lại bot."
    elif "deprecated" in low or ("model" in low and ("not found" in low or "404" in low or "does not exist" in low)):
        hint = ("MODEL AI ĐÃ BỊ NGƯNG: sửa tên model trong .env (PHUCAN_OPENAI_MODEL hoặc PHUCAN_MODEL) "
                "rồi khởi động lại bot.")
    elif "overloaded" in low or "529" in low or "rate" in low or "429" in low:
        hint = "Máy chủ AI đang quá tải/giới hạn tốc độ (tạm thời); tin sau thường tự trả lời lại được."
    elif "connection" in low or "timeout" in low or "timed out" in low:
        hint = "Mất kết nối mạng tới máy chủ AI (tạm thời); kiểm tra mạng máy chạy bot."
    else:
        hint = "Lỗi khác; chụp dòng lỗi trong cửa sổ bot gửi người cài bot."
    return f"{hint} ({raw})"


class _Refused(Exception):
    """Không ra được câu trả lời: Claude từ chối, hoặc gọi công cụ quá nhiều vòng."""


class Agent:
    """Trợ lý chạy bằng Claude API (mặc định)."""

    API_ERRORS: tuple = (anthropic.APIError,)
    HISTORY_PREFIX = ""  # lịch sử hội thoại của mỗi nhà cung cấp AI lưu riêng (định dạng khác nhau)

    def __init__(self, store: Store, client=None):
        self.store = store
        self.client = client or anthropic.Anthropic(max_retries=4)
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self.pending_images: dict[str, list[str]] = defaultdict(list)  # gửi trước tin trả lời (sơ đồ giường, TK)
        self.pending_after: dict[str, list[str]] = defaultdict(list)   # gửi sau tin trả lời (ảnh thông tin vé)
        self._holds: dict[str, dict] = {}
        self._hold_nudged: set[str] = set()
        self._people: dict[str, int] = {}
        self._kids: dict[str, bool] = {}  # khách có nhắc tới em bé (bé nhỏ được nằm chung với người lớn)
        self._hold_errors: dict[str, str] = {}  # lý do bot không đặt được trên Vexere (ghi lên phiếu điều hành)
        self._move_staff: set[str] = set()
        self._no_pause: set[str] = set()  # khách vừa được bot đặt vé: không dừng bot, chờ khách xác nhận
        self._payment_text: dict[str, str] = {}
        self._pay_after: set[str] = set()
        self._said_route: dict[str, str] = {}
        self._dong_nai: dict[str, bool] = {}
        self._said_date: dict[str, str] = {}
        self._said_text: dict[str, str] = {}
        self._used: dict[str, set] = defaultdict(set)  # công cụ đã gọi trong lượt này
        self._last_text: dict[str, str] = {}  # tin khách mới nhất  # toàn bộ tin khách nhắn (để kiểm tra SĐT/tên bot ghi lên vé)  # ngày đi khách nói gần nhất dd/mm/yyyy  # khách nói về/xuống Đồng Nai
        self._said_hour: dict[str, str] = {}  # giờ chuyến khách nói gần nhất, vd "21:00"  # chiều khách nói gần nhất, vd "Nha Trang - Vũng Tàu"
        self._seat_fail: set[str] = set()     # tra sơ đồ giường lỗi => cho phép gửi phiếu không có giường
        self._kb_asked: set[str] = set()      # lượt này đã tra tài liệu chưa
        self._tet_stop: set[str] = set()     # bot tra/đặt trúng ngày Tết => chuyển nhân viên trả lời
        self._staff_nudged: set[str] = set()  # đã nhắc bot tự xử lý thay vì chuyển điều hành (1 lần/lượt)

    def _history_key(self, conv_key: str) -> str:
        return self.HISTORY_PREFIX + conv_key

    # ------------------------------------------------------------------
    def reply(self, conv_key: str, channel: str, text: str) -> str | None:
        """Trả về câu trả lời cho khách, hoặc None nếu bot đang tạm dừng với khách này."""
        with self._locks[conv_key]:  # mỗi khách xử lý tuần tự, tránh ghi đè lịch sử
            tet_tracked = self.track_tet(conv_key, channel, text)
            self._no_pause.discard(conv_key)
            self._hold_nudged.discard(conv_key)
            self._kb_asked.discard(conv_key)
            self._staff_nudged.discard(conv_key)
            self._staff_nudged.discard(f"route:{conv_key}")
            if self.store.is_paused(conv_key):
                return None
            if tet_tracked:  # hỏi vé Tết => nhân viên trả lời (bot không tư vấn/đặt vé Tết)
                return self._tet_to_staff(conv_key, channel, text)
            carry = self.store.get_kv(f"carry:{conv_key}")
            if carry:  # tin khách nhắn ngay trước (câu trả lời cho tin đó đã bỏ vì khách nhắn thêm) => gộp
                self.store.set_kv(f"carry:{conv_key}", "")
                text = carry + text
            messages = self.store.load_messages(self._history_key(conv_key))
            earlier = "" if messages else self._earlier_context(conv_key)
            today = dt.datetime.now(VN_TZ).strftime("%Y-%m-%d")
            note = self.store.get_kv(f"botnote:{conv_key}")
            if note:
                self.store.set_kv(f"botnote:{conv_key}", "")
                note = f"[Hệ thống đã tự gửi khách: {note}]\n"
            # ảnh vé cũ: chỉ lấy người đi (tên, năm sinh, SĐT), bỏ ngày/giờ/giường/tuyến cũ khi rút thông tin
            all_texts = [t.split(receipt.OLD_TICKET_SEP)[0] for t in [*_user_texts(messages), text]]
            m = _PEOPLE_RE.findall(" ".join(all_texts).lower())
            self._people[conv_key] = int(m[-1]) if m else 0  # số người KHÁCH NÓI (không suy từ số giường)
            self._kids[conv_key] = bool(_KID_RE.search(" ".join(all_texts).lower()))
            # chiều khách nói gần nhất (để chặn tra/đặt nhầm tuyến)
            self._said_hour[conv_key] = said_hour(all_texts)
            # "mai", "tối nay"... tính theo lúc khách NHẮN tin đó (qua nửa đêm không bị lệch 1 ngày) => chỉ đọc tin mới,
            # ngày đọc được từ các tin trước đã lưu lại
            now_date = said_date(all_texts[-1:])
            if now_date:
                self.store.set_kv(f"said_date:{conv_key}", now_date)
            elif not messages or _DATE_WORD_RE.search(_NOT_DAY_RE.sub(" ", all_texts[-1].lower())) \
                    or re.search(r"tuần (sau|tới|kia)", all_texts[-1].lower()):
                self.store.set_kv(f"said_date:{conv_key}", "")  # khách nói ngày mà không chắc => bỏ ngày cũ, không chặn
            self._said_date[conv_key] = now_date or self.store.get_kv(f"said_date:{conv_key}") or ""
            self._said_text[conv_key] = " ".join(all_texts)
            self._last_text[conv_key] = all_texts[-1] if all_texts else ""
            self._said_route[conv_key] = next((d for d in (vexere.direction(t) for t in reversed(all_texts)) if d), "") \
                or vexere.direction("\n".join(all_texts[-3:]))  # khách nói từng phần: "SG về" ... "Cam Ranh"
            self._dong_nai[conv_key] = bool(DONG_NAI.search(" ".join(all_texts)))
            known = known_info(all_texts)
            known = f"[Khách ĐÃ cung cấp trong cuộc trò chuyện: {known} => KHÔNG hỏi lại]\n" if known else ""
            if not self._said_route[conv_key] and BOOK_WORDS.search(" ".join(all_texts).lower()):
                one = vexere._places(" ".join(all_texts))
                if one and one[-1][1] != "Nha Trang":  # khách mới nói Sài Gòn / Vũng Tàu: tuyến chắc chắn là X ⇄ Nha Trang
                    side = one[-1][1]
                    known += (f"[Hệ thống: khách mới nói \"{one[-1][2]}\" ({side}). Từ {side} nhà xe CHỈ có tuyến "
                              f"{side} ⇄ Nha Trang (KHÔNG có Sài Gòn ⇄ Vũng Tàu). Chỉ hỏi chiều: đi TỪ {side} ra Nha Trang "
                              f"hay từ Nha Trang VỀ {side} (kèm ngày nếu chưa có); KHÔNG hỏi Nha Trang hay Vũng Tàu.]\n")
                elif one:  # khách mới nói 1 đầu phía Nha Trang (vd "đi Ninh Hòa"): chưa biết đi từ đâu
                    known += (f"[Hệ thống: khách mới nói \"{one[-1][2]}\", CHƯA rõ đi TỪ đâu ĐẾN đâu. Hỏi khách đi từ đâu "
                              "(Sài Gòn/Vũng Tàu ra, hay từ đó về Sài Gòn/Vũng Tàu) và ngày đi; KHÔNG tự đoán chiều, "
                              "KHÔNG liệt kê giờ của 1 chiều như thể đã biết.]\n")
                else:
                    known += ("[Hệ thống: khách CHƯA nói chiều đi. Hỏi khách đi từ đâu đến đâu (Sài Gòn/Vũng Tàu ⇄ Nha Trang) "
                              "trước, KHÔNG tự đoán chiều; khách hỏi giờ thì báo giờ của các chiều.]\n")
            known += self._last_passenger_note(conv_key)
            if self._dong_nai[conv_key] and not self._said_route[conv_key].startswith("Sài Gòn") \
                    and not self._said_route[conv_key].startswith("Vũng Tàu"):
                known += ("[Hệ thống: khách nhắc ĐỒNG NAI. Khách từ Nha Trang (Ninh Hòa, Cam Ranh...) về Đồng Nai thì CHỈ "
                          "đặt chuyến XE THƯỜNG 20:30 Nha Trang → Sài Gòn; KHÔNG mời chuyến khác, KHÔNG mời xe VIP.]\n")
            known += midnight_note(all_texts[-1])
            try:
                known += lessons.note(self.store, all_texts[-1])  # cách nhân viên đã trả lời câu tương tự (đã duyệt)
            except Exception:
                log.exception("Không đọc được bài học nhân viên")
            if self.store.get_kv(f"group_invited:{conv_key}"):
                known += "[Đã mời khách vào nhóm Zalo ưu đãi rồi => KHÔNG gửi lại link nhóm]\n"
            messages.append({"role": "user",
                             "content": f"[Kênh: {channel} | Hôm nay: {today}]\n{earlier}{known}{note or ''}{text}"})
            handed_off = False
            handoffs_before = self.store.count_handoffs(conv_key)
            turn_start = time.time()
            self._used[conv_key] = set()
            try:
                answer, handed_off = self._run(conv_key, channel, messages)
                self._flush_hold(conv_key)
                if (not handed_off and DAY_TRIP_ASK.search((all_texts[-1] if all_texts else "").lower())
                        and "check_trips_on_date" not in self._used[conv_key] and _says_day_trip(answer)):
                    # khách hỏi chuyến sáng/trưa mà bot nói "có" khi CHƯA tra lịch ngày đó => bắt tra rồi trả lời lại
                    log.warning("Bot nói có chuyến sáng/trưa mà chưa tra lịch, bắt tra lại cho %s", conv_key)
                    work = list(messages) + [{"role": "user", "content": (
                        "[Hệ thống: khách hỏi chuyến SÁNG/TRƯA nhưng em CHƯA tra lịch ngày đó. Chuyến sáng/trưa TÙY NGÀY, "
                        "không phải ngày nào cũng có. Gọi check_trips_on_date đúng chiều và ngày khách hỏi (chưa rõ chiều/"
                        "ngày thì hỏi khách), rồi trả lời ĐÚNG theo kết quả. Chỉ viết tin gửi khách.]")}]
                    fixed, handed_off = self._run(conv_key, channel, work)
                    self._flush_hold(conv_key)
                    if fixed:
                        self._replace_last_answer(messages, answer, fixed)
                        answer = fixed
                if not handed_off and self._false_hold(conv_key, answer, turn_start):
                    fixed, handed_off = self._fix_false_hold(conv_key, channel, messages, answer, turn_start)
                    if fixed:
                        log.warning("Bot nói đã giữ vé nhưng chưa giữ, đã sửa câu trả lời cho %s", conv_key)
                        self._replace_last_answer(messages, answer, fixed)
                        answer = fixed
                    self._flush_hold(conv_key)
                if conv_key in self._tet_stop:  # chuyến khách hỏi rơi vào ngày Tết
                    self._tet_stop.discard(conv_key)
                    return self._tet_to_staff(conv_key, channel, text, messages[:-1] if messages else None)
            except (*self.API_ERRORS, _Refused) as e:
                # Không lưu lượt dở dang vào lịch sử; chuyển người thật và tạm dừng bot với khách này.
                log.exception("Không trả lời được: %r", e)
                self._handoff(conv_key, channel, {
                    "reason_code": "API_ERROR",
                    "priority": "HIGH",
                    "summary": f"Bot không trả lời được. Tin nhắn cuối của khách: {text[:300]}\n"
                               f"Nguyên nhân: {explain_error(e)}",
                })
                # KHÔNG tạm dừng bot: tin sau của khách bot vẫn thử trả lời (lỗi AI thường chỉ thoáng qua)
                return MSG_SYSTEM_ERROR
            if answer and GROUP_LINK in answer:
                if self.store.get_kv(f"group_invited:{conv_key}"):  # đã mời rồi: bỏ đoạn mời lặp lại
                    answer = "\n".join(l for l in answer.split("\n") if GROUP_LINK not in l).strip() or "Dạ em cảm ơn anh/chị ạ."
                self.store.set_kv(f"group_invited:{conv_key}", str(int(time.time())))
            pay_text = self._payment_text.pop(conv_key, None)
            if pay_text:  # tin chuyển khoản do hệ thống soạn, không để AI viết lại số tiền
                self._replace_last_answer(messages, answer or "", pay_text)
                answer = pay_text
            # tin dạng danh sách (thông tin vé, lịch chạy) đã gọn => không rút gọn kẻo mất dòng
            elif answer and len(answer) > config.MAX_REPLY_CHARS and answer.count("\n- ") < 3:
                short = self._shorten(answer)
                if short:
                    log.info("Rút gọn câu trả lời %d -> %d ký tự", len(answer), len(short))
                    self._replace_last_answer(messages, answer, short)
                    answer = short
            if (answer and not pay_text and not handed_off and "?" not in answer and not promises_staff(answer)
                    and self._needs_next_step(conv_key, all_texts, handoffs_before)):
                better = self._with_next_step(conv_key, messages)
                if better:
                    log.info("Thêm bước tiếp theo vào câu trả lời cho %s", conv_key)
                    self._replace_last_answer(messages, answer, better)
                    answer = better
            self.store.save_messages(self._history_key(conv_key), messages)
            if handed_off:
                self.store.pause(conv_key)
            elif promises_staff(answer) and not tet_tracked and self.store.count_handoffs(conv_key) == handoffs_before:
                # Bot nói sẽ báo điều hành nhưng không gửi yêu cầu => tự tạo để nhân viên không bỏ sót.
                log.warning("Bot hứa báo điều hành nhưng chưa gửi yêu cầu, tự tạo yêu cầu cho %s", conv_key)
                self._handoff(conv_key, channel, {
                    "reason_code": "BOT_PROMISED",
                    "priority": "NORMAL",
                    "customer_phone": next(iter(sorted(self._linked_phones(conv_key))), ""),
                    "summary": f"Khách: {text[:250]} | Bot đã trả lời: {answer[:250]}",
                })
            if answer and not self.store.is_paused(conv_key):
                followup.touch(self.store, conv_key, channel)
            else:
                followup.stop(self.store, conv_key)
            return answer

    # ------------------------------------------------------------------
    def _shorten(self, answer: str) -> str:
        """Câu trả lời quá dài => nhờ model viết lại ngắn. Lỗi thì giữ nguyên (trả "")."""
        try:
            r = self.client.messages.create(
                model=config.CLAUDE_MODEL, max_tokens=400, system=SHORTEN_PROMPT,
                messages=[{"role": "user", "content": answer}])
            out = _text_of(r)
        except Exception:
            log.exception("Không rút gọn được câu trả lời")
            return ""
        return out if out and len(out) < len(answer) else ""

    @staticmethod
    def _replace_last_answer(messages: list, old: str, new: str) -> None:
        """Lịch sử lưu bản đã rút gọn để các lượt sau bot giữ giọng ngắn."""
        for m in reversed(messages):
            if m.get("role") != "assistant":
                continue
            c = m.get("content")
            if isinstance(c, str):
                m["content"] = new
            elif isinstance(c, list):
                texts = [b for b in c if isinstance(b, dict) and b.get("type") == "text"]
                if texts:
                    texts[0]["text"] = new
                    for b in texts[1:]:
                        b["text"] = ""
                    c[:] = [b for b in c if not (isinstance(b, dict) and b.get("type") == "text" and not b["text"])]
            return

    def _create(self, messages: list):
        kwargs = dict(
            model=config.CLAUDE_MODEL,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=messages,
            output_config={"effort": config.CLAUDE_EFFORT},
            cache_control={"type": "ephemeral"},
        )
        if config.CLAUDE_MODEL in FALLBACK_MODELS:
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
        return self.client.beta.messages.create(**kwargs)

    def _run(self, conv_key: str, channel: str, messages: list) -> tuple[str, bool]:
        handed_off = False
        for _ in range(MAX_TOOL_ROUNDS):
            response = self._create(messages)

            if response.stop_reason == "refusal":
                raise _Refused(getattr(response, "stop_details", None))

            # Luôn lưu nguyên khối nội dung trả về (kể cả thinking) để hội thoại hợp lệ ở lượt sau.
            messages.append({
                "role": "assistant",
                "content": [b.model_dump(mode="json", exclude_none=True) for b in response.content],
            })

            if response.stop_reason == "pause_turn":
                continue
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason != "tool_use" or not tool_uses:
                return _text_of(response), handed_off

            results = []
            for block in tool_uses:
                content, is_error = self._execute(conv_key, channel, block.name, block.input)
                if not is_error and self._should_pause(block.name, block.input, conv_key):
                    handed_off = True
                results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": content,
                    **({"is_error": True} if is_error else {}),
                })
            messages.append({"role": "user", "content": results})

        # Quá số vòng cho phép: không lưu lượt dở dang, chuyển người thật.
        raise _Refused("quá số vòng gọi công cụ")

    def _should_pause(self, name: str, args: dict, conv_key: str = "") -> bool:
        """Sau công cụ này bot có tạm dừng để nhân viên xử lý không."""
        if name == "move_ticket":  # chỉ dừng bot khi phải chuyển nhân viên dời vé
            if conv_key in self._move_staff:
                self._move_staff.discard(conv_key)
                return True
            return False
        if name == "submit_booking_request":
            # bot đã giữ chỗ => chưa dừng, chờ khách xác nhận thông tin vé để gửi chuyển khoản
            return conv_key not in self._no_pause
        return name == "handoff_to_human" and args.get("reason_code") not in NO_PAUSE_REASONS

    def _execute(self, conv_key: str, channel: str, name: str, args: dict) -> tuple[str, bool]:
        self._used[conv_key].add(name)
        try:
            if name == "submit_booking_request":
                hold = self._holds.get(conv_key)
                if (not hold and vexere.auto_hold_enabled() and conv_key not in self._hold_errors
                        and conv_key not in self._hold_nudged):
                    # đang bật tự đặt vé mà AI lại gửi phiếu cho điều hành (chưa thử đặt) => bắt đặt trước (1 lần/lượt)
                    self._hold_nudged.add(conv_key)
                    if vexere.SEAT_RE.search(args.get("rooms") or ""):
                        return ("CALL_HOLD_FIRST: đang bật tự đặt vé. KHÔNG gửi phiếu điều hành; gọi hold_seats với giường "
                                "khách đã chọn (đủ tên, năm sinh, SĐT, điểm đón, giá) để tự đặt trên hệ thống."), True
                    if args.get("route") and re.search(r"\d", args.get("departure_time") or "") \
                            and re.search(r"\d{1,2}/\d{1,2}", args.get("travel_date") or ""):
                        out = self._check_seats(conv_key, {k: args[k] for k in ("route", "travel_date", "departure_time")})
                        return ("CALL_HOLD_FIRST: khách CHƯA chọn giường. KHÔNG gửi phiếu điều hành. Hệ thống đã tự tra "
                                "sơ đồ: " + out + " Khách chọn xong thì gọi hold_seats."), True
                    return ("CALL_HOLD_FIRST: đang bật tự đặt vé nhưng khách CHƯA chọn giường. KHÔNG gửi phiếu điều hành; "
                            "gọi check_seats (gửi sơ đồ) và mời khách chọn giường, chọn xong thì gọi hold_seats."), True
                if hold:  # bot đã tự đặt vé: chỉ lưu thêm thông tin, chưa báo điều hành (báo khi khách gửi ảnh CK)
                    hold["booking"] = dict(args)
                    return ("OK: đã lưu (KHÔNG cần gửi điều hành). GỬI KHÁCH THÔNG TIN VÉ đúng mẫu ở kết quả "
                            "hold_seats."), False
                missing = self._booking_missing(conv_key, args)
                if missing:  # thiếu thông tin => bot tự hỏi khách, KHÔNG gửi điều hành
                    return ("NEED_INFO: CHƯA gửi điều hành vì còn thiếu: " + "; ".join(missing) + ". Hỏi khách "
                            "NGẮN GỌN những thông tin còn thiếu (gộp 1 tin), KHÔNG nói đã xác nhận đặt vé, KHÔNG nói "
                            "chuyển điều hành/nhân viên. Đủ thông tin thì gọi lại."), True
                why = self._hold_errors.pop(conv_key, "")
                if not why:  # ghi rõ vì sao bot không tự đặt, để nhân viên/người cài bot biết sửa đâu
                    why = ("tự đặt vé đang TẮT (thiếu VEXERE_AUTO_HOLD=1 trong .env)" if not vexere.auto_hold_enabled()
                           else ("AI chưa gọi lệnh đặt vé (hold_seats) dù khách đã chọn giường" if vexere.SEAT_RE.search(args.get("rooms") or "")
                      else "khách chưa chọn giường trên sơ đồ"))
                    if vexere.auto_hold_enabled():
                        self._record_hold_error(conv_key, why)
                        self._hold_errors.pop(conv_key, None)
                details = dict(args)
                if why:
                    details["vexere_hold"] = f"⚠️ Bot KHÔNG đặt được trên Vexere: {why}"
                hid = self._handoff(conv_key, channel, {
                    "reason_code": "BOOKING_REQUEST", "priority": "HIGH" if why else "NORMAL",
                    "customer_phone": args.get("customer_phone", ""),
                    "summary": (f"⚠️ Bot không đặt được trên Vexere ({why}) – nhân viên giữ chỗ tay. " if why else "")
                               + booking_summary(args),
                }, details=details)
                return (
                    f"OK: đã gửi phiếu đặt vé #{hid} cho điều hành. Báo khách: điều hành sẽ kiểm tra giường trống, "
                    "xác nhận chỗ và gửi thông tin thanh toán; vé CHƯA được xác nhận cho tới lúc đó."
                ), False
            if name == "check_seats":
                return self._check_seats(conv_key, args), False
            if name == "hold_seats":
                return self._hold_seats(conv_key, channel, args), False
            if name == "check_trips_on_date":
                return self._trips_on_date(args), False
            if name == "move_ticket":
                return self._move_ticket(conv_key, channel, args), False
            if name == "lookup_my_tickets":
                return self._my_tickets(conv_key, args.get("customer_phone", "")), False
            if name == "check_customer_history":
                return self._check_customer(conv_key, channel, args.get("customer_phone", ""), args.get("method", "")), False
            if name == "send_payment_info":
                return self._send_payment(conv_key), False
            if name == "query_knowledge_base":
                self._kb_asked.add(conv_key)
                return kb.query(args["category"], args["question"]), False
            if name == "handoff_to_human":
                nudge = self._handoff_nudge(conv_key, args)
                if nudge:
                    return nudge, True
                hid = self._handoff(conv_key, channel, args)
                if args.get("reason_code") in NO_PAUSE_REASONS:
                    return f"OK: đã gửi yêu cầu #{hid} cho bộ phận xử lý. Em vẫn tiếp tục hỗ trợ khách.", False
                return f"OK: đã tạo yêu cầu #{hid}, nhân viên điều hành sẽ liên hệ khách.", False
            return f"KB_ERROR: công cụ '{name}' không tồn tại.", True
        except Exception as e:  # lỗi công cụ không được làm sập cuộc trò chuyện
            log.exception("Lỗi công cụ %s", name)
            return f"KB_ERROR: {e}", True

    def _route_mismatch(self, conv_key: str, route: str, what: str) -> str:
        """Tuyến AI định tra/đặt khác chiều khách nói => chặn (1 lần cho mỗi cặp lệch; gọi lại y vậy thì cho qua)."""
        said = self._said_route.get(conv_key, "")
        base = (route or "").replace(" (VIP)", "").replace(" → ", " - ").strip()
        if not said or not base or said == base:
            return ""
        key, sig = f"route_ok:{conv_key}", f"{said}|{base}"
        if self.store.get_kv(key) == sig:
            return ""
        self.store.set_kv(key, sig)
        vip = f"{said} (VIP)"
        right = vip if (vip in vexere.ROUTES and (said not in vexere.ROUTES or "(VIP)" in (route or ""))) else said
        return (f"ROUTE_MISMATCH: khách nói đi {said.replace(' - ', ' → ')} nhưng em đang {what} tuyến {route}. "
                f"KHÔNG làm tiếp với tuyến này. Dùng đúng tuyến khách nói: route=\"{right}\" "
                f"({'tuyến Vũng Tàu chỉ có xe VIP' if 'Vũng Tàu' in said else 'giờ chạy theo chiều này'}) rồi gọi lại. "
                "Nếu khách vừa ĐỔI ý sang tuyến khác thì hỏi lại khách 1 câu cho chắc.")

    def _invented_info(self, conv_key: str, args: dict) -> str:
        """SĐT/họ tên bot ghi lên vé phải do khách nhắn (hoặc từ vé bot đã đặt trước cho khách này) => không tự bịa."""
        if conv_key not in self._said_text:
            return ""  # không qua reply() (công cụ chạy thử) => bỏ qua
        said = self._said_text[conv_key]
        try:
            prev = json.loads(self.store.get_kv(f"lastpax:{conv_key}") or "{}")
        except ValueError:
            prev = {}
        known = said + " " + " ".join(str(prev.get(k) or "") for k in ("name", "phone", "passengers"))
        known += " " + " ".join(self._linked_phones(conv_key))
        digits = re.sub(r"\D", "", known)
        phone = re.sub(r"\D", "", args.get("customer_phone") or "")
        if phone and phone not in digits:
            return (f"NEED_INFO: SĐT {phone} KHÁCH CHƯA NHẮN trong cuộc trò chuyện. KHÔNG tự điền SĐT. Hỏi khách: "
                    "\"Dạ anh/chị cho em xin số điện thoại để em ghi lên vé ạ?\"")
        flat = vexere._unaccent(known)
        names = [args.get("customer_name") or ""] + [p.get("name") or "" for p in args.get("passengers") or []]
        for n in names:
            words = [w for w in re.findall(r"\w+", vexere._unaccent(n)) if len(w) > 1]
            if words and not all(re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", flat) for w in words):
                return (f"NEED_INFO: họ tên \"{n}\" KHÁCH CHƯA NHẮN. KHÔNG tự đặt tên. Xin khách họ tên, năm sinh của "
                        "người đi rồi gọi lại hold_seats.")
        return ""

    def _date_mismatch(self, conv_key: str, date: str, what: str) -> str:
        """Ngày AI định tra/đặt khác ngày khách nói => chặn 1 lần (gọi lại y vậy thì cho qua)."""
        want = self._said_date.get(conv_key, "")
        try:
            got = vexere.normalize_date(date) if date else ""
        except Exception:
            return ""
        if not want or not got or got == want:
            return ""
        key, sig = f"date_ok:{conv_key}", f"{want}|{got}"
        if self.store.get_kv(key) == sig:
            return ""
        self.store.set_kv(key, sig)
        return (f"DATE_MISMATCH: theo tin khách, ngày đi là {want} nhưng em đang {what} ngày {got}. KHÔNG làm tiếp; gọi "
                f"lại với travel_date=\"{want}\". Chỉ khi khách nói rõ ngày {got} thì gọi lại y vậy.")

    def _hour_mismatch(self, conv_key: str, route: str, hour: str, what: str) -> str:
        """Giờ AI định tra/đặt khác giờ khách chọn => chặn 1 lần (gọi lại y vậy thì cho qua)."""
        said = self._said_hour.get(conv_key, "")
        try:
            got = vexere.fix_hour(route, hour)
            want = vexere.fix_hour(route, said) if said else ""
        except Exception:
            return ""
        if not want or got == want:
            return ""
        key, sig = f"hour_ok:{conv_key}", f"{want}|{got}|{route}"
        if self.store.get_kv(key) == sig:
            return ""
        self.store.set_kv(key, sig)
        return (f"HOUR_MISMATCH: khách chọn chuyến {want} nhưng em đang {what} chuyến {got}. KHÔNG làm tiếp; gọi lại với "
                f"departure_time=\"{want}\". Chỉ khi khách vừa đổi sang giờ {got} thì gọi lại y vậy.")

    def _booking_missing(self, conv_key: str, args: dict) -> list[str]:
        """Những thông tin còn thiếu/sai trên phiếu đặt vé (bot phải tự hỏi khách trước khi gửi điều hành)."""
        miss = []
        if not (args.get("route") or "").strip():
            miss.append("chiều đi")
        if not re.search(r"\d{1,2}/\d{1,2}", args.get("travel_date") or ""):
            miss.append("ngày đi")
        if not re.search(r"\d", args.get("departure_time") or ""):
            miss.append("giờ chuyến")
        if (args.get("vehicle_type") or "Chưa chọn") == "Chưa chọn":
            miss.append("loại xe (xe thường hay VIP)")
        if not re.search(r"\d", args.get("adults") or ""):
            miss.append("số người lớn")
        if not (args.get("customer_name") or "").strip():
            miss.append("họ tên")
        if not re.search(r"(19|20)\d{2}", args.get("birth_year") or ""):
            miss.append("năm sinh")
        if not re.fullmatch(r"0\d{9}", re.sub(r"[\s.\-]", "", args.get("customer_phone") or "")):
            miss.append("số điện thoại (10 số, bắt đầu bằng 0)")
        pickup = (args.get("pickup_point") or "").strip()
        if not pickup:
            miss.append("điểm đón (hỏi khách ở khu vực nào rồi gợi ý 1 điểm trong danh sách)")
        elif not kb.pickup_known(pickup):
            miss.append(f"điểm đón \"{pickup}\" không có trong danh sách (tra lại tài liệu, chọn đúng tên điểm gần khách)")
        if (vexere.enabled() and conv_key not in self._seat_fail and conv_key not in self._hold_errors
                and not vexere.SEAT_RE.search(args.get("rooms") or "")):
            miss.append("giường (gọi check_seats gửi sơ đồ, mời khách chọn giường; chọn xong thì gọi hold_seats)")
        return miss

    def _handoff_nudge(self, conv_key: str, args: dict) -> str:
        """Việc bot tự làm được thì nhắc bot tự làm thay vì chuyển điều hành (mỗi lượt nhắc 1 lần)."""
        code = args.get("reason_code")
        summary = args.get("summary") or ""
        route = vexere.main_route(summary)[0] or self._said_route.get(conv_key, "")
        if route and (code == "OUT_OF_SCOPE" or NOT_SERVED.search(summary)) and f"route:{conv_key}" not in self._staff_nudged:
            self._staff_nudged.add(f"route:{conv_key}")
            return (f"ON_ROUTE: chuyến khách hỏi THUỘC tuyến chính {route.replace(' - ', ' → ')} (nhà xe CÓ chạy). "
                   + ROUTE_COVERAGE + " KHÔNG nói nhà xe không chạy, KHÔNG chuyển điều hành: tự báo giờ, giá, "
                   "tra sơ đồ/đặt vé cho khách như bình thường.")
        if conv_key in self._staff_nudged:
            return ""
        msg = ""
        if code in ("BOOKING_REQUEST", "CUSTOMER_REQUEST", "OUT_OF_SCOPE", "API_ERROR") and vexere.enabled() \
                and SEAT_WISH.search(summary) and conv_key not in self._seat_fail \
                and not (self.store.get_kv(f"vexere_hold:{conv_key}") or "").strip("[] ") \
                and not booking_flow.get(self.store, conv_key):
            msg = ("BOT_CAN_DO: khách xin giường theo ý (liền nhau/tầng dưới...) cho vé MỚI => bot TỰ làm: gọi check_seats "
                   "(KHÔNG dùng lookup_my_tickets), xem \"Nhóm N giường liền nhau còn trống\" và giường trống theo tầng. "
                   "Còn đúng ý thì chọn các giường đó, báo khách rồi đặt tiếp; không còn thì gửi sơ đồ còn trống và nói "
                   "\"Dạ chỗ đó có người đặt hết rồi ạ, còn lại những giường này thôi, anh/chị chọn giúp em ạ.\"")
        elif code == "BOOKING_REQUEST" and conv_key not in self._holds \
                and not (self.store.get_kv(f"vexere_hold:{conv_key}") or "").strip("[] "):
            msg = ("BOT_CAN_DO: đặt vé mới thì bot TỰ làm, KHÔNG chuyển điều hành: hỏi đủ chiều đi, ngày, giờ, loại xe, "
                   "số người, điểm đón, họ tên, năm sinh, SĐT"
                   + (", gửi sơ đồ (check_seats) cho khách chọn giường rồi gọi hold_seats." if vexere.enabled()
                      else " rồi gọi submit_booking_request.")
                   + " Chỉ chuyển điều hành khi khách muốn SỬA vé đã đặt.")
        elif code == "OUT_OF_SCOPE" and conv_key not in self._kb_asked:
            msg = ("BOT_CAN_DO: CHƯA tra tài liệu. Gọi query_knowledge_base trước; tài liệu có câu trả lời thì tự trả lời "
                   "khách, chỉ khi NOT_FOUND mới gọi lại handoff_to_human.")
        if msg:
            self._staff_nudged.add(conv_key)
        return msg

    @staticmethod
    def _no_day_trip(route: str, date: str, hour: str) -> str:
        """Chuyến sáng/trưa (trước 17h) chỉ có vài ngày: hệ thống đọc được lịch ngày đó mà KHÔNG có giờ này => chặn."""
        try:
            h = vexere.normalize_hour(hour)
        except Exception:
            return ""
        if not h or h >= "17:00":
            return ""
        times = vexere.day_trips(route.strip(), date)
        if times is None or h in times:
            return ""
        return (f"NO_TRIP: ngày {date} KHÔNG có chuyến {h} (lịch trên hệ thống ngày đó: {', '.join(times)}). Nói khách: "
                f"\"Dạ ngày này bên em không có chuyến {h.replace(':', 'h')} ạ\" rồi mời chuyến khác (gọi "
                "check_trips_on_date để báo các chuyến của ngày đó). KHÔNG nói có chuyến này.")

    def _dong_nai_block(self, conv_key: str, route: str, hour: str) -> str:
        """Khách từ Nha Trang về Đồng Nai: chỉ đi chuyến xe thường 20:30 Nha Trang → Sài Gòn."""
        if not self._dong_nai.get(conv_key) or not route.strip().startswith("Nha Trang"):
            return ""
        try:
            hour = vexere.normalize_hour(hour) if hour else ""
        except vexere.VexereError:
            pass
        if route.strip() == "Nha Trang - Sài Gòn" and hour in ("", "20:30"):
            return ""
        return ("DONG_NAI_2030: khách về ĐỒNG NAI thì CHỈ đặt chuyến XE THƯỜNG 20:30 Nha Trang → Sài Gòn (route "
                "\"Nha Trang - Sài Gòn\", departure_time \"20:30\"). Báo khách: \"Dạ về Đồng Nai anh/chị đi chuyến xe "
                "giường 20h30 bên em nha ạ.\" rồi gọi lại với chuyến 20:30.")

    def _check_seats(self, conv_key: str, args: dict) -> str:
        if tet_status(args.get("route", ""), args.get("travel_date", "")):
            self._tet_stop.add(conv_key)
            return f"TET_STAFF: ngày đi là dịp Tết, nhân viên trả lời. Nói khách: \"{MSG_TET}\""
        bad = (self._no_day_trip(args.get("route", ""), args.get("travel_date", ""), args.get("departure_time", ""))
               or self._dong_nai_block(conv_key, args.get("route", ""), args.get("departure_time", ""))
               or self._route_mismatch(conv_key, args.get("route", ""), "tra")
               or self._date_mismatch(conv_key, args.get("travel_date", ""), "tra")
               or self._hour_mismatch(conv_key, args.get("route", ""), args.get("departure_time", ""), "tra"))
        if bad:
            return bad
        text, seats = vexere.check_seats(args["route"], args["travel_date"], args["departure_time"])
        if not seats:  # tra sơ đồ lỗi => bot không tự chọn giường được, cho phép gửi phiếu điều hành
            self._seat_fail.add(conv_key)
            return text
        if "(VIP)" in args["route"] and not any(x["code"].upper().startswith("VIP") for x in seats):
            # tuyến VIP mà sơ đồ là xe giường (mã A/B/C) => sai chuyến (giờ khác/xe tăng cường): không gửi cho khách
            return (f"WRONG_BUS: chuyến {args['departure_time']} trên hệ thống là xe GIƯỜNG (mã A/B/C), KHÔNG phải xe "
                    "phòng VIP (mã VIP1, VIP2...). KHÔNG gửi sơ đồ này. Kiểm tra lại giờ khách chọn (chuyến VIP của "
                    "tuyến này) rồi gọi lại check_seats; nếu đúng giờ khách chọn mà vẫn vậy thì chuyển điều hành.")
        try:
            title = f"{args['route']} • {args['departure_time']} • {args['travel_date']}"
            url = seatmap.save(seatmap.render_png(seats, title))
        except Exception:
            log.exception("Không vẽ được ảnh sơ đồ giường")
            url = ""
        if not url:
            return text + "\n=> Gửi khách SƠ ĐỒ CHỮ ở trên (chép nguyên văn), cuối tin hỏi khách chọn giường."
        self.pending_images[conv_key].append(url)
        head = text.split("\nSƠ ĐỒ CHỮ")[0]
        return (head + "\nẢNH SƠ ĐỒ GIƯỜNG đã được TỰ GỬI cho khách kèm tin trả lời (ô ĐỎ = đã có người, ô trắng = còn trống). "
                "KHÔNG chép sơ đồ, KHÔNG liệt kê giường; chỉ trả lời 1 câu ngắn, ví dụ: "
                "\"Dạ em gửi sơ đồ giường, ô đỏ là đã có người. Anh/chị chọn giường nào ạ?\"")

    def _hold_seats(self, conv_key: str, channel: str, args: dict) -> str:
        if tet_status(args.get("route", ""), args.get("travel_date", "")):
            self._tet_stop.add(conv_key)
            return f"TET_STAFF: ngày đi là dịp Tết, nhân viên trả lời. Nói khách: \"{MSG_TET}\""
        bad = (self._no_day_trip(args.get("route", ""), args.get("travel_date", ""), args.get("departure_time", ""))
               or self._dong_nai_block(conv_key, args.get("route", ""), args.get("departure_time", ""))
               or self._route_mismatch(conv_key, args.get("route", ""), "đặt")
               or self._date_mismatch(conv_key, args.get("travel_date", ""), "đặt")
               or self._hour_mismatch(conv_key, args.get("route", ""), args.get("departure_time", ""), "đặt"))
        if bad:
            return bad
        if "(VIP)" in args.get("route", "") and self._kids.get(conv_key) and not args.get("double_room"):
            kkey, ksig = f"kid_ok:{conv_key}", f"{args.get('total_amount')}|{','.join(args.get('seats') or [])}"
            if self.store.get_kv(kkey) != ksig:
                self.store.set_kv(kkey, ksig)
                return ("KID_PRICE: khách có TRẺ EM đi xe VIP. Theo tài liệu: bé ≤5 tuổi (cao dưới 1m3) nằm chung MIỄN PHÍ; "
                        "bé 6–10 tuổi nằm chung phòng người lớn, PHỤ THU 50% giá phòng (vd 450.000đ + 225.000đ); bé >10 "
                        "tuổi chuyển điều hành. Tính phụ thu vào ticket_price và total_amount rồi gọi lại hold_seats "
                        "(nếu đã tính đúng rồi thì gọi lại y vậy). KHÔNG hỏi khách bé có cần giường riêng.")
        seats = [s.strip().upper() for s in args.get("seats") or [] if s.strip()]
        if not seats:
            # khách CHƯA chọn giường (thường do bot quên gửi sơ đồ) => tự gửi sơ đồ, KHÔNG bắt khách "chọn thêm giường"
            out = self._check_seats(conv_key, {"route": args.get("route", ""), "travel_date": args.get("travel_date", ""),
                                               "departure_time": args.get("departure_time", "")})
            return ("NO_SEAT_CHOSEN: khách CHƯA chọn giường nên CHƯA giữ chỗ. KHÔNG nói \"chọn thêm giường\". "
                    "Kết quả tra sơ đồ: " + out)
        people = [p for p in args.get("passengers") or [] if (p.get("name") or "").strip()]
        double = bool(args.get("double_room"))
        if double and "(VIP)" not in args["route"]:
            return "NOT_HELD: phòng đôi chỉ có ở xe VIP. Hỏi lại khách loại xe/giường."
        need = len(seats) * (2 if double else 1)
        said = self._people.get(conv_key, 0)
        unit = "phòng" if double else "giường"
        sig = f"{','.join(sorted(seats))}|{said}|{len(people)}"
        ok_key = f"qty_ok:{conv_key}"
        confirmed = self.store.get_kv(ok_key) == sig  # đã hỏi lại khách về đúng chỗ lệch này, khách giữ nguyên
        ask = ""
        if said and need != said:
            # số người KHÁCH NÓI khác số giường khách chọn: không tự đoán, hỏi lại (khách tự sửa thì _people đã lấy số mới)
            ask = (f"Dạ anh/chị đi {said} người mà chọn {len(seats)} {unit} ({', '.join(seats)}), " +
                   (f"anh/chị muốn lấy cả {len(seats)} {unit} hay chỉ {said} {unit} ạ? Nếu {said} thì anh/chị chọn "
                    f"giúp em {unit} nào ạ." if need > said else
                    (f"anh/chị chọn thêm {said - need} {unit} nữa" if not double else f"anh/chị chọn thêm {unit} nữa")
                    + f", hay {len(seats)} {unit} là đủ ạ?"))
        elif people and len(people) < need:
            ask = (f"Dạ anh/chị chọn {len(seats)} {unit} mà em mới có thông tin {len(people)} hành khách, "
                   f"anh/chị kiểm tra lại giúp em số người đi và họ tên, năm sinh từng người ạ.")
        if said and need < said and not self._kids.get(conv_key):
            # người lớn nhiều hơn chỗ: KHÔNG BAO GIỜ đặt (không đủ chỗ), kể cả khách đồng ý
            cap = "1 phòng đôi chỉ cho 2 người" if double else "mỗi người lớn 1 giường"
            return (f"NOT_ENOUGH: khách đi {said} người mà chỉ chọn {len(seats)} {unit} – KHÔNG đủ chỗ ({cap}). "
                    f"KHÔNG giữ chỗ. Nói khách: \"Dạ {said} người lớn thì cần {said if not double else (said + 1) // 2} "
                    f"{unit} ạ, anh/chị chọn thêm {unit} giúp em nha.\" Nếu trong đó có bé nhỏ (bé 0–3 tuổi, hoặc bé "
                    "từ 5 tuổi trở xuống cao dưới 1m3) nằm chung với người lớn thì hỏi tuổi bé rồi mới tính lại.")
        if ask and not confirmed:
            self.store.set_kv(ok_key, sig)
            return (f"NEED_INFO: SỐ LƯỢNG KHÔNG KHỚP (khách nói {said or '?'} người, chọn {len(seats)} {unit}, "
                    f"có {len(people) or 1} hành khách). KHÔNG tự đoán. Hỏi lại khách đúng 1 câu: \"{ask}\" "
                    "Khách sửa lại thì làm theo thông tin MỚI NHẤT; khách xác nhận giữ nguyên thì gọi lại hold_seats y như cũ.")
        if confirmed:
            self.store.set_kv(ok_key, "")
        if people and len(people) > need:  # nhiều người hơn chỗ: không giữ được dù khách xác nhận
            return (f"NEED_INFO: {len(people)} hành khách nhưng {len(seats)} {'phòng đôi' if double else 'giường'} "
                    f"(cần {need} người). Đi 2 người thì chọn 2 giường, hoặc 1 phòng đôi nếu xe VIP. Hỏi khách cho khớp; "
                    "cần họ tên + năm sinh của TỪNG người.")
        if not re.fullmatch(r"0\d{9}", re.sub(r"\D", "", args.get("customer_phone") or "")):
            return ("NEED_INFO: chưa có SỐ ĐIỆN THOẠI hợp lệ (10 số, bắt đầu bằng 0) để ghi lên vé. "
                    "Hỏi khách: \"Dạ anh/chị cho em xin số điện thoại để em ghi lên vé ạ?\" rồi gọi lại hold_seats. "
                    "KHÔNG gửi phiếu cho nhân viên.")
        bad = self._invented_info(conv_key, args)
        if bad:
            return bad
        if not (args.get("customer_name") or "").strip():
            return "NEED_INFO: chưa có họ tên khách. Xin họ tên rồi gọi lại hold_seats. KHÔNG gửi phiếu cho nhân viên."
        if any(not (p.get("birth_year") or "").strip() for p in people):
            return "NEED_INFO: thiếu năm sinh của hành khách. Xin họ tên + năm sinh của từng người."
        pickup = (args.get("pickup_point") or "").strip()
        if not pickup:
            return ("NEED_INFO: chưa có điểm đón. Hỏi khách đang ở khu vực nào rồi gợi ý 1 điểm đón trong danh sách, "
                    "sau đó gọi lại hold_seats.")
        if not kb.pickup_known(pickup):
            log.warning("Chặn điểm đón không có trong danh sách: %r (%s)", pickup, conv_key)
            return (f"NEED_PICKUP: điểm đón \"{pickup}\" KHÔNG có trong danh sách điểm đón của nhà xe. Tra lại tài liệu "
                    "điểm đón (query_knowledge_base TICKET_BOOKING), chọn đúng TÊN một điểm trong danh sách gần khách "
                    "nhất rồi gọi lại hold_seats (Nha Trang thì ghi 'Trung chuyển Nha Trang: <địa chỉ>'). "
                    "TUYỆT ĐỐI không tự đặt tên điểm đón.")
        tet = tet_status(args["route"], args["travel_date"])
        if tet and double:
            return ("NOT_SOLD: dịp Lễ, Tết KHÔNG BÁN phòng đôi. KHÔNG giữ chỗ. Trả lời khách: \"Dạ dịp Tết bên em không bán "
                    "phòng đôi ạ, anh/chị đặt 2 phòng 1 người (920.000đ/phòng) hoặc đi xe thường (650.000đ/giường) giúp em "
                    "nha.\" Khách chọn xong thì gửi sơ đồ/giữ chỗ như thường (double_room=false).")
        if tet == "NO_PRICE" or (tet and self._kids.get(conv_key)):
            why = "trẻ em dịp Tết" if tet == "TET" else "chiều này trong dịp Tết"
            return (f"NO_PRICE: {why} CHƯA có giá. KHÔNG giữ chỗ. Gọi submit_booking_request (ghi giường khách chọn) để "
                    "điều hành báo giá; trả lời khách: \"Dạ ngày này bên em chưa có giá cho trường hợp của mình, em "
                    "chuyển điều hành báo giá cho anh/chị ngay ạ.\"")
        if tet:
            unit = TET_PRICE["VIP" if "(VIP)" in args["route"] else "thường"]
            want = unit * len(seats)
            price_txt = re.sub(r"\D", "", args.get("ticket_price") or "")
            total = args.get("total_amount")
            if str(unit) not in price_txt or (isinstance(total, int) and total and total != want):
                return (f"WRONG_PRICE: ngày {args['travel_date']} là dịp TẾT: giá {unit:,}đ/{'phòng' if unit == 920000 else 'giường'}"
                        .replace(",", ".") + f" x {len(seats)} = {want:,}đ".replace(",", ".") +
                        f". Gọi lại hold_seats với ticket_price và total_amount={want} đúng giá Tết.")
        elif not self._kids.get(conv_key):
            # ngày thường: giá niêm yết (xe thường 330.000đ/giường, VIP 450.000đ/phòng 1 người, 700.000đ/phòng đôi)
            vip = "(VIP)" in args["route"]
            unit = NORMAL_PRICE["VIP_DOUBLE" if vip and double else "VIP" if vip else "thường"]
            want = unit * len(seats)
            total = args.get("total_amount")
            try:
                total = int(re.sub(r"\D", "", str(total))) if total not in (None, "") else 0
            except ValueError:
                total = 0
            if total and total != want:
                kind = "phòng đôi VIP" if vip and double else "phòng VIP 1 người" if vip else "giường xe thường"
                return (f"WRONG_PRICE: giá {kind} ngày thường là {unit:,}đ x {len(seats)} = {want:,}đ".replace(",", ".")
                        + f", em đang ghi {total:,}đ".replace(",", ".") + f". Gọi lại hold_seats với total_amount={want} "
                        "và ticket_price đúng giá. KHÔNG tự giảm/tăng giá; khách xin giảm giá thì chuyển điều hành.")
        # giường đã giữ ở lượt trước (lúc 1 giường bị người khác đặt mất) => không giữ lại
        pkey = f"partial_hold:{conv_key}"
        try:
            prev = json.loads(self.store.get_kv(pkey) or "null")
        except ValueError:
            prev = None
        same_trip = prev and time.time() - prev.get("ts", 0) < 1800 and \
            [prev["route"], prev["date"], prev["hour"]] == [args["route"], args["travel_date"], args["departure_time"]]
        # các giường bot đã giữ cho khách này trong 2 giờ qua (chống giữ tràn, tối đa MAX_HOLD_SEATS)
        rkey = f"vexere_hold:{conv_key}"
        trip = "|".join([args["route"], args["travel_date"], args["departure_time"]])
        try:
            recent = [r for r in json.loads(self.store.get_kv(rkey) or "[]")
                      if isinstance(r, dict) and time.time() - r.get("t", 0) < 2 * 3600]
        except (ValueError, TypeError):
            recent = []
        mine = {r["s"] for r in recent if r.get("trip") == trip}
        kept = [s for s in seats if (same_trip and s in (prev or {}).get("held", [])) or s in mine]
        todo = [s for s in seats if s not in kept]
        if not todo:
            return (f"ALREADY_HELD: giường {', '.join(seats)} em đã giữ cho khách này rồi, KHÔNG giữ lại. Trả lời khách "
                    "theo đúng việc đang làm (chờ khách xác nhận thông tin vé / gửi chuyển khoản).")
        test_phones = {re.sub(r"\D", "", x) for x in (config._get("VEXERE_TEST_PHONES") or "").split(",") if x.strip()}
        if len(recent) + len(todo) > vexere.MAX_HOLD_SEATS and \
                re.sub(r"\D", "", args.get("customer_phone") or "") not in test_phones:
            self._record_hold_error(conv_key, f"khách này đã được bot giữ {len(recent)} giường trong 2 giờ qua "
                                              f"(tối đa {vexere.MAX_HOLD_SEATS}); số thử nghiệm thì thêm vào VEXERE_TEST_PHONES")
            return ("NOT_HELD: khách này đã được giữ nhiều giường trong 2 giờ qua; KHÔNG giữ thêm. "
                    "Gửi phiếu submit_booking_request, ghi rõ giường khách muốn để điều hành xử lý.")
        order = {s: i for i, s in enumerate(seats)}
        per = 2 if double else 1
        todo_people = [p for s in todo for p in people[order[s] * per:(order[s] + 1) * per]] if people else None
        new_held, errors = vexere.hold_seats(
            args["route"], args["travel_date"], args["departure_time"], todo, args["customer_name"],
            args["customer_phone"], args.get("birth_year", ""), args.get("pickup_point", ""), channel,
            args.get("ticket_price", ""), todo_people, double)
        if new_held:
            self.store.set_kv(rkey, json.dumps(recent + [{"t": time.time(), "s": x, "trip": trip} for x in new_held]))
        held = [s for s in seats if s in kept or s in new_held]
        taken = [e for e in errors if "SEAT_TAKEN" in e]
        if taken and len(taken) == len(errors):
            # có giường vừa bị khách khác đặt trước => giữ các giường đã được, mời khách chọn lại giường bị mất
            self.store.set_kv(pkey, json.dumps({"route": args["route"], "date": args["travel_date"],
                                                "hour": args["departure_time"], "held": held, "ts": time.time()}))
            lost = [e.split(":")[0] for e in taken]
            return (f"SEAT_TAKEN: giường {', '.join(lost)} vừa có khách khác đặt trước"
                    + (f"; giường {', '.join(held)} em ĐÃ GIỮ cho khách" if held else "") +
                    ". Gọi check_seats ngay để gửi sơ đồ mới, rồi trả lời khéo, ví dụ:\n"
                    f"\"Dạ em thành thật xin lỗi anh/chị vì sự bất tiện này ạ. Giường {', '.join(lost)} vừa có khách "
                    "khác đặt trước mình ít phút. Em gửi lại sơ đồ mới nhất, anh/chị chọn giúp em "
                    f"{'giường khác' if len(lost) == 1 else str(len(lost)) + ' giường khác'} nha"
                    + (f" (giường {', '.join(held)} em đã giữ cho mình rồi ạ)" if held else "") + ".\"\n"
                    "Khách chọn xong thì gọi lại hold_seats với ĐỦ danh sách giường.")
        self.store.set_kv(pkey, "")
        warn = [e for e in errors if "INFO_MISSING" in e]  # giữ được giường nhưng vé thiếu tên/SĐT
        errors = [e for e in errors if e not in warn]
        if held:
            # ghi vào phiếu đặt vé trên trang điều hành (submit_booking_request trong cùng lượt sẽ nhận kết quả này)
            self._holds[conv_key] = {
                "text": f"ĐÃ GIỮ {', '.join(held)} – {args['route']} {args['departure_time']} {args['travel_date']} "
                        + (f"– Giá: {args['ticket_price']} " if args.get("ticket_price") else "") + "(chưa thanh toán)" + (f" | ⚠️ KHÔNG giữ được: {'; '.join(errors)}" if errors else "")
                        + (f" | ⚠️ VÉ CHƯA CÓ THÔNG TIN KHÁCH, nhân viên điền tay: {'; '.join(warn)}" if warn else ""),
                "args": args, "channel": channel,
                "target": {"route": args["route"], "date": args["travel_date"], "hour": args["departure_time"],
                           "seats": held}}
        if held:
            self._no_pause.add(conv_key)
            self._pay_after.add(conv_key)  # gửi thông tin chuyển khoản ngay sau thông tin vé
            if self._send_ticket_card(conv_key, args, held):
                info_tmpl = ("ẢNH THÔNG TIN VÉ (SĐT, họ tên, chuyến, giường, giá) sẽ được TỰ GỬI NGAY SAU tin trả lời. "
                             "KHÔNG chép lại thông tin vé. Trả lời đúng 1 tin theo mẫu (có dòng trống):\n"
                             "\"Dạ khu <khu vực khách nói> anh/chị ra đón ở <điểm đón> ạ.\n\n"
                             "Dạ em xác nhận đặt vé cho anh/chị, thông tin vé và thông tin chuyển khoản em gửi ngay bên dưới, "
                             "anh/chị kiểm tra giúp em ạ.\"\n"
                             "(Bỏ dòng điểm đón nếu đã báo điểm đón cho khách ở tin trước.)\n"
                             "KHÔNG gọi submit_booking_request, KHÔNG nói đã thanh toán, KHÔNG gọi send_payment_info: hệ thống "
                             "TỰ GỬI ảnh tài khoản + tin chuyển khoản ngay sau ảnh vé. Khách xin trả tại văn phòng/lên xe "
                             "thì gọi check_customer như thường.")
                if tet_status(args["route"], args["travel_date"]):
                    info_tmpl += ("\nVÉ TẾT: cuối tin trả lời THÊM nguyên văn lưu ý (giữ xuống dòng):\n" + TET_NOTES)
                return (f"HELD: đã đặt (giữ chỗ) giường {', '.join(held)} trên hệ thống. " + info_tmpl if not errors else
                        f"PARTIAL: giữ được {', '.join(held)}, KHÔNG giữ được: {'; '.join(errors)}. "
                        + self._partial_card(conv_key, channel, args, held, errors) + info_tmpl)
        info_tmpl = ("GỬI KHÁCH THÔNG TIN VÉ đúng mẫu (mỗi dòng 1 ý, có dòng trống; nếu chưa báo điểm đón thì mở đầu "
                     "bằng \"Dạ khu <khu vực> anh/chị ra đón ở <điểm đón> ạ.\" + dòng trống):\n"
                     "Dạ em xác nhận đặt vé cho anh/chị ạ.\n\n- Tuyến: <đi> → <đến>\n- Ngày đi: <dd/mm/yyyy>, chuyến <giờ>\n"
                     f"- Giường: {', '.join(held)}\n- Điểm đón: <điểm đón>\n- Hành khách: <HỌ TÊN> – <SĐT>\n"
                     f"- Giá vé: {args.get('ticket_price') or '<giá>'}\n\n"
                     "Anh/chị kiểm tra lại giúp em, thông tin chuyển khoản em gửi ngay bên dưới ạ.\n"
                     "KHÔNG gọi submit_booking_request, KHÔNG nói đã thanh toán, KHÔNG gọi send_payment_info: hệ thống "
                     "TỰ GỬI ảnh tài khoản + tin chuyển khoản ngay sau tin này.")
        if held and not errors:
            return f"HELD: đã đặt (giữ chỗ) giường {', '.join(held)} trên hệ thống. " + info_tmpl
        if held:
            return (f"PARTIAL: giữ được {', '.join(held)}, KHÔNG giữ được: {'; '.join(errors)}. "
                    + self._partial_card(conv_key, channel, args, held, errors) + info_tmpl)
        self._record_hold_error(conv_key, "; ".join(errors))
        taken = [e for e in errors if "SEAT_TAKEN" in e]
        if taken:
            return (f"NOT_HELD: {'; '.join(errors)}. Xin lỗi khách ngắn gọn, gọi lại check_seats để gửi sơ đồ mới "
                    "và mời khách chọn giường khác.")
        return (f"NOT_HELD: không giữ được ({'; '.join(errors)}). Gọi submit_booking_request ghi giường khách muốn. "
                "Trả lời khách: nếu khách đã nói khu vực thì BÁO ĐIỂM ĐÓN trước (dòng 'Dạ khu ... anh/chị ra đón ở ... ạ.'), "
                "rồi nói em đã ghi nhận giường, nhân viên giữ chỗ và gửi thông tin vé ngay ạ. KHÔNG nói chữ 'điều hành'.")

    def _trips_on_date(self, args: dict) -> str:
        """Các chuyến của ngày đó (theo lịch cố định) + số giường trống đọc từ hệ thống bán vé."""
        trips = dict(TRIPS.get(args["direction"]) or {})
        base = args["direction"].replace(" → ", " - ")
        extra, read_ok = [], True
        # chuyến tăng cường theo ngày (sáng/trưa...): đọc danh sách chuyến trên hệ thống bán vé
        for route, kind, price in ((base, "xe thường 32 giường", "330.000đ"), (base + " (VIP)", "xe VIP phòng", "450.000đ")):
            if route not in vexere.ROUTES:
                continue
            got = vexere.day_trips(route, args["travel_date"])
            if got is None:
                read_ok = False
                continue
            for t in got:
                hh = t.replace(":", "h")
                if hh not in trips:
                    trips[hh] = (kind, price)
                    extra.append(hh)
        if not trips:
            return "NOT_FOUND: không có chuyến cố định cho chiều này, nói khách nhân viên kiểm tra."
        lines, offer = [], []
        for hour, (kind, price) in sorted(trips.items()):
            route = base + (" (VIP)" if "VIP" in kind else "")
            if route not in vexere.ROUTES and base + " (VIP)" in vexere.ROUTES and "VIP" in kind:
                route = base + " (VIP)"
            text, seats = vexere.check_seats(route, args["travel_date"], hour.replace("h", ":"))
            free = sum(1 for x in seats if x["free"]) if seats else None
            if hour in extra and not seats:
                # chuyến thêm mà KHÔNG mở được sơ đồ => không chắc có thật, không báo khách
                log.warning("Bỏ chuyến %s %s %s: không mở được trên hệ thống (%s)", route, args["travel_date"], hour, text[:80])
                extra.remove(hour)
                continue
            if not (text.startswith("NOT_FOUND") and seats == []) and free != 0:
                offer.append(f"- {hour} {kind} {price}")
            if text.startswith("NOT_FOUND") and seats == []:
                lines.append(f"- {hour} {kind} {price}: không có chuyến/chưa mở bán")
            elif free is None:
                lines.append(f"- {hour} {kind} {price}: chưa tra được chỗ (VẪN báo khách chuyến này, KHÔNG chuyển nhân viên)")
            else:
                lines.append(f"- {hour} {kind} {price}: còn {free} giường trống (route hệ thống: {route})"
                             + (f" – xe đón Ninh Diêm ~{NINH_PICKUP[hour][0]}, Ninh Hòa ~{NINH_PICKUP[hour][1]}"
                                if args["direction"].startswith("Nha Trang") and hour in NINH_PICKUP else ""))
        if extra:
            lines.append(f"(Chuyến {', '.join(sorted(extra))} là chuyến THÊM của riêng ngày này, đọc trên hệ thống bán vé.)")
        day = [h for h in extra if h < "17h"]
        if day:
            head = f"Dạ ngày {args['travel_date'][:5]} chiều {args['direction']} bên em có các chuyến:"
        elif read_ok:
            head = (f"Dạ ngày {args['travel_date'][:5]} bên em không có chuyến sáng/trưa ạ, chỉ có các chuyến tối "
                    f"{args['direction']}:")
        else:  # không đọc được lịch ngày đó: không khẳng định có/không chuyến sáng, KHÔNG chuyển nhân viên
            head = (f"Dạ ngày {args['travel_date'][:5]} hiện em chưa thấy chuyến sáng/trưa mở bán ạ, bên em có các chuyến tối "
                    f"{args['direction']}:")
        lines.append("\nTIN GỬI KHÁCH (khách hỏi các chuyến/chuyến sáng/trưa thì gửi NGUYÊN VĂN, ĐỦ TẤT CẢ các dòng, cả xe "
                     "VIP lẫn xe thường; KHÔNG bỏ chuyến nào, KHÔNG nói \"sáng mai có\" rồi liệt kê chuyến tối, KHÔNG chuyển "
                     "nhân viên):\n" + head + "\n\n" + "\n".join(offer or ["- (hết chỗ các chuyến)"]) +
                     "\n\nAnh/chị chọn chuyến nào ạ?")
        return (f"OK: ngày {args['travel_date']} chiều {args['direction']}:\n" + "\n".join(lines) +
                "\nBáo khách các chuyến + số giường trống (ngắn gọn), hỏi khách chọn chuyến nào. Khách chọn xong thì gọi "
                "check_seats chuyến đó để gửi sơ đồ và hỏi khách đổi sang giường nào. Dời vé chỉ đổi sang CÙNG LOẠI XE "
                "(cùng giá); khách muốn đổi loại xe thì báo nhân viên.")

    def _move_ticket(self, conv_key: str, channel: str, args: dict) -> str:
        """Dời vé cho CHÍNH CHỦ: kiểm tra chủ vé, hạn đổi (trước 4 tiếng), cùng loại xe, mỗi vé đổi 1 lần;
        rồi bấm M trên Vexere. Không tự làm được => phiếu cho nhân viên dời."""
        self._move_staff.discard(conv_key)
        phone = customer_history.norm_phone(args.get("customer_phone", ""))
        old = {"route": args["old_route"], "date": args["old_date"], "hour": args["old_time"], "seat": args["old_seat"].strip().upper()}
        new = {"route": args["new_route"], "date": args["new_date"], "hour": args["new_time"], "seat": args["new_seat"].strip().upper()}
        where = lambda t: f"{t['route']} {t['hour']} {t['date']} giường {t['seat']}"
        summary = f"Khách xin DỜI VÉ: {where(old)} → {where(new)}. SĐT {phone or args.get('customer_phone', '')}."

        def to_staff(why: str, reply: str) -> str:
            self._move_staff.add(conv_key)
            self._handoff(conv_key, channel, {"reason_code": "TICKET_MOVE", "priority": "HIGH", "customer_phone": phone,
                                              "summary": f"{summary} Bot CHƯA dời: {why}. Nhân viên dời giúp rồi gửi lại "
                                                         "thông tin vé cho khách."},
                          details={"customer_name": args.get("customer_name", ""), "customer_phone": phone,
                                   "route": new["route"], "travel_date": new["date"], "departure_time": new["hour"],
                                   "rooms": new["seat"], "pickup_point": args.get("pickup_point", ""),
                                   "notes": f"Vé cũ: {where(old)}"})
            return f"STAFF: {why}. Đã gửi nhân viên. Trả lời khách: \"{reply}\""

        if {tet_status(old["route"], old["date"]), tet_status(new["route"], new["date"])} & {"TET", "NO_PRICE"}:
            return ("NO_CHANGE_TET: vé dịp Tết KHÔNG hỗ trợ đổi, hủy vé. KHÔNG dời, KHÔNG chuyển nhân viên. Trả lời khách: "
                    "\"Dạ vé dịp Tết bên em không hỗ trợ đổi, hủy vé ạ, anh/chị thông cảm giúp em.\"")
        if not phone:
            return "NEED_PHONE: hỏi khách SĐT đặt vé rồi gọi lookup_my_tickets trước."
        if phone not in self._linked_phones(conv_key):
            return to_staff("SĐT chưa từng đặt vé qua cuộc trò chuyện này (không xác minh được chủ vé)",
                            "Dạ em chuyển nhân viên kiểm tra và dời vé giúp anh/chị ngay ạ.")
        try:
            od = vexere.normalize_date(old["date"])
            oh = vexere.normalize_hour(old["hour"])
            dep = dt.datetime.strptime(f"{od} {oh}", "%d/%m/%Y %H:%M").replace(tzinfo=VN_TZ)
        except (vexere.VexereError, ValueError):
            return "NEED_INFO: ngày/giờ vé cũ không hợp lệ. Gọi lookup_my_tickets để lấy đúng ngày giờ vé cũ."
        if dep - dt.datetime.now(VN_TZ) < dt.timedelta(hours=4):
            return to_staff("sát giờ chạy dưới 4 tiếng (quá hạn đổi vé)",
                            "Dạ vé chỉ đổi được trước giờ chạy ít nhất 4 tiếng ạ. Em chuyển nhân viên xem giúp anh/chị nha.")
        if ("(VIP)" in old["route"]) != ("(VIP)" in new["route"]) or \
                old["route"].replace(" (VIP)", "") != new["route"].replace(" (VIP)", ""):
            return to_staff("khách đổi khác tuyến/khác loại xe (giá có thể khác)",
                            "Dạ đổi sang loại xe khác giá vé sẽ khác, em chuyển nhân viên báo giá và đổi giúp anh/chị ạ.")
        key = f"moved:{phone}"
        try:
            moved = json.loads(self.store.get_kv(key) or "[]")
        except ValueError:
            moved = []
        if f"{old['route']}|{od}|{oh}|{old['seat']}" in moved:
            return to_staff("vé này đã dời 1 lần (chính sách chỉ đổi 1 lần)",
                            "Dạ vé đã đổi 1 lần rồi nên không đổi tiếp được ạ, em chuyển nhân viên xem giúp anh/chị.")
        if not vexere.auto_move_enabled():
            return to_staff("tự dời vé đang tắt (VEXERE_AUTO_MOVE)",
                            "Dạ em ghi nhận rồi ạ, nhân viên dời vé và gửi lại thông tin vé cho anh/chị ngay.")
        status, err = vexere.move_ticket(old, new, phone)
        if status == "ERROR":
            if "SEAT_TAKEN" in err:
                return f"SEAT_TAKEN: {err}. Xin lỗi khách, gọi lại check_seats gửi sơ đồ mới và mời khách chọn giường khác."
            if "NOT_OWNER" in err:
                return to_staff("SĐT trên vé không khớp SĐT khách", "Dạ em chuyển nhân viên kiểm tra vé giúp anh/chị ạ.")
            self._record_hold_error(conv_key, f"dời vé: {err}")
            return to_staff(f"lỗi khi bấm M trên hệ thống ({err})",
                            "Dạ em ghi nhận rồi ạ, nhân viên dời vé và gửi lại thông tin vé cho anh/chị ngay.")
        try:
            nd, nh = vexere.normalize_date(new["date"]), vexere.normalize_hour(new["hour"])
        except vexere.VexereError:
            nd, nh = new["date"], new["hour"]
        moved.append(f"{new['route']}|{nd}|{nh}|{new['seat']}")
        self.store.set_kv(key, json.dumps(moved[-20:]))
        self._handoff(conv_key, channel, {
            "reason_code": "TICKET_MOVE", "priority": "NORMAL", "customer_phone": phone,
            "summary": f"✅ BOT ĐÃ DỜI VÉ: {where(old)} → {where(new)}."
                       + (" ⚠️ Giường cũ chưa thấy trống, nhân viên kiểm tra lại." if status == "MOVED_CHECK_OLD" else "")})
        try:
            path = seatmap.save(seatmap.render_ticket({
                "phone": phone, "name": args.get("customer_name", ""), "seats": [new["seat"]],
                "hour": nh, "date": nd, "route": new["route"].replace(" (VIP)", ""),
                "price": args.get("ticket_price", ""), "pickup": args.get("pickup_point", "")}))
            self.pending_after[conv_key].append(path)
            card = "ẢNH THÔNG TIN VÉ MỚI sẽ tự gửi ngay sau tin trả lời. "
        except Exception:
            log.exception("Không vẽ được ảnh vé sau khi dời")
            card = "Ghi rõ chuyến, ngày, giường mới trong tin trả lời. "
        return (f"MOVED: đã dời vé sang {where(new)}. " + card +
                f"Trả lời khách 1 tin: \"Dạ em đã dời vé cho anh/chị sang chuyến {nh} ngày {nd}, giường {new['seat']}. "
                "Thông tin vé mới em gửi bên dưới ạ.\" KHÔNG nói chuyện thanh toán thêm (cùng giá).")

    def _record_hold_error(self, conv_key: str, err: str) -> None:
        """Lưu lý do bot không tự đặt được: ghi lên phiếu điều hành + ô "Tự đặt vé" đầu trang /admin + log."""
        self._hold_errors[conv_key] = err[:400]
        log.warning("Vexere giữ chỗ lỗi %s: %s", conv_key, err)
        try:
            self.store.set_kv("vexere_last_hold_error", json.dumps(
                {"t": int(time.time()), "err": err[:400]}, ensure_ascii=False))
        except Exception:
            pass

    def _partial_card(self, conv_key: str, channel: str, args: dict, held: list, errors: list) -> str:
        self._handoff(conv_key, channel, {
            "reason_code": "BOOKING_REQUEST", "priority": "HIGH", "customer_phone": args["customer_phone"],
            "summary": f"Bot đã giữ {', '.join(held)} nhưng KHÔNG giữ được: {'; '.join(errors)}. "
                       "Nhân viên xử lý giường còn lại."})
        return "Đã báo điều hành; nói khách giường còn lại điều hành sẽ báo sau. "

    def _send_ticket_card(self, conv_key: str, args: dict, held: list) -> bool:
        """Vẽ ảnh thông tin vé (giống thẻ vé Vexere, trạng thái "Đã đặt") gửi khách. Lỗi thì dùng tin chữ."""
        try:
            amount = booking_flow.valid_amount(args.get("total_amount"), len(held))
            path = seatmap.save(seatmap.render_ticket({
                "phone": re.sub(r"\D", "", args["customer_phone"]),
                "name": ", ".join(p["name"].upper() for p in args.get("passengers") or []) or args["customer_name"],
                "seats": held,
                "hour": vexere.normalize_hour(args["departure_time"]).replace(".", ":"),
                "date": vexere.normalize_date(args["travel_date"]).replace(".", "/"),
                "route": args["route"], "price": payment.format_vnd(amount) if amount else args.get("ticket_price", ""),
                "pickup": args.get("pickup_point", ""),
                "count": f"{len(held)} phòng đôi" if args.get("double_room") else ""}))
        except Exception:
            log.exception("Không vẽ được ảnh thông tin vé")
            return False
        self.pending_after[conv_key].append(path)  # ảnh vé gửi SAU câu "Dạ em xác nhận đặt vé..."
        return True

    def _flush_hold(self, conv_key: str) -> None:
        """Bot đã đặt vé trong lượt này => bắt đầu theo dõi đơn (chờ xác nhận -> gửi thanh toán -> chờ ảnh CK)."""
        hold = self._holds.pop(conv_key, None)
        if not hold:
            return
        a = hold["args"]
        details = {**(hold.get("booking") or {}),
                   "customer_name": a["customer_name"], "birth_year": a.get("birth_year", ""),
                   "customer_phone": a["customer_phone"], "route": hold.get("booking", {}).get("route") or a["route"],
                   "travel_date": a["travel_date"], "departure_time": a["departure_time"],
                   "pickup_point": a.get("pickup_point", ""), "rooms": ", ".join(hold["target"]["seats"]),
                   "vexere_hold": hold["text"], "vexere": hold["target"],
                   "notes": "; ".join(f"{p['name']} ({p.get('birth_year', '')})" for p in a.get("passengers") or [])
                            + (" – phòng đôi" if a.get("double_room") else "")}
        amount = booking_flow.valid_amount(a.get("total_amount"), len(hold["target"]["seats"]))
        details["estimated_price"] = (payment.format_vnd(amount) if amount else "") + (
            f" ({a['ticket_price']})" if a.get("ticket_price") else "")
        prev = booking_flow.get(self.store, conv_key)
        pd = (prev or {}).get("details") or {}
        if prev and pd.get("vexere") != hold["target"] and self._is_change(conv_key, pd, hold["target"]):
            # khách ĐỔI chuyến (không phải mua thêm vé) => KHÔNG gộp tiền; báo nhân viên hủy giữ chỗ cũ trên Vexere
            old = f"{pd.get('route', '')} {pd.get('departure_time', '')} {pd.get('travel_date', '')} giường {pd.get('rooms', '')}"
            details["notes"] = "; ".join(x for x in (details.get("notes"), f"⚠️ KHÁCH ĐỔI từ vé cũ: {old} – HỦY giữ chỗ cũ") if x)
            self._handoff(conv_key, hold["channel"], {
                "reason_code": "CHANGE_TRIP", "priority": "HIGH",
                "customer_phone": a["customer_phone"],
                "summary": (f"Khách ĐỔI chuyến. Bot đã giữ chỗ MỚI: {hold['text']}. Nhân viên HỦY giữ chỗ CŨ trên Vexere: "
                            f"{old}" + (" (vé cũ ĐÃ gửi thông tin chuyển khoản – kiểm tra khách đã CK chưa để trừ/hoàn)"
                                        if prev.get("pay_sent") else " (vé cũ chưa thanh toán)") + "."),
            })
        elif prev and not prev.get("pay_sent") and pd.get("vexere") != hold["target"]:
            # vé trước của khách chưa gửi thanh toán => gộp chung 1 lần chuyển khoản, không làm mất vé trước
            details["earlier_tickets"] = [*(pd.get("earlier_tickets") or []),
                                          {k: pd.get(k, "") for k in ("route", "travel_date", "departure_time", "rooms",
                                                                     "vexere_hold", "estimated_price")}]
            details["notes"] = "; ".join(x for x in (details.get("notes"), (
                f"⚠️ GỘP THANH TOÁN với vé trước chưa thanh toán: {pd.get('route', '')} {pd.get('departure_time', '')} "
                f"{pd.get('travel_date', '')} giường {pd.get('rooms', '')} ({pd.get('estimated_price', '')})")) if x)
            if amount and prev.get("amount"):
                amount += prev["amount"]
                details["estimated_price"] = f"{payment.format_vnd(amount)} (gồm cả vé trước)"
        booking_flow.start(self.store, conv_key, hold["channel"], details, amount)
        # nhớ thông tin người đặt để lần đặt vé sau (vé về, vé ngày khác) không hỏi lại
        self.store.set_kv(f"lastpax:{conv_key}", json.dumps({
            "name": a["customer_name"], "birth_year": a.get("birth_year", ""), "phone": a["customer_phone"],
            "passengers": [f"{p['name']} ({p.get('birth_year', '')})" for p in a.get("passengers") or []],
            "pickup": a.get("pickup_point", ""), "route": details["route"], "ts": time.time()}, ensure_ascii=False))

    def _is_change(self, conv_key: str, prev: dict, new: dict) -> bool:
        """Vé mới là khách ĐỔI vé cũ (cùng chiều, khách nói đổi/dời...) hay MUA THÊM (vé về, thêm người...)."""
        last = (self._last_text.get(conv_key) or "").lower()
        if _ADD_RE.search(last):
            return False
        if _CHANGE_RE.search(last) or _FIX_RE.search(last):
            return True
        same_dir = (prev.get("vexere") or {}).get("route", "").replace(" (VIP)", "") == new["route"].replace(" (VIP)", "")
        return same_dir  # cùng chiều mà không nói "thêm" => coi là đổi (an toàn hơn: không thu tiền 2 vé)

    def _last_passenger_note(self, conv_key: str) -> str:
        """Khách đã đặt vé trước đó (trong 60 ngày) => nhắc bot dùng lại tên, năm sinh, SĐT cho vé mới."""
        try:
            p = json.loads(self.store.get_kv(f"lastpax:{conv_key}") or "{}")
        except ValueError:
            return ""
        if not p.get("phone") or time.time() - p.get("ts", 0) > 60 * 86400:
            return ""
        who = f"{p['name']}" + (f" ({p['birth_year']})" if p.get("birth_year") else "") + f", SĐT {p['phone']}"
        others = f"; người đi cùng: {', '.join(p['passengers'])}" if p.get("passengers") else ""
        pick = f"; điểm đón vé trước ({p.get('route', '')}): {p['pickup']}" if p.get("pickup") else ""
        return ("[Hệ thống: THÔNG TIN KHÁCH ĐÃ DÙNG Ở VÉ BOT VỪA ĐẶT: " + who + others + pick + ". Khách đặt thêm vé "
                "(vé về, ngày khác, chuyến khác) thì DÙNG LẠI tên, năm sinh, SĐT này, KHÔNG hỏi lại; chỉ hỏi cái mới: chiều "
                "đi, ngày, giờ, số người, giường, điểm đón (điểm đón vé trước chỉ dùng lại khi CÙNG chiều). Khi chốt vé mới "
                "ghi rõ \"em đặt theo tên … – SĐT … như vé trước ạ\" để khách sửa nếu người đi khác. Khách nói đi cho "
                "người khác thì hỏi thông tin người đó.]\n")

    def _earlier_context(self, conv_key: str) -> str:
        """Khách quay lại sau khi hội thoại đã reset: tóm tắt lần nhắn trước + vé bot đã đặt để bot hiểu khách nói
        vé nào (vd "mai c ck được k?") mà KHÔNG hỏi lại SĐT/vé."""
        prev = self.store.load_previous(self._history_key(conv_key))
        lines = []
        for m in prev:
            c = m.get("content")
            if not isinstance(c, str) or not c.strip():
                if isinstance(c, list):  # lượt trả lời có gọi công cụ: lấy phần chữ
                    c = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
                else:
                    continue
            c = _HEADER_RE.sub("", c).split(receipt.OLD_TICKET_SEP)[0].strip()
            if c:
                who = "Khách" if m.get("role") == "user" else "Bot"
                lines.append(f"{who}: {' '.join(c.split())[:200]}")
        lines = lines[-8:]
        raw = self.store.get_kv(booking_flow.PREFIX + conv_key)
        ticket = ""
        if raw:
            try:
                b = json.loads(raw)
            except ValueError:
                b = None
            if b and time.time() - b.get("ts", 0) <= 14 * 86400:
                d = b.get("details") or {}
                ticket = (f"Vé bot đã đặt cho khách: {d.get('route', '')} {d.get('departure_time', '')} ngày "
                          f"{d.get('travel_date', '')}, giường {d.get('rooms', '')}, tên {d.get('customer_name', '')}, "
                          f"SĐT {d.get('customer_phone', '')}"
                          + (f", tiền {payment.format_vnd(b['amount'])}" if b.get("amount") else "")
                          + (", ĐÃ gửi thông tin chuyển khoản" if b.get("pay_sent") else "") + ".")
        phones = ", ".join(sorted(self._linked_phones(conv_key)))
        if not (lines or ticket or phones):
            return ""
        body = " | ".join(lines)
        out = ("[Hệ thống: NGỮ CẢNH LẦN NHẮN TRƯỚC của chính khách này (hội thoại cũ đã qua hơn "
               f"{config.CONVERSATION_RESET_HOURS:g} giờ). Khách nói \"vé\", \"chuyến đó\", \"mai ck\", \"đổi giờ\"... "
               "mà không nói rõ thì là nói về chuyện dưới đây: TỰ hiểu và trả lời luôn, KHÔNG hỏi lại SĐT hay vé nào. "
               + (ticket + " " if ticket else "")
               + (f"SĐT khách đã dùng: {phones} (cần xem vé thì gọi lookup_my_tickets với SĐT này, không hỏi khách). "
                  if phones else "")
               + (f"Tin gần nhất: {body}" if body else ""))
        return out.replace("]", ")") + "]\n"

    def _linked_phones(self, conv_key: str) -> set[str]:
        """SĐT đã gắn với cuộc trò chuyện này (bot đặt vé / phiếu điều hành trước đó của chính khách này)."""
        out = set()
        b = booking_flow.get(self.store, conv_key)
        if b:
            out.add(customer_history.norm_phone((b.get("details") or {}).get("customer_phone", "")))
        for h in self.store.list_handoffs(include_resolved=True):
            if h["conv_key"] == conv_key:
                out.add(customer_history.norm_phone(h.get("customer_phone") or ""))
                out.add(customer_history.norm_phone((h.get("details") or {}).get("customer_phone", "")))
        out.discard("")
        return out

    def _my_tickets(self, conv_key: str, phone: str) -> str:
        phone = customer_history.norm_phone(phone)
        if not phone:
            return "NEED_PHONE: hỏi khách SĐT đặt vé (1 câu ngắn) rồi gọi lại."
        if phone not in self._linked_phones(conv_key):
            # chống người lạ dò lịch đi của người khác bằng SĐT
            return ("NOT_ALLOWED: SĐT này chưa từng đặt vé qua cuộc trò chuyện này nên em KHÔNG đọc thông tin vé. Gọi "
                    "handoff_to_human (CUSTOMER_REQUEST) ghi SĐT + điều khách hỏi, trả lời \"Dạ em báo nhân viên kiểm tra "
                    "ngay ạ.\"")
        h = vexere.customer_lookup(phone)
        if not h:
            return ("NOT_FOUND: chưa tra được hệ thống. Gọi handoff_to_human (CUSTOMER_REQUEST), trả lời \"Dạ em báo nhân "
                    "viên kiểm tra ngay ạ.\"")
        if not h.get("cards"):
            return "OK: không thấy vé nào của SĐT này trên hệ thống. Hỏi lại khách SĐT đặt vé có đúng không."
        return ("OK: các vé của khách trên hệ thống (mới nhất trước):\n- " + "\n- ".join(h["cards"]) +
                "\nKhách HỎI về vé của mình => chỉ trả lời đúng điều khách hỏi, ngắn gọn (giờ, ngày, giường, trạng thái, "
                "mã vé), KHÔNG nói giờ đón. Khách muốn đặt vé MỚI \"đi như vé này\" => KHÔNG đọc lại vé cũ cho khách; "
                "lấy họ tên/năm sinh/số người trên vé cũ (nếu có) dùng cho vé mới, chỉ hỏi phần còn thiếu.")

    def _check_customer(self, conv_key: str, channel: str, phone: str, method: str = "văn phòng") -> str:
        """Khách muốn trả tại văn phòng / lên xe: KHÔNG tự quyết, gửi phiếu cho nhân viên xác nhận trên trang điều hành."""
        if not customer_history.norm_phone(phone):
            return "NEED_PHONE: hỏi khách SĐT đặt vé (1 câu ngắn) rồi gọi lại."
        method = "lên xe" if "xe" in (method or "") else "văn phòng"
        h = customer_history.lookup(self.store, phone)
        v = customer_history.verdict(h)
        seen = f"{h['trips']} lượt đi, {h['cancels']} lần hủy" if h else "chưa có lịch sử"
        hint = {"TRUSTED": "khách quen, có thể đồng ý", "MANY_CANCELS": "hủy nhiều, nên yêu cầu chuyển khoản"}.get(
            v, "khách mới/đi ít, cân nhắc")
        b = booking_flow.office(self.store, conv_key)  # dừng tự gửi thông tin chuyển khoản, chờ nhân viên quyết
        d = dict((b or {}).get("details") or {})
        d["pay_method"] = method
        d["customer_history"] = f"{seen} – gợi ý: {hint}"
        if b and b.get("amount"):
            d.setdefault("estimated_price", payment.format_vnd(b["amount"]))
        self._handoff(conv_key, channel, {
            "reason_code": "PAY_AT_OFFICE", "priority": "HIGH",
            "customer_phone": customer_history.norm_phone(phone),
            "summary": f"Khách xin thanh toán {'khi lên xe' if method == 'lên xe' else 'tại văn phòng'} – CHỜ NHÂN VIÊN XÁC NHẬN. "
                       f"Lịch sử: {seen} ({hint}). "
                       + (f"Vé bot đã đặt: giường {', '.join((d.get('vexere') or {}).get('seats') or [])} – "
                          f"{booking_summary(d)} – GIÁ VÉ {d.get('estimated_price') or 'chưa rõ'}." if b else
                          "Chưa có vé bot đặt.")
                       + " Đồng ý: bấm 'Đồng ý cho trả sau'. Không đồng ý: bấm 'Gửi thông tin thanh toán'."},
            details=d)
        return ("SENT_TO_STAFF: đã gửi nhân viên xác nhận. Trả lời khách đúng 1 câu: \"Dạ em báo nhân viên xác nhận "
                "giúp anh/chị, anh/chị đợi em chút ạ.\" KHÔNG tự đồng ý, KHÔNG từ chối, KHÔNG gọi send_payment_info, "
                "KHÔNG nhắc lịch sử đi xe của khách.")

    def _send_payment(self, conv_key: str) -> str:
        b = booking_flow.claim_payment(self.store, conv_key)
        if not b:
            return ("NOT_SENT: không có vé bot vừa đặt cho khách này, hoặc đã gửi thanh toán rồi. KHÔNG tự viết số "
                    "tài khoản; nếu chưa gửi thì nói khách điều hành sẽ gửi thông tin thanh toán.")
        url = payment.image_path()
        if not b["amount"] or not url:
            log.warning("Không tự gửi chuyển khoản cho %s: số tiền %s, ảnh %r", conv_key, b["amount"], url)
            payment_fallback(self, conv_key, b)
            return ("NOT_SENT: chưa tính được số tiền. Đã báo điều hành gửi thanh toán; nói khách nhân viên gửi ngay ạ.")
        self.pending_images[conv_key].append(url)
        self._payment_text[conv_key] = payment.build_message(b["amount"])
        return ("SENT: hệ thống ĐÃ TỰ GỬI khách ảnh tài khoản và tin hướng dẫn chuyển khoản. "
                "Em không cần viết gì thêm (không lặp lại số tài khoản/số tiền).")

    def _needs_next_step(self, conv_key: str, all_texts: list[str], handoffs_before: int) -> bool:
        """Khách đang đặt vé dở (chưa giữ chỗ xong, chưa chuyển nhân viên, khách chưa nói thôi) => câu trả lời phải
        có bước tiếp theo."""
        if self.store.is_paused(conv_key) or self.store.count_handoffs(conv_key) != handoffs_before:
            return False
        b = booking_flow.get(self.store, conv_key)
        last = (all_texts[-1] if all_texts else "").lower()
        new_trip = bool(vexere._places(last) or BOOK_WORDS.search(last))  # khách hỏi/đặt thêm chuyến khác
        if self.pending_after.get(conv_key) or conv_key in self._holds \
                or (b and time.time() - b.get("ts", 0) < 2 * 3600 and not new_trip):
            return False  # vừa giữ chỗ: hệ thống tự gửi thông tin vé/chuyển khoản
        if followup.NO_NEED.search(last):
            return False
        joined = " ".join(all_texts).lower()
        return bool(BOOK_WORDS.search(joined) or vexere._places(joined))

    def _false_hold(self, conv_key: str, answer: str | None, turn_start: float) -> bool:
        """Câu trả lời nói đã/sẽ giữ vé nhưng lượt này KHÔNG giữ được giường nào (và không có vé đã giữ trước đó
        khớp giờ bot nói) => nói sai, phải sửa."""
        if not answer or not any(HOLD_CLAIM.search(x) and not _HOLD_IF.search(x)
                                 for x in re.split(r"(?<=[.!?\n])", answer) if "?" not in x):
            return False
        b = booking_flow.get(self.store, conv_key)
        if b and b.get("ts", 0) >= turn_start:
            return False  # vừa giữ thật trong lượt này
        if b:  # vé đã giữ ở lượt trước: chỉ chấp nhận khi bot nói đúng giờ của vé đó (hoặc không nói giờ)
            hours = {f"{int(h):02d}:{m or '00'}" for h, m in re.findall(r"(\d{1,2})\s*(?:h|giờ|:)\s*(\d{2})?", answer)}
            return bool(hours) and (b.get("details") or {}).get("departure_time", "") not in hours
        return True

    def _fix_false_hold(self, conv_key: str, channel: str, messages: list, answer: str,
                        turn_start: float) -> tuple[str, bool]:
        work = list(messages) + [{"role": "user", "content": (
            "[Hệ thống: câu trả lời vừa rồi của em nói đã/sẽ giữ vé nhưng em CHƯA giữ được giường nào trên hệ thống "
            "(chưa gọi hold_seats thành công). TUYỆT ĐỐI KHÔNG nói đã giữ/đã đặt. Làm tiếp bước còn thiếu: chưa rõ chiều "
            "đi/ngày đi/số người thì hỏi khách (1 câu hỏi); đủ chiều, ngày, giờ thì gọi check_seats để gửi sơ đồ giường "
            "trống cho khách chọn; khách đã chọn giường và đủ họ tên, năm sinh, SĐT thì gọi hold_seats. Chỉ viết tin gửi "
            "khách, kết thúc bằng câu hỏi bước tiếp theo.]")}]
        try:
            out, handed = self._run(conv_key, channel, work)
        except Exception:
            log.exception("Không sửa được câu nói sai đã giữ vé cho %s", conv_key)
            out, handed = "", False
        self._flush_hold(conv_key)
        out = (out or "").strip()
        if not out or self._false_hold(conv_key, out, turn_start):
            out = ("Dạ để em giữ chỗ được, anh/chị cho em biết mình đi từ đâu đến đâu, ngày nào và mấy người "
                   "giúp em nhé ạ?")
        return out, handed

    def _with_next_step(self, conv_key: str, messages: list) -> str:
        """Viết lại câu trả lời, thêm 1 câu hỏi dẫn khách sang bước kế tiếp. Lỗi thì trả ""."""
        work = list(messages) + [{"role": "user", "content": (
            "[Hệ thống: câu trả lời vừa rồi của em CHƯA có BƯỚC TIẾP THEO nên khách dễ bỏ dở. Viết lại câu trả lời đó "
            "để gửi khách: giữ nguyên nội dung, thêm ở CUỐI 1 câu hỏi ngắn dẫn khách sang bước kế tiếp của việc đặt vé "
            "(thông tin còn thiếu tiếp theo theo thứ tự: chiều đi → ngày đi → số người → giờ/loại xe → điểm đón → chọn "
            "giường → họ tên, năm sinh, SĐT). Thông tin khách đã nói thì KHÔNG hỏi lại. Đúng 1 câu hỏi. KHÔNG gọi công "
            "cụ. Chỉ viết tin gửi khách.]")}]
        try:
            out, _ = self._run(conv_key, "NEXT_STEP", work)
        except Exception:
            log.exception("Không thêm được bước tiếp theo cho %s", conv_key)
            return ""
        out = (out or "").strip()
        return out if "?" in out and len(out) <= config.MAX_REPLY_CHARS * 2 else ""

    def followup(self, conv_key: str, n: int) -> str | None:
        """Khách im lâu khi CHƯA đặt xong vé => 1 tin nhắc nhẹ đúng bước đang dở. None = không cần nhắc."""
        with self._locks[conv_key]:
            if self.store.is_paused(conv_key):
                return None
            messages = self.store.load_messages(self._history_key(conv_key))
            texts = _user_texts(messages)
            if not texts or followup.NO_NEED.search(texts[-1].lower()):
                return None
            def _txt(c):
                if isinstance(c, list):
                    c = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
                return (c or "").strip() if isinstance(c, str) else ""
            last_bot = next((t for t in (_txt(m.get("content")) for m in reversed(messages)
                                         if m.get("role") == "assistant") if t), "")
            booking = booking_flow.get(self.store, conv_key)
            joined = " ".join(texts).lower()
            booking_talk = bool(BOOK_WORDS.search(joined) or vexere._places(joined))
            if not booking and not (booking_talk and "?" in last_bot):
                return None  # không phải đang dở việc đặt vé (hoặc bot không chờ khách trả lời)
            stage = ("khách đã được giữ chỗ và nhận thông tin chuyển khoản nhưng CHƯA gửi ảnh chuyển khoản: nhắc nhẹ khách "
                     "chuyển khoản theo thông tin em đã gửi ở trên rồi gửi ảnh để em xác nhận vé (KHÔNG viết số tài khoản)"
                     if booking and booking.get("pay_sent") else
                     "khách đang đặt vé dở: nhắc lại đúng câu hỏi/bước đang chờ khách (vd chọn giờ, chọn giường, gửi họ "
                     "tên/năm sinh/SĐT) để khách dễ trả lời tiếp")
            work = list(messages) + [{"role": "user", "content": (
                f"[Hệ thống: KHÁCH CHƯA TRẢ LỜI (nhắc lần {n}). Đây KHÔNG phải tin của khách. {stage}. Viết ĐÚNG 1 tin "
                "ngắn (1–2 câu), mở đầu bằng \"Dạ\", thân thiện, KHÔNG gây áp lực, KHÔNG gọi công cụ, KHÔNG nhắc lại "
                "nguyên văn tin trước" + (", cuối tin có thể nói nếu anh/chị cần đổi giờ/ngày thì em hỗ trợ" if n > 1 else "")
                + ". Nếu khách đã nói không đặt nữa/để sau thì chỉ trả lời đúng chữ SKIP.]")}]
            try:
                answer, _ = self._run(conv_key, "FOLLOWUP", work)
            except Exception:
                log.exception("Không soạn được tin nhắc khách %s", conv_key)
                answer = ""
            answer = (answer or "").strip()
            if not answer:
                answer = ("Dạ anh/chị chuyển khoản xong gửi giúp em ảnh để em xác nhận vé nha ạ."
                          if booking and booking.get("pay_sent") else
                          "Dạ anh/chị còn cần em hỗ trợ đặt vé không ạ?")
            if "SKIP" in answer.upper():
                return None
            messages.append({"role": "assistant", "content": answer})
            self.store.save_messages(self._history_key(conv_key), messages)
            return answer

    def note_sent(self, conv_key: str, text: str) -> None:
        """Tin hệ thống tự gửi ngoài lượt trả lời (thanh toán) => báo cho bot biết ở lượt sau."""
        self.store.set_kv(f"botnote:{conv_key}", text[:300])

    def pop_pay_after(self, conv_key: str) -> bool:
        """Bot vừa đặt vé trong lượt này => sau tin trả lời + ảnh vé thì gửi luôn thông tin chuyển khoản."""
        if conv_key in self._pay_after:
            self._pay_after.discard(conv_key)
            return True
        return False

    def pop_after_images(self, conv_key: str) -> list[str]:
        """Ảnh gửi sau câu trả lời (ảnh thông tin vé)."""
        return self.pending_after.pop(conv_key, [])

    def pop_images(self, conv_key: str) -> list[str]:
        """Ảnh cần gửi khách trước câu trả lời (sơ đồ giường)."""
        return self.pending_images.pop(conv_key, [])

    def _tet_to_staff(self, conv_key: str, channel: str, text: str, messages: list | None = None) -> str:
        """Vé Tết do nhân viên trả lời: báo khách đợi, gửi nhân viên (ưu tiên), tạm dừng bot với khách này."""
        if messages is None:
            messages = self.store.load_messages(self._history_key(conv_key))
        messages = [m for m in messages if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
        messages += [{"role": "user", "content": text}, {"role": "assistant", "content": MSG_TET}]
        self.store.save_messages(self._history_key(conv_key), messages)
        m = _PHONE_RE.search(text or "")
        self._handoff(conv_key, channel, {
            "reason_code": "TET_QUESTION", "priority": "HIGH",
            "customer_phone": re.sub(r"\D", "", m.group()) if m else "",
            "summary": f"Khách hỏi vé Tết, nhân viên trả lời giúp. Khách nhắn: {(text or '').strip()[:300]}",
        })
        self.store.pause(conv_key)
        return MSG_TET

    def track_tet(self, conv_key: str, channel: str, text: str) -> bool:
        """Tin có chữ "tết" => đưa khách vào danh sách Khách đặt vé Tết (mỗi khách 1 mục, tin sau ghi nối thêm)."""
        if not _TET_RE.search(text or ""):
            return False
        try:
            m = _PHONE_RE.search(text)
            self._handoff(conv_key, channel, {
                "reason_code": "TET_CALLBACK", "priority": "NORMAL",
                "customer_phone": re.sub(r"\D", "", m.group()) if m else "",
                "summary": f"Khách nhắn: {text.strip()[:300]}",
            })
        except Exception:
            log.exception("Không ghi được danh sách Khách đặt vé Tết")
        return True

    def _handoff(self, conv_key: str, channel: str, data: dict, details: dict | None = None) -> int:
        data = {k: v for k, v in data.items() if v not in ("", None)}
        if data.get("reason_code") == "TET_CALLBACK":
            old = self.store.pending_handoff(conv_key, "TET_CALLBACK")
            if old:  # đã có trong danh sách: ghi nối thêm, không báo nhân viên lần nữa
                add = data.get("summary", "")
                summary = old["summary"] if add in (old["summary"] or "") else f"{old['summary']} | {add}"[:1500]
                self.store.update_handoff(old["id"], summary, data.get("customer_phone"))
                return old["id"]
        hid = self.store.add_handoff(conv_key, channel, data, details)
        notify_staff(format_handoff(hid, conv_key, channel, data, details))
        return hid


MSG_TET = "Dạ anh/chị đợi em xíu, nhân viên bên em sẽ trả lời anh/chị ngay ạ."
_TET_RE = re.compile(r"(?<!\w)t[ếêe]t(?!\w)", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){8,10}(?!\d)")

_PROMISE_RE = re.compile(
    r"(báo|chuyển|nhắc|gửi|chuyển lời|chuyển thông tin)[^.?!\n]{0,25}(điều hành|nhân viên|bộ phận|kế toán|quản lý)"
    r"|(điều hành|nhân viên|bộ phận|kế toán)[^.?!\n]{0,40}(liên hệ|gọi lại|gọi cho|kiểm tra|xác nhận|phản hồi|gửi|báo lại|hỗ trợ)",
    re.IGNORECASE,
)


def promises_staff(answer: str | None) -> bool:
    """Câu trả lời có hứa chuyển cho người thật xử lý không."""
    return bool(answer) and bool(_PROMISE_RE.search(answer))


def booking_summary(b: dict) -> str:
    people = f"{b.get('adults') or '?'} người lớn" + (f", {b['children']}" if b.get("children") else "")
    who = " ".join(x for x in (b.get("customer_name", ""), f"({b['birth_year']})" if b.get("birth_year") else "",
                               b.get("customer_phone", "")) if x)
    parts = [
        f"Khách {who}" if who else "",
        f"đặt vé {b.get('route', '')}",
        f"ngày {b.get('travel_date', '')} {b.get('departure_time', '')}".strip(),
        b.get("vehicle_type", ""),
        people,
        f"đón {b.get('pickup_point')}" if b.get("pickup_point") else "",
        f"giá {b.get('estimated_price')}" if b.get("estimated_price") else "",
    ]
    return ", ".join(p for p in parts if p)


def create_agent(store: Store) -> "Agent":
    """Chọn trợ lý theo PHUCAN_PROVIDER: 'claude' (mặc định) hoặc 'openai'."""
    if config.PROVIDER == "openai":
        from .agent_openai import OpenAIAgent
        return OpenAIAgent(store)
    return Agent(store)


def _text_of(response) -> str:
    return "\n".join(b.text for b in response.content if b.type == "text").strip()


def payment_fallback(agent, conv_key: str, b: dict) -> None:
    """Không tự gửi được thanh toán (thiếu số tiền/ảnh tài khoản) => phiếu cho điều hành gửi tay."""
    d = b.get("details") or {}
    agent._handoff(conv_key, b.get("channel", ""), {
        "reason_code": "BOOKING_REQUEST", "priority": "HIGH", "customer_phone": d.get("customer_phone", ""),
        "summary": "🎫 Bot đã đặt vé nhưng CHƯA gửi được thông tin thanh toán (chưa rõ số tiền). Nhân viên gửi thanh "
                   "toán cho khách. " + booking_summary(d)}, details=d)


# Giá vé Tết Âm lịch 2027 (Mùng 1 = 06/02/2027). Chiều đi Nha Trang: 23 Chạp – Mùng 3; chiều về: Mùng 3 – Mùng 10.
# bot khẳng định đã/sẽ giữ vé (chỉ được nói khi hold_seats giữ được thật)
HOLD_CLAIM = re.compile(
    r"(đã|em|vừa)\s+(giữ|đặt)\s+(vé|chỗ|giường|ghế|phòng)|giữ\s+(vé|chỗ|giường|ghế)\s+(luôn|rồi|ngay|cho)|"
    r"(vé|chỗ|giường|ghế)[^.?!\n]{0,25}(đã|được)\s+(được\s+)?(giữ|đặt)", re.IGNORECASE)
_HOLD_IF = re.compile(r"(?<!\w)(để em|nếu|khi nào|muốn|cần|chưa|không|ko)(?!\w)", re.IGNORECASE)
# khu vực Đồng Nai (khách từ Nha Trang về đây chỉ đi chuyến xe thường 20:30)
_DONG_NAI_RE = re.compile(r"(?<![a-z])(dong nai|bien hoa|trang bom|dau giay|long khanh|xuan loc|long thanh|ho nai|"
                         r"amata|tam hiep|tan van|cay xoai|tri an|bau ca|gia kiem|nhon trach|dinh quan|"
                         r"cong vien 30/4)(?![a-z])")


class _DongNai:
    """Khu vực Đồng Nai (khách từ Nha Trang về đây chỉ đi chuyến xe thường 20:30); khớp cả có dấu/không dấu."""
    @staticmethod
    def search(text: str):
        return _DONG_NAI_RE.search(vexere._unaccent(text or ""))


DONG_NAI = _DongNai()
BOOK_WORDS = re.compile(r"đặt|vé|chuyến|mấy giờ|xe 22|phòng|giường|ghế")
SEAT_WISH = re.compile(r"liền nhau|gần nhau|cạnh nhau|kế nhau|sát nhau|tầng dưới|tầng trên|đầu xe|cuối xe|"
                       r"(sắp|xếp).{0,20}(giường|ghế|chỗ)", re.IGNORECASE)
NOT_SERVED = re.compile(r"không chạy|chỉ chạy|không có tuyến|ngoài tuyến|không đi qua|không phục vụ", re.IGNORECASE)
ROUTE_COVERAGE = ("Tuyến Sài Gòn ⇄ Nha Trang gồm mọi điểm dọc Quốc lộ 1A và cao tốc: Đồng Nai, Bình Thuận, Phan Rang, "
                  "Cam Ranh, Diên Khánh, Nha Trang, Ninh Hòa, Ninh Diêm. Tuyến Vũng Tàu ⇄ Nha Trang đón ở Vũng Tàu, "
                  "Bà Rịa, Phú Mỹ (dọc đường 2/9 và Quốc lộ 51) rồi cũng chạy tới Nha Trang – Ninh Hòa – Ninh Diêm.")
TET_TO_NT = (dt.date(2027, 1, 30), dt.date(2027, 2, 8))
TET_FROM_NT = (dt.date(2027, 2, 8), dt.date(2027, 2, 15))
# Tết Dương lịch (nhận cọc qua nhân viên): chiều đi Nha Trang 30/12–01/01, chiều về 03/01–05/01
TET_DL_TO_NT = (dt.date(2026, 12, 30), dt.date(2027, 1, 1))
TET_DL_FROM_NT = (dt.date(2027, 1, 3), dt.date(2027, 1, 5))
TET_PRICE = {"thường": 650000, "VIP": 920000}
NORMAL_PRICE = {"thường": 330000, "VIP": 450000, "VIP_DOUBLE": 700000}  # ngày thường (theo kien_thuc)
TET_NOTES = ("⚠️ Lưu ý quan trọng:\n📌 Không hỗ trợ đổi, hủy vé\n📌 Không hỗ trợ mang thú cưng lên xe.\n"
             "📌 Miễn phí hành lý đi kèm bao gồm: 1 vali <10kg và 1 balo nhỏ.\n"
             "📑 Nếu anh/chị cần xuất vé điện tử vui lòng thông báo trước hoặc trong ngày khởi hành. Sau ngày khởi hành, "
             "Phúc An không hỗ trợ giải quyết các vấn đề phát sinh liên quan. Giá vé trên hóa đơn sẽ chênh lệch so với thực tế.")


def tet_status(route: str, date: str) -> str:
    """'' = ngày thường; 'TET' = ngày Tết có giá; 'NO_PRICE' = dịp Tết nhưng chiều này chưa có giá;
    'TET_DL' = dịp Tết Dương lịch (nhân viên trả lời)."""
    try:
        d = dt.datetime.strptime(vexere.normalize_date(date), "%d/%m/%Y").date()
    except (vexere.VexereError, ValueError):
        return ""
    to_nt = not route.strip().startswith("Nha Trang")
    lo, hi = TET_DL_TO_NT if to_nt else TET_DL_FROM_NT
    if lo <= d <= hi:
        return "TET_DL"  # dịp Tết Dương lịch: nhân viên nhận cọc, bot không tự đặt
    if not (TET_TO_NT[0] <= d <= TET_FROM_NT[1]):
        return ""
    lo, hi = TET_TO_NT if to_nt else TET_FROM_NT
    return "TET" if lo <= d <= hi else "NO_PRICE"


_YEAR_RE = re.compile(r"(?<!\d)(19[3-9]\d|200\d|201\d)(?!\d)")
_HEADER_RE = re.compile(r"^\[(Kênh|Khách ĐÃ|Hệ thống)[^\]]*\]\n?", re.MULTILINE)


_DAY_RE = re.compile(r"(?<!\w)(hôm nay|tối nay|ngày mai|tối mai|sáng mai|trưa mai|mai đi|đi mai|ngày mốt|ngày kia|mốt"
                     r"|thứ (?:hai|ba|tư|năm|sáu|bảy|2|3|4|5|6|7)|chủ nhật|\d{1,2}/\d{1,2}(?:/\d{2,4})?)(?!\w)")
_CHANGE_RE = re.compile(r"đổi|dời|chuyển (qua|sang)|thay vì|không đi .{0,20}nữa|hủy|huỷ|lùi|lên ngày|qua ngày", re.IGNORECASE)
DAY_TRIP_ASK = re.compile(r"(?<!\w)(sáng|trưa|ban ngày|buổi sáng|chuyến sớm|9h45|12h15|9h|10h sáng|11h|12h)(?!\w)")


def _says_day_trip(answer: str | None) -> bool:
    """Câu trả lời khẳng định có chuyến sáng/trưa (không phải nói không có / chỉ hỏi lại)."""
    low = (answer or "").lower()
    if not low or re.search(r"không có chuyến|ko có chuyến|hết chuyến|không chạy|tùy ngày|tuỳ ngày", low):
        return False
    return bool(re.search(r"9h45|12h15|(?<!không )(?<!ko )\b(có|còn) (chuyến|xe)", low))


_ADD_RE = re.compile(r"thêm|vé về|chiều về|khứ hồi|2 chiều|hai chiều|cả đi cả về|đi và về|cho người|đặt tiếp", re.IGNORECASE)
_FIX_RE = re.compile(r"nhầm|lộn|không phải|ko phải|k phải|chứ không|chứ k\b|đổi lại|sửa lại|sửa thành|đổi thành|"
                     r"lấy lại|ghi lại|viết lại|thay bằng|à không|ủa không|xin lỗi", re.IGNORECASE)
_KID_RE = re.compile(r"(?<!\w)(bé|em bé|con nhỏ|trẻ em|trẻ nhỏ|em nhỏ|\d+\s*tuổi|\d+\s*th\b)", re.IGNORECASE)
_PEOPLE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*(?:người|ng|vé|khách)(?!\w)")
_HOUR_RE = re.compile(r"(?<![\d/])([12]?\d)\s*(?:h|g|giờ)\s*(\d{2})?(?!\w)")
_AREAS = ["thủ đức", "quận 9", "q9", "quận 2", "q2", "thủ thiêm", "quận 12", "q12", "gò vấp", "bình thạnh", "tân bình",
          "tân phú", "bình tân", "phú nhuận", "hóc môn", "củ chi", "nhà bè", "bình chánh", "quận 1", "q1", "quận 3", "quận 4",
          "quận 5", "quận 6", "quận 7", "quận 8", "quận 10", "quận 11", "dĩ an", "thuận an", "bình dương", "biên hòa",
          "trảng bom", "dầu giây", "long thành", "nhơn trạch", "long khánh", "xuân lộc", "suối tiên", "long thạnh mỹ",
          "bà rịa", "phú mỹ", "vũng tàu", "ninh hòa", "ninh diêm", "diên khánh", "cam ranh", "phan rang"]


def _user_texts(messages: list) -> list[str]:
    """Chữ khách đã nhắn trong lịch sử (bỏ các dòng hệ thống bot tự chèn)."""
    out = []
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            out.append(_HEADER_RE.sub("", m["content"]))
    return out


# lịch chạy tối ngày thường: (chiều, giờ) -> loại xe, giá. Khách chọn giờ = chọn luôn loại xe + giá, KHÔNG hỏi lại.
TRIPS = {
    "Sài Gòn → Nha Trang": {"20h00": ("xe thường 32 giường", "330.000đ"), "22h30": ("xe thường 32 giường", "330.000đ"),
                            "22h15": ("xe VIP phòng", "450.000đ")},
    "Nha Trang → Sài Gòn": {"20h30": ("xe thường 32 giường", "330.000đ"), "21h00": ("xe thường 32 giường", "330.000đ"),
                            "21h30": ("xe VIP phòng", "450.000đ")},
    "Vũng Tàu → Nha Trang": {"20h30": ("xe VIP phòng", "450.000đ")},
    "Nha Trang → Vũng Tàu": {"21h00": ("xe VIP phòng", "450.000đ")},
}
_SG = ("sài gòn", "sg", "hcm", "tphcm", "thủ đức", "bình thạnh", "gò vấp", "quận", "q1", "q2", "q9", "biên hòa",
       "biên hoà", "đồng nai", "long khánh", "bình dương")
_HOUR_FULL_RE = re.compile(r"(?<![\d/])([12]?\d)\s*(?:h|g|giờ|:)\s*(\d{2})?\s*(tối|đêm|chiều|sáng|trưa)?(?!\w)")


def _direction(low: str) -> str:
    """Chiều khách nói, dạng 'Sài Gòn → Nha Trang' ('' nếu chưa rõ)."""
    return vexere.direction(low).replace(" - ", " → ")


# Giờ xe đón ở Ninh Diêm / Ninh Hòa (chiều về) theo lịch trình trên hệ thống bán vé; giờ chuyến là giờ ở VP Nha Trang.
NINH_PICKUP = {"20h30": ("18h45", "19h00"), "21h00": ("19h15", "19h30"), "21h30": ("19h15", "19h30")}
_NINH_RE = re.compile(r"ninh\s*di[êe]m|ninh\s*h[òo]a|ninh\s*hoà|\bnd\b", re.IGNORECASE)


def ninh_note(low: str) -> str:
    """Khách lên xe ở Ninh Diêm/Ninh Hòa đi Sài Gòn/Vũng Tàu => nhắc giờ xe đón thật ở khu của khách."""
    if not _NINH_RE.search(low) or re.search(r"(về|tới|đến|ra|đi)\s+(ninh\s*di[êe]m|ninh\s*h[òo]a)", low):
        return ""
    times = "; ".join(f"chuyến {k}: Ninh Diêm ~{a}, Ninh Hòa ~{b}" for k, (a, b) in NINH_PICKUP.items())
    return (f"khách lên xe ở Ninh Diêm/Ninh Hòa => giờ xe ĐÓN ở khu khách: {times} "
            "(báo giờ đón này kèm chuyến, KHÔNG nói như thể xe đón lúc 20h30/21h00)")


def pick_trip(low: str) -> str:
    """Giờ khách chọn ("20h", "8g tối", "10h30 tối"...) -> chuyến + loại xe + giá theo lịch. '' nếu không rõ."""
    hours = _HOUR_FULL_RE.findall(low)
    if not hours:
        return ""
    h, mnt, part = hours[-1]
    h = int(h)
    if h < 12 and part in ("tối", "đêm", "chiều") or (h in (8, 9, 10) and not part and mnt in ("", "00", "30", "15")
                                                           and not re.search(r"sáng|trưa", low)):
        h += 12 if h < 12 else 0
    hh = f"{h}h{mnt or '00'}"
    d = _direction(low)
    options = [(k, v[hh]) for k, v in TRIPS.items() if hh in v and (not d or k == d)]
    if len(options) == 1:
        route, (kind, price) = options[0]
        return (f"chuyến {hh} {route} = {kind} {price}/{'phòng' if 'VIP' in kind else 'giường'} "
                "(khách chọn giờ = ĐÃ CHỌN loại xe và giá này, KHÔNG hỏi lại loại xe)")
    return f"giờ {hh}"


_WEEKDAY = {"thứ hai": 0, "thứ 2": 0, "thứ ba": 1, "thứ 3": 1, "thứ tư": 2, "thứ 4": 2, "thứ năm": 3, "thứ 5": 3,
            "thứ sáu": 4, "thứ 6": 4, "thứ bảy": 5, "thứ 7": 5, "chủ nhật": 6, "cn": 6}
_DATE_WORD_RE = re.compile(
    r"(?<![\w/.,])(\d{1,2})\s*[/\-]\s*(\d{1,2})(?:\s*[/\-]\s*(\d{2,4}))?(?![\w/.,])|"
    r"(?<!\w)(hôm nay|tối nay|đêm nay|chiều nay|sáng nay|trưa nay|ngày mai|sáng mai|trưa mai|chiều mai|tối mai|đêm mai|"
    r"mai|ngày mốt|ngày kia|mốt|thứ hai|thứ ba|thứ tư|thứ năm|thứ sáu|thứ bảy|thứ [2-7]|chủ nhật|cn)(?!\w)")
_NOT_DAY_RE = re.compile(r"(công viên|cv|đường|đ\.|ngã \d|vòng xoay|bến xe|chợ|số)\s*\d{1,2}/\d{1,2}|"
                         r"mai chí thọ|mai linh|(chị|anh|em|cô|bạn|tên|bà|ông|tuyết|xuân|thanh|ngọc|hoa) mai(?!\w)")


_REL_DAY_RE = re.compile(r"(?<!\w)(mai|hôm nay|tối nay|đêm nay|sáng nay|trưa nay|chiều nay|bây giờ|giờ này)(?!\w)")


def midnight_note(text: str, now: dt.datetime | None = None) -> str:
    """Khách nhắn sau 0h (trước 5h) mà nói "mai", "sáng mai", "tối nay"... => dễ lệch 1 ngày: bot phải hỏi lại, nêu rõ
    ngày tháng."""
    now = now or dt.datetime.now(VN_TZ)
    low = _NOT_DAY_RE.sub(" ", (text or "").lower())
    if now.hour >= 5 or not _REL_DAY_RE.search(low):
        return ""
    today, tomorrow = now.date(), now.date() + dt.timedelta(days=1)
    f = lambda d: d.strftime("%d/%m")
    return (f"[Hệ thống: bây giờ là {now:%H:%M}, ĐÃ QUA NỬA ĐÊM nên hôm nay là {f(today)}. Khách nói \"mai/sáng mai/"
            f"tối nay...\" có thể đang tính theo ngày hôm qua: \"sáng mai\" thường là SÁNG NAY {f(today)} (vài tiếng nữa), "
            f"\"tối mai\" có thể là tối nay {f(today)} hoặc tối {f(tomorrow)}. KHÔNG tự chọn ngày: hỏi lại khách 1 câu, "
            f"nêu rõ ngày tháng, vd \"Dạ anh/chị đi sáng nay {f(today)} hay sáng {f(tomorrow)} ạ?\". Khách nói rõ rồi "
            "mới tra chuyến/giữ chỗ.]\n")


def said_date(texts: list[str], now: dt.datetime | None = None) -> str:
    """Ngày đi khách nói gần nhất, dạng dd/mm/yyyy ('' nếu chưa nói hoặc không chắc)."""
    now = now or dt.datetime.now(VN_TZ)
    today = now.date()
    for t in reversed(texts):
        low = _NOT_DAY_RE.sub(" ", (t or "").lower())
        if re.search(r"tuần (sau|tới|kia)", low):
            return ""  # "thứ 2 tuần sau": không chắc ngày nào
        found = list(_DATE_WORD_RE.finditer(low))
        if not found:
            continue
        m = found[-1]
        if m.group(1):
            d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
            if not (1 <= d <= 31 and 1 <= mo <= 12):
                continue
            year = (2000 + int(y) if y and len(y) == 2 else int(y)) if y else today.year
            try:
                day = dt.date(year, mo, d)
            except ValueError:
                continue
            if not y and day < today - dt.timedelta(days=30):
                day = day.replace(year=year + 1)
            return day.strftime("%d/%m/%Y")
        w = m.group(4)
        if now.hour < 5 and ("mai" in w or w.endswith("nay")):
            return ""  # nhắn sau nửa đêm: "mai"/"tối nay" có thể tính theo hôm qua => không chắc (bot hỏi lại khách)
        if w.endswith("nay"):
            return today.strftime("%d/%m/%Y")
        if "mai" in w:
            return (today + dt.timedelta(days=1)).strftime("%d/%m/%Y")
        if w in ("ngày mốt", "ngày kia", "mốt"):
            return (today + dt.timedelta(days=2)).strftime("%d/%m/%Y")
        wd = _WEEKDAY.get(w)
        if wd is None:
            return ""
        ahead = (wd - today.weekday()) % 7
        return "" if ahead == 0 else (today + dt.timedelta(days=ahead)).strftime("%d/%m/%Y")  # trùng thứ hôm nay: không chắc
    return ""


def said_hour(texts: list[str]) -> str:
    """Giờ chuyến khách nói gần nhất (dạng HH:MM), chỉ nhận giờ có trong lịch chạy; '' nếu chưa nói."""
    valid = {h for v in TRIPS.values() for h in v}
    for t in reversed(texts):
        low = t.lower()
        hours = _HOUR_FULL_RE.findall(low)
        if not hours:
            continue
        h, mnt, part = hours[-1]
        h = int(h)
        if h < 12 and part in ("tối", "đêm", "chiều") or (h in (8, 9, 10) and not part and mnt in ("", "00", "30", "15")
                                                               and not re.search(r"sáng|trưa", low)):
            h += 12 if h < 12 else 0
        hh = f"{h}h{mnt or '00'}"
        if hh in valid:
            return f"{h:02d}:{mnt or '00'}"
        last = list(_HOUR_FULL_RE.finditer(low))[-1]
        before = low[max(0, last.start() - 14):last.start()]
        if (part in ("sáng", "trưa") or (part == "chiều" and h >= 12) or 11 <= h <= 19) \
                and re.search(r"(chuyến|đi|xe|đặt|giữ)\s*(lúc|khoảng)?\s*$", before) \
                and not re.search(r"tới|đến nơi|đón|trả", low):
            return f"{h:02d}:{mnt or '00'}"  # chuyến sáng/trưa/chuyến thêm (khách nói rõ "chuyến 11h30")
    return ""


def known_info(texts: list[str]) -> str:
    """Rút nhanh các thông tin chắc chắn khách đã nhắn (SĐT, năm sinh, mã giường) để bot không hỏi lại."""
    phones, years, seats = [], [], []
    dropped = {"SĐT": [], "năm sinh": [], "giường": []}
    for t in texts:
        fix = bool(_FIX_RE.search(t))  # khách tự sửa ("à nhầm", "không phải", "đổi lại"...) => bỏ thông tin cũ cùng loại
        new_p = []
        for m in _PHONE_RE.finditer(t):
            p = re.sub(r"\D", "", m.group())
            new_p.append("0" + p[2:] if p.startswith("84") else p)
        clean = _PHONE_RE.sub(" ", t)
        new_y = _YEAR_RE.findall(clean)
        new_s = [sm.group().upper().replace(" ", "") for sm in vexere.SEAT_RE.finditer(clean)]
        for label, cur, got in (("SĐT", phones, new_p), ("năm sinh", years, new_y), ("giường", seats, new_s)):
            if got and fix:
                dropped[label] += [x for x in cur if x not in got]
                cur.clear()
            for x in got:
                if x not in cur:
                    cur.append(x)
    joined = "\n".join(texts)
    low = joined.lower()
    parts = []
    days = [m.group(0) for m in _DAY_RE.finditer(low)]
    if days:
        parts.append("ngày đi \"" + days[-1] + "\"")
    people = _PEOPLE_RE.findall(low)
    if people:
        before = [x for x in dict.fromkeys(people[:-1]) if x != people[-1]]
        parts.append(f"{people[-1]} người" + (f" (MỚI NHẤT; trước đó nói {', '.join(before)} người)" if before else ""))
    trip = pick_trip(low)
    if trip:
        parts.append(trip)
    ninh = ninh_note(low)
    if ninh:
        parts.append(ninh)
    for t in reversed(texts):  # chặng giữa (Sài Gòn - Cam Ranh VIP...) => tuyến chính trên hệ thống
        main, midway = vexere.main_route(t, bool(vexere._VIP_WORD.search(low)))
        if main:
            if midway:
                parts.append(f"chặng khách đi thuộc TUYẾN CHÍNH \"{main}\" (trên hệ thống chỉ có tuyến chính: dùng đúng tên "
                             "này khi gọi check_seats/hold_seats/check_trips_on_date; GIÁ NIÊM YẾT như tuyến chính, đi đâu cũng 1 giá)")
            break
    else:
        main = ""
    far = set()
    if main:  # địa danh ở đầu bên kia là NƠI ĐẾN, không phải khu vực đón
        far = set(vexere._SIDE["Nha Trang"]) if not main.startswith("Nha Trang") else \
            set(vexere._SIDE["Sài Gòn"] + vexere._SIDE["Vũng Tàu"])
    areas = [a for a in _AREAS if a not in far and re.search(r"(?<!\w)" + a + r"(?!\w)", low)]
    if areas:
        parts.append("nơi đi/khu vực đón: " + ", ".join(dict.fromkeys(areas)))
    dest = [d for d in ("nha trang", "sài gòn", "vũng tàu", "ninh hòa") if re.search(r"(về|tới|đến|ra|vô|vào|đi)\s+" + d, low)]
    if dest:
        parts.append("nơi đến: " + dest[-1])
    if phones:
        parts.append("SĐT " + ", ".join(phones[-2:]))
    if years:
        parts.append("năm sinh " + ", ".join(years[-3:]))
    if seats:
        parts.append("giường " + ", ".join(seats[-6:]))
    gone = [f"{k} {', '.join(dict.fromkeys(v))}" for k, v in dropped.items() if v]
    if gone:
        parts.append("KHÁCH ĐÃ SỬA, BỎ thông tin cũ: " + "; ".join(gone))
    return "; ".join(parts)
