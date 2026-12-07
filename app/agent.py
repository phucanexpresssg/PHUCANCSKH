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

from . import config, kb, payment, seatmap, vexere
from .notify import format_handoff, notify_staff
from .prompt import SYSTEM_PROMPT
from .store import Store

log = logging.getLogger("phucan.agent")

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
MAX_TOOL_ROUNDS = 6
SHORTEN_PROMPT = (
    "Bạn rút gọn tin nhắn của nhân viên CSKH nhà xe gửi khách qua Zalo/Messenger. "
    "Viết lại NGẮN GỌN, tối đa 2 câu (khoảng 40 chữ), mở đầu bằng \"Dạ\", xưng em gọi anh/chị. "
    "Giữ đúng ý chính và mọi con số, giờ, giá, địa chỉ, SĐT quan trọng; giữ tối đa 1 câu hỏi. "
    "Bỏ phần chào hỏi, giải thích, lặp ý, liệt kê không cần thiết. Không thêm thông tin mới. "
    "Giữ cách trình bày: mỗi thông tin 1 dòng gạch đầu dòng, dòng trống giữa các phần, câu hỏi ở dòng cuối. "
    "Chỉ trả về tin nhắn đã rút gọn, không markdown."
)
# Các lý do chuyển giao mà bot vẫn tiếp tục trò chuyện với khách (không tạm dừng)
NO_PAUSE_REASONS = {"INVOICE_REQUEST", "INVOICE_FOLLOWUP", "TET_CALLBACK"}
# Các model có hỗ trợ chuyển model dự phòng phía máy chủ khi bị từ chối
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-2", "claude-fable-5-1"}

MSG_SYSTEM_ERROR = (
    "Dạ hệ thống bên em đang bận một chút. Em đã chuyển thông tin cho nhân viên điều hành, "
    "anh/chị vui lòng chờ trong giây lát sẽ có người hỗ trợ ạ."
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
                    "description": "1-3 câu: khách cần gì (tuyến, ngày, số vé, điểm đón...), đã trả lời gì, vì sao chuyển.",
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
        "Chỉ gọi 1 lần, khi khách đã chọn giường từ sơ đồ check_seats VÀ đã có họ tên, SĐT, điểm đón. "
        "Gọi TRƯỚC submit_booking_request."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "route": CHECK_SEATS_TOOL["input_schema"]["properties"]["route"],
            "travel_date": {"type": "string", "description": "Ngày đi DD/MM/YYYY (đúng ngày đã tra check_seats)."},
            "departure_time": {"type": "string", "description": "Giờ xuất bến HH:MM (đúng giờ đã tra check_seats)."},
            "seats": {"type": "array", "items": {"type": "string"}, "description": "Mã giường khách chọn, ví dụ [\"A7\", \"B5\"]."},
            "customer_name": {"type": "string"},
            "customer_phone": {"type": "string"},
            "birth_year": {"type": "string"},
            "pickup_point": {"type": "string", "description": "Điểm đón trong danh sách."},
            "ticket_price": {"type": "string", "description": "Giá vé theo tài liệu, ví dụ \"330.000đ/giường x 2 = 660.000đ\" "
                                                             "(xe thường 330.000đ/giường; VIP 450.000đ/phòng 1 người, 700.000đ/phòng 2 người)."},
        },
        "required": ["route", "travel_date", "departure_time", "seats", "customer_name", "customer_phone",
                     "birth_year", "pickup_point", "ticket_price"],
        "additionalProperties": False,
    },
    "strict": True,
}
SEND_PAYMENT_TOOL = {
    "name": "send_payment_info",
    "description": (
        "GỬI KHÁCH THÔNG TIN CHUYỂN KHOẢN (ảnh tài khoản nhà xe + số tiền + nội dung CK). Hệ thống tự gửi, em KHÔNG "
        "tự viết số tài khoản. CHỈ gọi khi: em đã giữ chỗ (hold_seats HELD), đã gửi khách thông tin vé, và khách "
        "vừa XÁC NHẬN thông tin vé đúng (ví dụ \"đúng rồi\", \"ok em\", \"chính xác\"). Khách muốn sửa thông tin thì KHÔNG gọi."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "amount": {"type": "integer", "description": "TỔNG tiền khách cần chuyển (VND) = giá vé theo tài liệu × số "
                                                       "giường đã giữ, ví dụ 2 giường xe thường 330000 => 660000."},
            "price_note": {"type": "string", "description": "Cách tính ngắn gọn, ví dụ \"2 x 330.000đ (xe thường)\"."},
        },
        "required": ["amount", "price_note"],
        "additionalProperties": False,
    },
    "strict": True,
}
if vexere.enabled():
    TOOLS.append(CHECK_SEATS_TOOL)
