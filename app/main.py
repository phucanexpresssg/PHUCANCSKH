"""Máy chủ webhook: nhận tin từ Facebook và Zalo OA, trả lời bằng trợ lý Phúc An.

Chạy:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import hmac
import json
import logging

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, confirm, payment, receipt
from .agent import Agent, create_agent
from .notify import format_handoff, notify_staff
from .channels import facebook, zalo
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("phucan")

def _startup_report() -> None:
    """In cấu hình đang dùng khi bot khởi động (không in giá trị khóa bí mật)."""
    import os

    def co(v: str) -> str:
        return "CÓ" if v else "CHƯA CÓ"

    key = os.getenv("OPENAI_API_KEY" if config.PROVIDER == "openai" else "ANTHROPIC_API_KEY", "")
    lines = [
        "========== CẤU HÌNH BOT PHÚC AN ==========",
        f"Thư mục bot     : {config.ROOT}",
        f"File .env       : {co((config.ROOT / '.env').exists())}",
        f"AI              : {config.PROVIDER} | khóa API: {co(key)}",
        f"PUBLIC_BASE_URL : {config.PUBLIC_BASE_URL or 'CHƯA CÓ'}",
        f"Mã xác thực Zalo: {config.ZALO_SITE_VERIFICATION or 'CHƯA CÓ'}",
        f"Zalo OA         : APP_ID {co(config.ZALO_APP_ID)}, OA_SECRET {co(config.ZALO_OA_SECRET)}, "
        f"REFRESH_TOKEN {co(config.ZALO_REFRESH_TOKEN)}",
        f"Telegram        : {co(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)}",
        "==========================================",
    ]
    print("\n".join(lines), flush=True)


_startup_report()

app = FastAPI(title="Phuc An CSKH Bot")
app.mount("/static", StaticFiles(directory=str(config.ROOT / "static")), name="static")
store = Store()
_agent: Agent | None = None
zalo_client = zalo.ZaloClient(store)


def get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = create_agent(store)
    return _agent


def _zalo_meta() -> str:
    code = config.ZALO_SITE_VERIFICATION
    if not code:
        return ""
    # Zalo yêu cầu thuộc tính name=; thêm cả property= để chắc chắn công cụ đọc nào cũng nhận.
    return (f'<meta name="zalo-platform-site-verification" content="{code}" />'
            f'<meta property="zalo-platform-site-verification" content="{code}" />')


@app.get("/")
def home():
    """Trang chủ: kiểm tra máy chủ còn chạy + thẻ xác thực tên miền của Zalo (nếu đã cấu hình)."""
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'>{_zalo_meta()}"
        "<title>Phuc An Express</title></head><body>OK</body></html>"
    )


@app.get("/zalo_verifier{code}.html")
def zalo_verifier_file(code: str):
    """File xác thực tên miền của Zalo (cách 'tải tệp HTML lên trang web').

    Ưu tiên phục vụ đúng file tải về từ Zalo nếu đã chép vào thư mục static/;
    nếu không có file, tự tạo nội dung chứa thẻ meta từ ZALO_SITE_VERIFICATION.
    """
    if not code.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(404)
    file = config.ROOT / "static" / f"zalo_verifier{code}.html"
    if file.exists():
        return FileResponse(file, media_type="text/html")
    if not config.ZALO_SITE_VERIFICATION or code != config.ZALO_SITE_VERIFICATION:
        raise HTTPException(404)
    return HTMLResponse(f"<!doctype html><html><head>{_zalo_meta()}</head><body>"
                        f"There Is No Limit To What You Can Accomplish Using Zalo!</body></html>")


# ======================= FACEBOOK =======================
@app.get("/webhook/facebook")
def fb_verify(request: Request):
    p = request.query_params
    if p.get("hub.mode") == "subscribe" and config.FB_VERIFY_TOKEN and hmac.compare_digest(
        p.get("hub.verify_token", ""), config.FB_VERIFY_TOKEN
    ):
        return PlainTextResponse(p.get("hub.challenge", ""))
    raise HTTPException(403, "verify token sai")


@app.post("/webhook/facebook")
async def fb_webhook(request: Request, background: BackgroundTasks,
                     x_hub_signature_256: str | None = Header(default=None)):
    raw = await request.body()
    if not facebook.verify_signature(raw, x_hub_signature_256):
        raise HTTPException(403, "chữ ký sai")
    for ev in facebook.parse_events(await request.json()):
        if ev["type"] == "staff_reply":
            # Nhân viên đã trả lời tay trong hộp thư Page => bot nhường lại.
            store.pause(f"fb:{ev['user_id']}")
        elif store.first_time_seen(ev["event_id"]):
            background.add_task(handle_fb_event, ev)
    return {"ok": True}  # trả 200 ngay, xử lý sau để Facebook không gửi lại


def handle_fb_event(ev: dict) -> None:
    try:
        if ev["type"] == "message":
            conv = f"fb:{ev['user_id']}"
            if ev.get("is_image") and handle_receipt(conv, "FB_INBOX", ev.get("image_url", ""),
                                                     lambda t: facebook.send_message(ev["user_id"], t)):
                return
            answer = get_agent().reply(conv, "FB_INBOX", ev["text"])
            if answer:
                facebook.send_message(ev["user_id"], answer)
            elif ev.get("is_image"):
                notify_image(conv)
        elif ev["type"] == "comment":
            facebook.reply_comment(ev["comment_id"], facebook.safe_public_text())
            # Phần tư vấn chi tiết gửi qua tin nhắn riêng.
            answer = get_agent().reply(
                f"fbc:{ev['comment_id']}", "FB_INBOX",
                f"(Khách bình luận dưới bài viết của Page, em đang nhắn riêng cho khách) {ev['text']}",
            )
            if answer:
                facebook.send_private_reply(ev["comment_id"], answer)
    except Exception:
        log.exception("Lỗi xử lý sự kiện Facebook %s", ev.get("event_id"))


RECEIPT_ACK = "Dạ em đã nhận ảnh chuyển khoản của anh/chị. Bên em kiểm tra và xác nhận vé ngay ạ."


def handle_receipt(conv_key: str, channel: str, image_url: str, send) -> bool:
    """Ảnh là biên lai chuyển khoản => tạo ghi chú MB_..., báo điều hành, trả lời khách. Trả về True nếu đã xử lý."""
    if not image_url:
        return False
    info = receipt.read_receipt(image_url)
    if not info:
        return False
    summary = "Khách gửi ảnh chuyển khoản" + (f" {info['amount']}" if info["amount"] else "") + \
        (f" lúc {info['time']} {info['date']}".rstrip() if info["time"] or info["date"] else "") + \
        ". KIỂM TRA TIỀN ĐÃ VÀO TÀI KHOẢN trước khi xác nhận vé."
    if info["account_check"] == "SAI":
        summary = "⚠️ SAI TÀI KHOẢN NHẬN. " + summary
    data = {"reason_code": "PAYMENT_PROOF", "priority": "URGENT" if info["account_check"] == "SAI" else "HIGH",
            "summary": summary}
    hid = store.add_handoff(conv_key, channel, data, info)
    lines = [format_handoff(hid, conv_key, channel, data)]
    lines.append(info["account_check_text"])
    for label, key in (("Số tiền", "amount"), ("Thời gian GD", "time"), ("Ngày GD", "date"),
                       ("Nội dung CK", "content"), ("Người nhận", "receiver"), ("STK nhận", "receiver_account"),
                       ("NH nhận", "receiver_bank"), ("NH chuyển", "bank")):
        if info.get(key):
            lines.append(f"{label}: {info[key]}")
    if info["note"]:
        lines.append(f"📝 Ghi chú vé: {info['note']}")
    notify_staff("\n".join(lines))
    store.pause(conv_key)
    send(RECEIPT_ACK)
    return True


def notify_image(conv_key: str) -> None:
    """Khách đang được nhân viên xử lý (bot tạm dừng) gửi ảnh => báo ngay, thường là ảnh chuyển khoản."""
    notify_staff(f"🧾 Khách {conv_key} vừa gửi HÌNH ẢNH (có thể là ảnh chuyển khoản). Vui lòng kiểm tra.")


# ======================= ZALO OA =======================
@app.post("/webhook/zalo")
async def zalo_webhook(request: Request, background: BackgroundTasks,
                       x_zevent_signature: str | None = Header(default=None)):
    raw = await request.body()
    if not zalo.verify_signature(raw, x_zevent_signature):
        # Luôn trả 200 để Zalo chấp nhận webhook (Zalo chỉ lưu webhook khi nhận 200),
        # nhưng KHÔNG xử lý yêu cầu sai/thiếu chữ ký.
        log.warning("Bỏ qua yêu cầu Zalo không hợp lệ chữ ký (header=%r, đã có ZALO_OA_SECRET: %s)",
                    x_zevent_signature, bool(config.ZALO_OA_SECRET))
        return {"ok": True, "ignored": True}
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return {"ok": True, "ignored": True}
    for ev in zalo.parse_events(payload):
        if store.first_time_seen(ev["event_id"]):
            background.add_task(handle_zalo_event, ev)
    return {"ok": True}


def handle_zalo_event(ev: dict) -> None:
    try:
        conv = f"zalo:{ev['user_id']}"
        if ev.get("is_image") and handle_receipt(conv, "ZALO_OA", ev.get("image_url", ""),
                                                 lambda t: zalo_client.send_text(ev["user_id"], t)):
            return
        answer = get_agent().reply(conv, "ZALO_OA", ev["text"])
        if answer:
            zalo_client.send_text(ev["user_id"], answer)
        elif ev.get("is_image"):
            notify_image(conv)
    except Exception:
        log.exception("Lỗi xử lý sự kiện Zalo %s", ev.get("event_id"))


# ======================= QUẢN TRỊ =======================
def _check_admin(token: str | None) -> None:
    if not (config.ADMIN_TOKEN and token and hmac.compare_digest(token, config.ADMIN_TOKEN)):
        raise HTTPException(401, "sai mật khẩu quản trị")


@app.get("/admin")
def admin_page():
    """Trang điều hành (mật khẩu nhập trên trang, mọi thao tác đều kiểm tra ADMIN_TOKEN)."""
    return FileResponse(config.ROOT / "static" / "admin.html")


@app.get("/admin/handoffs")
def admin_handoffs(all: bool = False, x_admin_token: str | None = Header(default=None)):
    """Danh sách hội thoại đang chờ nhân viên xử lý."""
    _check_admin(x_admin_token)
    return store.list_handoffs(include_resolved=all)


@app.post("/admin/resume/{conv_key}")
def admin_resume(conv_key: str, x_admin_token: str | None = Header(default=None)):
    """Nhân viên xử lý xong => bật lại bot cho khách này."""
    _check_admin(x_admin_token)
    store.resume(conv_key)
    return {"ok": True, "conv_key": conv_key}


@app.post("/admin/pause/{conv_key}")
def admin_pause(conv_key: str, hours: float = 12, x_admin_token: str | None = Header(default=None)):
    """Tắt bot với một khách (ví dụ nhân viên muốn tự chat trên Zalo OA)."""
    _check_admin(x_admin_token)
    store.pause(conv_key, hours)
    return {"ok": True, "conv_key": conv_key, "hours": hours}


class PaymentRequest(BaseModel):
    amount: int  # số tiền khách cần chuyển, ví dụ 660000


@app.post("/admin/send-payment/{conv_key}")
def admin_send_payment(conv_key: str, req: PaymentRequest, x_admin_token: str | None = Header(default=None)):
    """Điều hành đã xác nhận vé => gửi khách ảnh tài khoản + tin mời thanh toán."""
    _check_admin(x_admin_token)
    if req.amount <= 0:
        raise HTTPException(400, "số tiền không hợp lệ")
    if not config.PUBLIC_BASE_URL:
        raise HTTPException(500, "chưa cấu hình PUBLIC_BASE_URL")
    channel, _, user_id = conv_key.partition(":")
    text = payment.build_message(req.amount)
    if channel == "fb":
        facebook.send_image(user_id, payment.image_url())
        facebook.send_message(user_id, text)
    elif channel == "zalo":
        zalo_client.send_image(user_id, payment.image_url())
        zalo_client.send_text(user_id, text)
    else:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook Inbox (fb:...) hoặc Zalo OA (zalo:...)")
    return {"ok": True, "conv_key": conv_key, "amount": req.amount}


class ConfirmPaidRequest(BaseModel):
    tickets: int = 1  # số vé trong đơn: 1–3 dùng mẫu thường, từ 4 dùng mẫu vé đoàn
    no_change: bool = False  # vé không hỗ trợ đổi/hủy (ví dụ vé khuyến mãi)
    transaction_time: str = ""  # giờ và ngày giao dịch trên ảnh chuyển khoản, ví dụ "09:35 30/11/2026"


@app.post("/admin/confirm-paid/{conv_key}")
def admin_confirm_paid(conv_key: str, req: ConfirmPaidRequest, x_admin_token: str | None = Header(default=None)):
    """Điều hành đã kiểm tra chuyển khoản => gửi khách tin "thanh toán thành công" kèm chính sách vé."""
    _check_admin(x_admin_token)
    if req.tickets < 1:
        raise HTTPException(400, "số vé không hợp lệ")
    channel, _, user_id = conv_key.partition(":")
    text = confirm.pick_template(req.tickets, req.no_change)
    if channel == "fb":
        facebook.send_message(user_id, text)
    elif channel == "zalo":
        zalo_client.send_text(user_id, text)
    else:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook Inbox (fb:...) hoặc Zalo OA (zalo:...)")
    result = {"ok": True, "conv_key": conv_key}
    if req.transaction_time:
        result["ghi_chu_ve"] = confirm.ticket_note(req.transaction_time)
    return result