if vexere.auto_hold_enabled():
    TOOLS.append(HOLD_SEATS_TOOL)
    TOOLS.append(SEND_PAYMENT_TOOL)

PAY_WAIT_SECONDS = 24 * 3600  # khách xác nhận thông tin vé trong vòng 1 ngày thì bot tự gửi chuyển khoản
MIN_SEAT_PRICE, MAX_SEAT_PRICE = 150_000, 1_000_000


class _Refused(Exception):
    """Không ra được câu trả lời: Claude từ chối, hoặc gọi công cụ quá nhiều vòng."""


class Agent:
    """Trợ lý chạy bằng Claude API (mặc định)."""

    API_ERRORS: tuple = (anthropic.APIError,)
    HISTORY_PREFIX = ""  # lịch sử hội thoại của mỗi nhà cung cấp AI lưu riêng (định dạng khác nhau)

    def __init__(self, store: Store, client=None):
        self.store = store
        self.client = client or anthropic.Anthropic()
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self.pending_images: dict[str, list[str]] = defaultdict(list)
        self._holds: dict[str, dict] = {}
        self._no_pause: set[str] = set()  # khách vừa được giữ chỗ: bot chờ khách xác nhận để gửi chuyển khoản
        self._payment_text: dict[str, str] = {}

    def _history_key(self, conv_key: str) -> str:
        return self.HISTORY_PREFIX + conv_key

    # ------------------------------------------------------------------
    def reply(self, conv_key: str, channel: str, text: str) -> str | None:
        """Trả về câu trả lời cho khách, hoặc None nếu bot đang tạm dừng với khách này."""
        with self._locks[conv_key]:  # mỗi khách xử lý tuần tự, tránh ghi đè lịch sử
            tet_tracked = self.track_tet(conv_key, channel, text)
            self._no_pause.discard(conv_key)
            if self.store.is_paused(conv_key):
                return None
            messages = self.store.load_messages(self._history_key(conv_key))
            today = dt.datetime.now(VN_TZ).strftime("%Y-%m-%d")
            messages.append({"role": "user", "content": f"[Kênh: {channel} | Hôm nay: {today}]\n{text}"})
            handed_off = False
            handoffs_before = self.store.count_handoffs(conv_key)
            try:
                answer, handed_off = self._run(conv_key, channel, messages)
                self._flush_hold(conv_key)
            except (*self.API_ERRORS, _Refused) as e:
                # Không lưu lượt dở dang vào lịch sử; chuyển người thật và tạm dừng bot với khách này.
                log.exception("Không trả lời được: %r", e)
                self._handoff(conv_key, channel, {
                    "reason_code": "API_ERROR",
                    "priority": "HIGH",
                    "summary": f"Bot không trả lời được. Tin nhắn cuối của khách: {text[:300]}",
                })
                self.store.pause(conv_key)
                return MSG_SYSTEM_ERROR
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
            self.store.save_messages(self._history_key(conv_key), messages)
            if handed_off:
                self.store.pause(conv_key)
            elif promises_staff(answer) and not tet_tracked and self.store.count_handoffs(conv_key) == handoffs_before:
                # Bot nói sẽ báo điều hành nhưng không gửi yêu cầu => tự tạo để nhân viên không bỏ sót.
                log.warning("Bot hứa báo điều hành nhưng chưa gửi yêu cầu, tự tạo yêu cầu cho %s", conv_key)
                self._handoff(conv_key, channel, {
                    "reason_code": "BOT_PROMISED",
                    "priority": "NORMAL",
                    "summary": f"Khách: {text[:250]} | Bot đã trả lời: {answer[:250]}",
                })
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
        if name == "submit_booking_request":
            # bot đã giữ chỗ => chưa dừng, chờ khách xác nhận thông tin vé để gửi chuyển khoản
            return conv_key not in self._no_pause
        return name == "handoff_to_human" and args.get("reason_code") not in NO_PAUSE_REASONS

    def _execute(self, conv_key: str, channel: str, name: str, args: dict) -> tuple[str, bool]:
        try:
            if name == "submit_booking_request":
                hold = self._holds.pop(conv_key, None)
                details = dict(args)
                if hold:
                    details["vexere_hold"] = hold["text"]
                    details["vexere"] = hold["target"]
                    if not details.get("estimated_price"):
                        details["estimated_price"] = hold["args"].get("ticket_price", "")
                hid = self._handoff(conv_key, channel, {
                    "reason_code": "SEAT_HOLD" if hold else "BOOKING_REQUEST",
                    "priority": "HIGH" if hold else "NORMAL",
                    "customer_phone": args.get("customer_phone", ""),
                    "summary": (f"🎫 {hold['text']}. " if hold else "") + booking_summary(args),
                }, details=details)
                if hold:
                    self._await_payment(conv_key, hid, hold)
                    return (f"OK: đã gửi phiếu #{hid} lên trang điều hành. Giờ GỬI KHÁCH THÔNG TIN VÉ đúng mẫu ở kết quả "
                            "hold_seats, dòng cuối hỏi khách kiểm tra lại. Khi khách xác nhận đúng thì gọi "
                            "send_payment_info."), False
                return (
                    f"OK: đã gửi phiếu đặt vé #{hid} cho điều hành. Báo khách: điều hành sẽ kiểm tra giường trống, "
                    "xác nhận chỗ và gửi thông tin thanh toán; vé CHƯA được xác nhận cho tới lúc đó."
                ), False
            if name == "check_seats":
                return self._check_seats(conv_key, args), False
            if name == "hold_seats":
                return self._hold_seats(conv_key, channel, args), False
            if name == "send_payment_info":
                return self._send_payment(conv_key, args), False
            if name == "query_knowledge_base":
                return kb.query(args["category"], args["question"]), False
            if name == "handoff_to_human":
                hid = self._handoff(conv_key, channel, args)
                if args.get("reason_code") in NO_PAUSE_REASONS:
                    return f"OK: đã gửi yêu cầu #{hid} cho bộ phận xử lý. Em vẫn tiếp tục hỗ trợ khách.", False
                return f"OK: đã tạo yêu cầu #{hid}, nhân viên điều hành sẽ liên hệ khách.", False
            return f"KB_ERROR: công cụ '{name}' không tồn tại.", True
        except Exception as e:  # lỗi công cụ không được làm sập cuộc trò chuyện
            log.exception("Lỗi công cụ %s", name)
            return f"KB_ERROR: {e}", True

    def _check_seats(self, conv_key: str, args: dict) -> str:
        text, seats = vexere.check_seats(args["route"], args["travel_date"], args["departure_time"])
        if not seats:
            return text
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
        key = f"vexere_hold:{conv_key}"
        last = float(self.store.get_kv(key) or 0)
        if time.time() - last < 2 * 3600:  # chống giữ chỗ lặp/tràn từ 1 khách
            return ("NOT_HELD: khách này vừa được giữ chỗ trong 2 giờ qua; KHÔNG giữ thêm. "
                    "Gửi phiếu submit_booking_request, ghi rõ giường khách muốn để điều hành xử lý.")
        held, errors = vexere.hold_seats(
            args["route"], args["travel_date"], args["departure_time"], args["seats"], args["customer_name"],
            args["customer_phone"], args.get("birth_year", ""), args.get("pickup_point", ""), channel,
            args.get("ticket_price", ""))
        warn = [e for e in errors if "INFO_MISSING" in e]  # giữ được giường nhưng vé thiếu tên/SĐT
        errors = [e for e in errors if e not in warn]
        if held:
            self.store.set_kv(key, str(time.time()))
            # ghi vào phiếu đặt vé trên trang điều hành (submit_booking_request trong cùng lượt sẽ nhận kết quả này)
            self._holds[conv_key] = {
                "text": f"ĐÃ GIỮ {', '.join(held)} – {args['route']} {args['departure_time']} {args['travel_date']} "
                        + (f"– Giá: {args['ticket_price']} " if args.get("ticket_price") else "") + "(chưa thanh toán)" + (f" | ⚠️ KHÔNG giữ được: {'; '.join(errors)}" if errors else "")
                        + (f" | ⚠️ VÉ CHƯA CÓ THÔNG TIN KHÁCH, nhân viên điền tay: {'; '.join(warn)}" if warn else ""),
                "args": args, "channel": channel,
                "target": {"route": args["route"], "date": args["travel_date"], "hour": args["departure_time"],
                           "seats": held}}
        if held and not errors:
            return (f"HELD: đã giữ giường {', '.join(held)} trên hệ thống. Gọi submit_booking_request (rooms ghi "
                    f"\"ĐÃ GIỮ: {', '.join(held)}\"), rồi GỬI KHÁCH THÔNG TIN VÉ đúng mẫu (mỗi dòng 1 ý, có dòng trống):\n"
                    "Dạ em đã giữ chỗ cho anh/chị ạ.\n\n- Tuyến: <đi> → <đến>\n- Ngày đi: <dd/mm/yyyy>, chuyến <giờ>\n"
                    f"- Giường: {', '.join(held)}\n- Điểm đón: <điểm đón>\n- Hành khách: <HỌ TÊN> – <SĐT>\n"
                    "- Giá vé: <giá theo tài liệu> (chưa thanh toán)\n\nAnh/chị kiểm tra lại giúp em, đúng thông tin thì em gửi thông tin chuyển khoản ạ.\n"
                    "Khách xác nhận đúng thì gọi send_payment_info.\n"
                    "KHÔNG nói vé đã xác nhận/đã thanh toán.")
        if held:
            return (f"PARTIAL: giữ được {', '.join(held)}, KHÔNG giữ được: {'; '.join(errors)}. Gọi submit_booking_request "
                    "ghi rõ cả 2 phần, nói khách giường đã giữ và điều hành sẽ xử lý giường còn lại.")
        taken = [e for e in errors if "SEAT_TAKEN" in e]
        if taken:
            return (f"NOT_HELD: {'; '.join(errors)}. Xin lỗi khách ngắn gọn, gọi lại check_seats để gửi sơ đồ mới "
                    "và mời khách chọn giường khác.")
        return (f"NOT_HELD: không giữ được ({'; '.join(errors)}). Vẫn gọi submit_booking_request ghi giường khách muốn; "
                "nói khách điều hành sẽ kiểm tra và giữ chỗ.")

    def _flush_hold(self, conv_key: str) -> None:
        """Bot giữ chỗ nhưng không gửi phiếu => vẫn tạo phiếu trên trang điều hành để nhân viên thu tiền."""
        hold = self._holds.pop(conv_key, None)
        if not hold:
            return
        a = hold["args"]
        details = {"customer_name": a["customer_name"], "birth_year": a.get("birth_year", ""),
                   "customer_phone": a["customer_phone"], "route": a["route"], "travel_date": a["travel_date"],
                   "departure_time": a["departure_time"], "pickup_point": a.get("pickup_point", ""),
                   "rooms": ", ".join(a["seats"]), "vexere_hold": hold["text"], "vexere": hold["target"],
                   "estimated_price": a.get("ticket_price", "")}
        hid = self._handoff(conv_key, hold["channel"], {
            "reason_code": "SEAT_HOLD", "priority": "HIGH", "customer_phone": a["customer_phone"],
            "summary": f"🎫 {hold['text']}. Bot chờ khách xác nhận thông tin vé rồi tự gửi chuyển khoản."},
            details=details)
        self._await_payment(conv_key, hid, hold)

    def _await_payment(self, conv_key: str, hid: int, hold: dict) -> None:
        """Ghi nhớ: khách đã được giữ chỗ, chờ khách xác nhận thông tin vé để gửi thông tin chuyển khoản."""
        self._no_pause.add(conv_key)
        self.store.set_kv(f"await_pay:{conv_key}", json.dumps(
            {"hid": hid, "seats": hold["target"]["seats"], "ts": time.time()}, ensure_ascii=False))

    def _send_payment(self, conv_key: str, args: dict) -> str:
        key = f"await_pay:{conv_key}"
        try:
            wait = json.loads(self.store.get_kv(key) or "null")
        except ValueError:
            wait = None
        if not wait or time.time() - wait.get("ts", 0) > PAY_WAIT_SECONDS:
            return ("NOT_SENT: khách chưa được giữ chỗ (hoặc đã quá 1 ngày). KHÔNG gửi số tài khoản; "
                    "nói khách điều hành sẽ gửi thông tin thanh toán.")
        seats = max(1, len(wait.get("seats") or []))
        amount = int(args.get("amount") or 0)
        url = payment.image_path()
        if amount % 1000 or not MIN_SEAT_PRICE * seats <= amount <= MAX_SEAT_PRICE * seats * 2 or not url:
            log.warning("Không tự gửi chuyển khoản cho %s: số tiền %s, ảnh %r", conv_key, amount, url)
            return ("NOT_SENT: số tiền không hợp lệ hoặc chưa cấu hình ảnh tài khoản. Gọi handoff_to_human "
                    "(BOOKING_REQUEST) để điều hành gửi thanh toán; nói khách điều hành sẽ gửi ngay.")
        self.pending_images[conv_key].append(url)
        self._payment_text[conv_key] = payment.build_message(amount)
        self.store.set_kv(key, "")
        old = self.store.get_handoff(wait["hid"])
        note = f"💳 Bot đã gửi khách thông tin chuyển khoản {payment.format_vnd(amount)} ({args.get('price_note', '')}) – chờ ảnh CK."
        if old:
            self.store.update_handoff(wait["hid"], f"{old['summary']} | {note}"[:1500])
        notify_staff(f"#{wait['hid']} {conv_key}: {note}")
        return ("SENT: hệ thống ĐÃ TỰ GỬI khách ảnh tài khoản và tin hướng dẫn chuyển khoản. "
                "Em không cần viết gì thêm (không lặp lại số tài khoản/số tiền).")

    def pop_images(self, conv_key: str) -> list[str]:
        """Ảnh cần gửi khách trước câu trả lời (sơ đồ giường)."""
        return self.pending_images.pop(conv_key, [])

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
