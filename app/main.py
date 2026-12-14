"""Máy chủ webhook: nhận tin từ Facebook và Zalo OA, trả lời bằng trợ lý Phúc An.

Chạy:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""

import hmac
import json
import re
import time
import threading
import logging

from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import booking_flow, config, confirm, customer_history, customer_images, followup, payment, receipt, seatmap, vexere
from . import lessons, privacy
from .agent import Agent, booking_summary, create_agent, payment_fallback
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
        f"Facebook        : {len(config.FB_PAGES)} Page, APP_SECRET {co(config.FB_APP_SECRET)}, "
        f"VERIFY_TOKEN {co(config.FB_VERIFY_TOKEN)}",
        f"Telegram        : {co(config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID)}",
        f"Vexere          : tra giường {'BẬT' if vexere.enabled() else 'TẮT (VEXERE_ENABLED=1 để bật)'}, "
        f"tự giữ chỗ {'BẬT' if vexere.auto_hold_enabled() else 'TẮT (VEXERE_AUTO_HOLD=1 để bật)'}",
        f"Bản code       : {config.VERSION}",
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


PRIVACY_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Chính sách quyền riêng tư - Phúc An Express</title>
<style>body{font:16px/1.6 system-ui,sans-serif;max-width:760px;margin:0 auto;padding:24px 16px;color:#1b2333}
h1{font-size:24px}h2{font-size:18px;margin-top:24px}</style></head><body>
<h1>Chính sách quyền riêng tư – Phúc An Express</h1>
<p>Trợ lý tự động của nhà xe Phúc An Express trả lời tin nhắn và bình luận của khách hàng trên Facebook và Zalo
để tư vấn vé xe, điểm đón, gửi hàng và hỗ trợ đặt vé.</p>
<h2>Thông tin chúng tôi thu thập</h2>
<p>Nội dung tin nhắn/bình luận khách gửi, mã định danh tài khoản do Facebook/Zalo cung cấp, và thông tin khách tự
cung cấp khi đặt vé (họ tên, năm sinh, số điện thoại, chuyến đi, điểm đón), ảnh chụp chuyển khoản nếu khách gửi.</p>
<h2>Mục đích sử dụng</h2>
<p>Chỉ dùng để trả lời khách, đặt vé, xác nhận thanh toán, xuất hóa đơn và chăm sóc khách hàng. Nội dung hội thoại
được xử lý bởi dịch vụ AI để soạn câu trả lời. Chúng tôi không bán thông tin khách hàng cho bên thứ ba.</p>
<h2>Lưu trữ</h2>
<p>Lịch sử hội thoại được lưu trên máy chủ của nhà xe để phục vụ khách và được xóa khi không còn cần thiết.</p>
<h2>Yêu cầu xóa dữ liệu</h2>
<p>Khách hàng có thể yêu cầu xóa dữ liệu của mình bằng cách nhắn tin cho Fanpage/Zalo OA Phúc An Express hoặc gọi
hotline 1900 066 806. Chúng tôi sẽ xóa trong vòng 30 ngày.</p>
<h2>Liên hệ</h2>
<p>Phúc An Express – Hotline 1900 066 806 – VP: 171 Nguyễn Cư Trinh, P. Cầu Ông Lãnh, TP. Hồ Chí Minh.</p>
</body></html>"""


@app.get("/chinh-sach-bao-mat")
@app.get("/privacy")
def privacy_policy():
    """Trang chính sách quyền riêng tư (Facebook yêu cầu khi bật ứng dụng ở chế độ Live)."""
    page = config.ROOT / "static" / "chinh-sach-bao-mat.html"
    return FileResponse(page) if page.exists() else HTMLResponse(PRIVACY_HTML)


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
            store.pause(f"fb:{ev['user_id']}", config.STAFF_REPLY_PAUSE_HOURS)
            _learn(f"fb:{ev['user_id']}", ev.get("text", ""))
        elif ev["type"] == "reaction":  # khách thả cảm xúc vào tin (thông tin vé) => coi như xác nhận
            if ev.get("page_id"):
                store.set_kv(f"fbpage:{ev['user_id']}", ev["page_id"])
            background.add_task(deliver_payment, f"fb:{ev['user_id']}", "khách thả cảm xúc")
        elif store.first_time_seen(ev["event_id"]):
            background.add_task(handle_fb_event, ev)
    return {"ok": True}  # trả 200 ngay, xử lý sau để Facebook không gửi lại


def handle_fb_event(ev: dict) -> None:
    page = ev.get("page_id", "")
    try:
        if ev["type"] == "message":
            conv = f"fb:{ev['user_id']}"
            if page:
                store.set_kv(f"fbpage:{ev['user_id']}", page)  # nhớ khách nhắn vào Page nào
            if ev.get("media") == "audio":
                handle_voice(conv, lambda t: facebook.send_message(ev["user_id"], t, page_id=page))
                return
            if ev.get("is_image"):
                customer_images.remember(store, conv, ev.get("image_urls") or [ev.get("image_url", "")])
            if ev.get("is_image") and handle_receipt(
                    conv, "FB_INBOX", ev.get("image_url", ""),
                    lambda t: facebook.send_message(ev["user_id"], t, page_id=page)):
                return
            if not ev.get("is_image"):
                lessons.record_customer(store, conv, ev["text"])
            text = collect_burst(conv, image_mark(ev.get("image_url", "")) if ev.get("is_image") else ev["text"])
            if text is None:
                return  # đã gộp vào tin sau
            if text == "":
                log.info("Facebook: khách %s chỉ gửi ảnh (không phải biên lai) => bot không trả lời", conv)
                notify_image(conv, ev.get("image_url", ""))
                return
            log.info("Facebook: khách %s nhắn: %s", conv, text[:80])
            answer = reply_fresh(conv, "FB_INBOX", text)
            if answer is SUPERSEDED:
                return
            send_images(conv, lambda url: facebook.send_image(ev["user_id"], url, page_id=page))
            if answer:
                facebook.send_message(ev["user_id"], answer, page_id=page)
                log.info("Facebook: ĐÃ TRẢ LỜI %s", conv)
                send_images(conv, lambda url: facebook.send_image(ev["user_id"], url, page_id=page), after=True)
            else:
                log.info("Facebook: KHÔNG trả lời %s vì khách đang được nhường cho nhân viên "
                         "(vào /admin bấm 'Đã xử lý').", conv)
                if ev.get("is_image"):
                    notify_image(conv, ev.get("image_url", ""))
        elif ev["type"] == "comment":
            facebook.reply_comment(ev["comment_id"], facebook.safe_public_text(), page_id=page)
            # Phần tư vấn chi tiết gửi qua tin nhắn riêng.
            answer = get_agent().reply(
                f"fbc:{ev['comment_id']}", "FB_INBOX",
                f"(Khách bình luận dưới bài viết của Page, em đang nhắn riêng cho khách) {ev['text']}",
            )
            if answer:
                facebook.send_private_reply(ev["comment_id"], answer, page_id=page)
    except Exception:
        log.exception("Lỗi xử lý sự kiện Facebook %s", ev.get("event_id"))


# ---------- gộp tin khách gửi liên tiếp ----------
IMAGE_MARK = "(Khách gửi kèm hình ảnh)"


def image_mark(url: str) -> str:
    """Chữ thay cho ảnh khách gửi: ảnh vé cũ => thông tin trên vé; ảnh khác => IMAGE_MARK."""
    return receipt.ticket_text(url) or IMAGE_MARK
_burst_lock = threading.Lock()
_burst: dict[str, list[str]] = {}
_burst_seq: dict[str, int] = {}


def collect_burst(conv: str, text: str) -> str | None:
    """Khách hay gửi nhiều tin/ảnh liền nhau. Chờ MESSAGE_DEBOUNCE_SECONDS sau tin cuối rồi gộp lại,
    chỉ luồng của tin CUỐI CÙNG trả về nội dung gộp; các luồng khác trả None (không trả lời).
    Nếu cả loạt chỉ toàn ảnh (không phải biên lai) thì trả "" để bot im, nhân viên xem ảnh."""
    with _burst_lock:
        _burst.setdefault(conv, []).append(text)
        seq = _burst_seq.get(conv, 0) + 1
        _burst_seq[conv] = seq
    if config.MESSAGE_DEBOUNCE_SECONDS > 0:
        time.sleep(config.MESSAGE_DEBOUNCE_SECONDS)
    with _burst_lock:
        if _burst_seq.get(conv) != seq:
            return None
        items = _burst.pop(conv, [])
    texts = [t for t in items if t != IMAGE_MARK]
    if not texts:
        return ""
    if len(texts) < len(items):
        texts.append(IMAGE_MARK)
    return "\n".join(texts)


SUPERSEDED = object()


def reply_fresh(conv: str, channel: str, text: str):
    """Bot trả lời; nếu trong lúc bot đang soạn mà khách NHẮN THÊM thì bỏ câu trả lời cũ (khách chưa thấy), trả lại
    lịch sử như trước và gộp tin này vào lượt trả lời tin mới => khách chỉ nhận 1 câu trả lời bám đúng tin cuối.
    Chỉ bỏ khi lượt đó chưa làm gì thật (chưa chuyển nhân viên, chưa giữ chỗ, chưa có ảnh chờ gửi)."""
    agent = get_agent()
    seq = _burst_seq.get(conv)
    hk = agent._history_key(conv)
    snap, h0, hold0 = store.load_messages(hk), store.count_handoffs(conv), agent._holds.get(conv)
    answer = agent.reply(conv, channel, text)
    newer = _burst_seq.get(conv) != seq
    acted = (store.count_handoffs(conv) != h0 or agent._holds.get(conv) is not hold0
             or agent.pending_images.get(conv) or agent.pending_after.get(conv))
    if answer and newer and not acted:
        store.save_messages(hk, snap)
        store.set_kv(f"carry:{conv}", ((store.get_kv(f"carry:{conv}") or "") + text + "\n")[-3000:])
        log.info("Khách %s vừa nhắn thêm => bỏ câu trả lời cũ, trả lời gộp ở tin mới", conv)
        return SUPERSEDED
    return answer


MSG_VOICE = "Dạ máy bên em không có âm thanh, anh/chị vui lòng nhắn tin bằng chữ giúp em nha ạ."


def handle_voice(conv: str, send) -> None:
    """Khách gửi tin thoại/video: bot không nghe được => nhắc khách nhắn chữ (tối đa 1 lần/10 phút, khách đang được
    nhân viên xử lý thì để nhân viên nghe)."""
    if store.is_paused(conv):
        log.info("%s gửi tin thoại/video, khách đang được nhân viên xử lý => bot không nhắc", conv)
        return
    key = f"voice_ack:{conv}"
    if time.time() - float(store.get_kv(key) or 0) < 600:
        return
    store.set_kv(key, str(time.time()))
    send(MSG_VOICE)
    log.info("%s gửi tin thoại/video => đã nhắc khách nhắn bằng chữ", conv)


RECEIPT_ACK = "Dạ em đã nhận ảnh chuyển khoản của anh/chị. Bên em kiểm tra và xác nhận vé ngay ạ."
IMAGE_ACK = "Dạ em đã nhận ảnh, nhân viên bên em kiểm tra ngay ạ."


def handle_receipt(conv_key: str, channel: str, image_url: str, send) -> bool:
    """Ảnh là biên lai chuyển khoản => tạo ghi chú MB_..., báo điều hành, trả lời khách. Trả về True nếu đã xử lý."""
    if not image_url:
        return False
    info = receipt.read_receipt(image_url)
    if not info:
        return False
    booking = booking_flow.finish(store, conv_key)  # vé bot đã đặt cho khách (nếu có)
    if info.get("unreadable"):
        # Không đọc được ảnh (lỗi tải/AI): có thể là chuyển khoản => an toàn nhất là dừng bot, nhờ nhân viên xem.
        data = {"reason_code": "PAYMENT_PROOF", "priority": "HIGH",
                "summary": _ticket_line(booking) + "Khách gửi ẢNH nhưng bot không đọc được (có thể là ảnh chuyển khoản). "
                           "Nhân viên mở Zalo/Facebook xem ảnh."}
        img = customer_images.keep(image_url)
        hid = store.add_handoff(conv_key, channel, data,
                                {**_ticket_details(booking), **({"images": [img]} if img else {})} or None)
        notify_staff(format_handoff(hid, conv_key, channel, data))
        store.pause(conv_key)
        send(IMAGE_ACK)
        return True
    summary = "Khách gửi ảnh chuyển khoản" + (f" {info['amount']}" if info["amount"] else "") + \
        (f" lúc {info['time']} {info['date']}".rstrip() if info["time"] or info["date"] else "") + \
        ". KIỂM TRA TIỀN ĐÃ VÀO TÀI KHOẢN trước khi xác nhận vé."
    want = (booking or {}).get("amount") or _expected_amount(conv_key)
    got = parse_vnd(info.get("amount", ""))
    problems = []
    if info["account_check"] == "SAI":
        problems.append("SAI TÀI KHOẢN NHẬN (" + info["account_check_text"].split(":", 1)[-1].split(".")[0].strip() + ")")
    if want and got and got != want:
        problems.append(f"SỐ TIỀN CK {payment.format_vnd(got)} KHÁC GIÁ VÉ {payment.format_vnd(want)}")
    if problems:
        summary = "🚨 CHUYỂN KHOẢN KHÔNG KHỚP: " + "; ".join(problems) + ". " + summary
    else:
        if info["account_check"] == "KHONG_RO":
            summary = "❔ Ảnh không rõ tài khoản nhận, kiểm tra tay. " + summary
        if not got:
            summary = "❔ Không đọc được số tiền trên ảnh. " + summary
        elif not want:
            summary = "❔ Chưa có giá vé để so số tiền. " + summary
    summary = _ticket_line(booking) + summary
    data = {"reason_code": "PAYMENT_PROOF", "priority": "URGENT" if problems else "HIGH", "summary": summary}
    info = {**info, "mismatch": "; ".join(problems), "expected_amount": payment.format_vnd(want) if want else ""}
    img = customer_images.keep(image_url)
    if img:
        info["images"] = [img]
    hid = store.add_handoff(conv_key, channel, data, {**_ticket_details(booking), **info})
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


def parse_vnd(text: str) -> int:
    """'330.000đ', '+330,000 VND', '330.000,00' -> 330000. Không đọc được -> 0."""
    t = re.sub(r"[.,]00\s*(đ|vnd|VND)?\s*$", "", (text or "").strip())  # bỏ phần lẻ ,00
    digits = re.sub(r"\D", "", t)
    return int(digits) if digits else 0


def _expected_amount(conv_key: str) -> int:
    """Giá vé của phiếu đặt vé gần nhất của khách (khi vé không do bot tự đặt, hoặc đơn bot đã hết hạn theo dõi)."""
    card = _booking_card(conv_key)
    if not card or time.time() - card["created_at"] > 3 * 86400:
        return 0
    d = card.get("details") or {}
    for k in ("total_amount", "estimated_price", "ticket_price"):
        m = re.search(r"\d{1,3}(?:[.,]\d{3})+|\d{5,}", str(d.get(k) or ""))
        if m:
            n = parse_vnd(m.group(0))
            if k == "ticket_price":
                n *= max(1, len((vexere.ticket_target(d) or {}).get("seats") or []))
            return n
    return 0


def _ticket_details(booking: dict | None) -> dict:
    return dict((booking or {}).get("details") or {})


def _ticket_line(booking: dict | None) -> str:
    """Dòng đầu phiếu chuyển khoản: vé bot đã đặt + giá vé."""
    d = _ticket_details(booking)
    if not d:
        return ""
    seats = ", ".join((d.get("vexere") or {}).get("seats") or []) or d.get("rooms", "")
    price = d.get("estimated_price") or "chưa rõ"
    return f"🎫 Vé bot đã đặt: giường {seats} – {booking_summary(d)} – GIÁ VÉ {price}. "


def _send_to(conv_key: str):
    """Hàm gửi (ảnh, chữ) cho khách theo kênh."""
    channel, _, user_id = conv_key.partition(":")
    if channel == "fb":
        page = store.get_kv(f"fbpage:{user_id}") or ""
        return (lambda u: facebook.send_image(user_id, u, page_id=page),
                lambda t: facebook.send_message(user_id, t, page_id=page))
    if channel == "zalo":
        return (lambda u: zalo_client.send_image(user_id, u), lambda t: zalo_client.send_text(user_id, t))
    return None


def deliver_payment(conv_key: str, why: str) -> bool:
    """Gửi khách thông tin chuyển khoản cho vé bot đã đặt (khi khách thả cảm xúc / im 5 phút). Mỗi vé 1 lần."""
    if store.is_paused(conv_key):
        return False  # nhân viên đang xử lý khách này
    b = booking_flow.claim_payment(store, conv_key)
    if not b:
        return False
    senders = _send_to(conv_key)
    img = payment.image_path()
    if not (b["amount"] and img and senders):
        payment_fallback(get_agent(), conv_key, b)
        return False
    send_img, send_txt = senders
    text = payment.build_message(b["amount"])
    try:
        send_img(img)
    except Exception:
        log.exception("Không gửi được ảnh tài khoản cho %s", conv_key)
    send_txt(text)
    get_agent().note_sent(conv_key, text)
    followup.touch(store, conv_key, conv_key.split(":", 1)[0])
    log.info("Đã tự gửi thông tin chuyển khoản %s cho %s (%s)", payment.format_vnd(b["amount"]), conv_key, why)
    return True


def _payment_timer() -> None:
    """Khách nhận thông tin vé mà im 5 phút => tự gửi thông tin chuyển khoản."""
    while True:
        time.sleep(20)
        try:
            for conv in booking_flow.due(store):
                deliver_payment(conv, "khách chưa phản hồi 5 phút")
        except Exception:
            log.exception("Lỗi hẹn giờ gửi thanh toán")
        try:
            for conv, _ch, n in (followup.due(store) if config.FOLLOWUP_ENABLED else []):
                send_followup(conv, n)
        except Exception:
            log.exception("Lỗi hẹn giờ nhắc khách")


def send_followup(conv_key: str, n: int) -> bool:
    """Khách im lâu khi chưa đặt xong vé => nhắn nhắc nhẹ (tối đa 2 lần)."""
    followup.mark(store, conv_key, n)
    senders = _send_to(conv_key)
    if not senders:
        followup.stop(store, conv_key)
        return False
    text = get_agent().followup(conv_key, n)
    if not text:
        followup.stop(store, conv_key)
        return False
    try:
        senders[1](text)
    except Exception:
        log.exception("Không gửi được tin nhắc khách %s", conv_key)
        return False
    log.info("Đã nhắc khách %s (lần %d)", conv_key, n)
    return True


threading.Thread(target=_payment_timer, daemon=True, name="payment-timer").start()


def send_images(conv_key: str, send, after: bool = False) -> None:
    """Gửi ảnh bot đã chuẩn bị: sơ đồ giường/tài khoản (trước câu trả lời) hoặc ảnh thông tin vé (after=True,
    sau câu trả lời). Lỗi gửi ảnh không chặn tin chữ."""
    agent = get_agent()
    urls = agent.pop_after_images(conv_key) if after else agent.pop_images(conv_key)
    for url in urls:
        try:
            send(url)
        except Exception:
            log.exception("Không gửi được ảnh %s cho %s", url, conv_key)
    if after and agent.pop_pay_after(conv_key):  # vừa gửi thông tin vé => gửi luôn thông tin chuyển khoản (trừ khách xin trả sau)
        deliver_payment(conv_key, "ngay sau thông tin vé")


@app.get("/seatmap/{name}.png")
def seatmap_image(name: str):
    """Ảnh sơ đồ giường (chỉ mã giường, không có thông tin khách); tên ảnh ngẫu nhiên, tự xóa sau 1 ngày."""
    p = seatmap.path_of(name)
    if not p:
        raise HTTPException(404, "không có ảnh")
    return FileResponse(p, media_type="image/png")


def notify_image(conv_key: str, image_url: str = "") -> None:
    """Khách đang được nhân viên xử lý (bot tạm dừng) gửi ảnh => báo ngay, thường là ảnh chuyển khoản.
    Ghi lên trang điều hành (mục Chuyển khoản), kèm ảnh để nhân viên bấm xem; mỗi khách 1 phiếu chờ."""
    img = customer_images.keep(image_url)
    old = store.pending_handoff(conv_key, "PAYMENT_PROOF")
    if old:
        store.update_handoff(old["id"], (old["summary"] or "") + " | Khách gửi thêm ảnh.")
        try:
            had = (json.loads(old.get("details") or "{}") or {}).get("images") or []
        except (ValueError, AttributeError):
            had = []
        if img and img not in had:
            store.add_handoff_image(old["id"], img)
        return
    channel = "ZALO_OA" if conv_key.startswith("zalo:") else "FB_INBOX"
    data = {"reason_code": "PAYMENT_PROOF", "priority": "HIGH",
            "summary": "Khách gửi HÌNH ẢNH (có thể là ảnh chuyển khoản). Bấm 'Xem ảnh' trên phiếu, "
                       "KIỂM TRA TIỀN ĐÃ VÀO TÀI KHOẢN trước khi xác nhận vé."}
    hid = store.add_handoff(conv_key, channel, data, {"images": [img]} if img else None)
    notify_staff(format_handoff(hid, conv_key, channel, data))


@app.get("/admin/customer-image/{name}")
def admin_customer_image(name: str, x_admin_token: str | None = Header(default=None)):
    """Ảnh khách gửi (chỉ nhân viên đã đăng nhập xem được)."""
    _check_admin(x_admin_token)
    p = customer_images.path_of(name)
    if not p:
        raise HTTPException(404, "ảnh đã bị xóa hoặc không tồn tại")
    return FileResponse(p, media_type=customer_images.mime_of(name), headers={"Cache-Control": "private, max-age=3600"})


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
    events = zalo.parse_events(payload)
    if not events:
        log.info("Zalo: sự kiện '%s' không cần bot trả lời (chỉ trả lời tin khách gửi: chữ, ảnh, file, sticker)",
                 payload.get("event_name"))
    for ev in events:
        if ev["type"] == "oa_sent":
            if ev["text"] and store.is_bot_sent(ev["text"]):
                continue  # tin do bot gửi
            # Nhân viên đã nhắn tay cho khách trong Zalo OA => bot nhường lại khách này.
            store.pause(f"zalo:{ev['user_id']}", config.STAFF_REPLY_PAUSE_HOURS)
            _learn(f"zalo:{ev['user_id']}", ev["text"])
            log.info("Zalo: nhân viên đã nhắn khách zalo:%s => bot tạm dừng với khách này %s giờ",
                     ev["user_id"], config.STAFF_REPLY_PAUSE_HOURS)
            continue
        if ev["type"] == "reaction":  # khách thả cảm xúc vào tin (thông tin vé) => coi như xác nhận
            background.add_task(deliver_payment, f"zalo:{ev['user_id']}", "khách thả cảm xúc")
            continue
        if store.first_time_seen(ev["event_id"]):
            background.add_task(handle_zalo_event, ev)
        else:
            log.info("Zalo: bỏ qua tin trùng %s (Zalo gửi lại)", ev["event_id"])
    return {"ok": True}


def handle_zalo_event(ev: dict) -> None:
    try:
        conv = f"zalo:{ev['user_id']}"
        if ev.get("media") == "audio":
            handle_voice(conv, lambda t: zalo_client.send_text(ev["user_id"], t))
            return
        if ev.get("is_image"):
            customer_images.remember(store, conv, ev.get("image_urls") or [ev.get("image_url", "")])
        if ev.get("is_image") and handle_receipt(conv, "ZALO_OA", ev.get("image_url", ""),
                                                 lambda t: zalo_client.send_text(ev["user_id"], t)):
            return
        if not ev.get("is_image"):
            lessons.record_customer(store, conv, ev["text"])
        text = collect_burst(conv, image_mark(ev.get("image_url", "")) if ev.get("is_image") else ev["text"])
        if text is None:
            return  # đã gộp vào tin sau
        if text == "":
            log.info("Zalo: khách %s chỉ gửi ảnh (không phải biên lai) => bot không trả lời", conv)
            notify_image(conv, ev.get("image_url", ""))
            return
        log.info("Zalo: khách %s nhắn: %s", conv, text[:80])
        answer = reply_fresh(conv, "ZALO_OA", text)
        if answer is SUPERSEDED:
            return
        send_images(conv, lambda url: zalo_client.send_image(ev["user_id"], url))
        if answer:
            zalo_client.send_text(ev["user_id"], answer)
            log.info("Zalo: ĐÃ TRẢ LỜI %s", conv)
            send_images(conv, lambda url: zalo_client.send_image(ev["user_id"], url), after=True)
        else:
            log.info("Zalo: KHÔNG trả lời %s vì khách đang được nhường cho nhân viên. "
                     "Vào /admin bấm 'Đã xử lý' để bot trả lời lại khách này.", conv)
            if ev.get("is_image"):
                notify_image(conv, ev.get("image_url", ""))
    except Exception:
        log.exception("Lỗi xử lý sự kiện Zalo %s", ev.get("event_id"))


def _learn(conv: str, text: str) -> None:
    """Nhân viên nhắn tay cho khách => ghi thành bài học chờ quản lý duyệt."""
    try:
        if lessons.record_staff(store, conv, text):
            log.info("Bot học: đã ghi câu nhân viên trả lời %s (chờ duyệt ở /admin)", conv)
    except Exception:
        log.exception("Không ghi được bài học từ nhân viên")


# ======================= QUẢN TRỊ =======================
def _check_admin(token: str | None) -> None:
    if not (config.ADMIN_TOKEN and token and hmac.compare_digest(token, config.ADMIN_TOKEN)):
        raise HTTPException(401, "sai mật khẩu quản trị")


@app.get("/admin")
def admin_page():
    """Trang điều hành (mật khẩu nhập trên trang, mọi thao tác đều kiểm tra ADMIN_TOKEN)."""
    return FileResponse(config.ROOT / "static" / "admin.html")


@app.get("/admin/status")
def admin_status(x_admin_token: str | None = Header(default=None)):
    """Trạng thái bot cho thanh đầu trang điều hành."""
    _check_admin(x_admin_token)
    try:
        last = json.loads(store.get_kv("vexere_last_hold_error") or "null")
    except Exception:
        last = None
    return {"vexere": vexere.enabled(), "auto_hold": vexere.auto_hold_enabled(), "last_hold_error": last,
            "version": config.VERSION}


@app.get("/admin/handoffs")
def admin_handoffs(all: bool = False, status: str = "", x_admin_token: str | None = Header(default=None)):
    """Danh sách yêu cầu. status=pending (mặc định) | done."""
    _check_admin(x_admin_token)
    out = store.list_handoffs(include_resolved=all, status=status)
    for h in out:
        # mọi ảnh khách gửi từ 2 ngày trước khi có yêu cầu (gửi kèm chữ, gửi nhiều ảnh liền... đều xem được)
        names, links = customer_images.recent(store, h["conv_key"], since=h["created_at"] - 2 * 86400)
        own = ((h.get("details") or {}).get("images") or [])
        h["all_images"] = list(dict.fromkeys([n for n in own if n] + names))
        h["image_links"] = links
    return out


@app.get("/admin/handoffs/count")
def admin_handoffs_count(x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    return {"pending": store.count_pending()}


@app.post("/admin/handoffs/{handoff_id}/done")
def admin_handoff_done(handoff_id: int, x_admin_token: str | None = Header(default=None)):
    """Đánh dấu đã xử lý; nếu khách không còn yêu cầu nào chờ thì bật lại bot cho khách."""
    _check_admin(x_admin_token)
    conv = store.set_handoff_done(handoff_id, True)
    if conv is None:
        raise HTTPException(404, "không tìm thấy yêu cầu")
    resumed = not store.has_pending(conv)
    if resumed:
        store.unpause(conv)
    return {"ok": True, "conv_key": conv, "bot_resumed": resumed}


@app.post("/admin/handoffs/{handoff_id}/reopen")
def admin_handoff_reopen(handoff_id: int, x_admin_token: str | None = Header(default=None)):
    """Hoàn tác: đưa yêu cầu về 'chưa xử lý' (không tự tắt bot)."""
    _check_admin(x_admin_token)
    if store.set_handoff_done(handoff_id, False) is None:
        raise HTTPException(404, "không tìm thấy yêu cầu")
    return {"ok": True}


@app.delete("/admin/handoffs/{handoff_id}")
def admin_handoff_delete(handoff_id: int, x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    if not store.delete_handoff(handoff_id):
        raise HTTPException(404, "không tìm thấy yêu cầu")
    return {"ok": True}


class LessonIn(BaseModel):
    question: str | None = None
    answer: str | None = None
    status: str | None = None


@app.get("/admin/lessons")
def admin_lessons(status: str = "pending", x_admin_token: str | None = Header(default=None)):
    """Bài học từ nhân viên: pending (chờ duyệt) | approved (bot đang dùng) | rejected."""
    _check_admin(x_admin_token)
    return {"items": lessons.list_lessons(store, status), "pending": lessons.count_pending(store)}


@app.post("/admin/lessons")
def admin_lesson_add(req: LessonIn, x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    if not (req.question or "").strip() or not (req.answer or "").strip():
        raise HTTPException(400, "cần nhập câu khách hỏi và câu trả lời")
    return {"ok": True, "id": lessons.add(store, req.question, req.answer)}


@app.post("/admin/lessons/{lesson_id}")
def admin_lesson_update(lesson_id: int, req: LessonIn, x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    try:
        ok = lessons.update(store, lesson_id, req.question, req.answer, req.status)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ok:
        raise HTTPException(404, "không tìm thấy bài học")
    return {"ok": True}


@app.delete("/admin/lessons/{lesson_id}")
def admin_lesson_delete(lesson_id: int, x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    if not lessons.delete(store, lesson_id):
        raise HTTPException(404, "không tìm thấy bài học")
    return {"ok": True}


class EraseIn(BaseModel):
    who: str           # mã khách (zalo:… / fb:…) hoặc SĐT
    confirm: bool = False


@app.post("/admin/erase-customer")
def admin_erase_customer(req: EraseIn, x_admin_token: str | None = Header(default=None)):
    """Khách yêu cầu xóa dữ liệu: confirm=false => chỉ xem trước sẽ xóa gì; confirm=true => xóa hẳn."""
    _check_admin(x_admin_token)
    try:
        info = privacy.erase(store, req.who) if req.confirm else privacy.preview(store, req.who)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "erased": req.confirm, **info}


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
    if not payment.image_path():
        raise HTTPException(500, "thiếu file static/thong_tin_chuyen_khoan.jpg")
    channel, _, user_id = conv_key.partition(":")
    text = payment.build_message(req.amount)
    if channel == "fb":
        page = store.get_kv(f"fbpage:{user_id}") or ""
        facebook.send_image(user_id, payment.image_path(), page_id=page)
        facebook.send_message(user_id, text, page_id=page)
    elif channel == "zalo":
        zalo_client.send_image(user_id, payment.image_path())
        zalo_client.send_text(user_id, text)
    else:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook Inbox (fb:...) hoặc Zalo OA (zalo:...)")
    return {"ok": True, "conv_key": conv_key, "amount": req.amount}


class PayLaterRequest(BaseModel):
    method: str = "văn phòng"
    ok: bool = True
    amount: int = 0


@app.post("/admin/pay-later/{conv_key}")
def admin_pay_later(conv_key: str, req: PayLaterRequest, x_admin_token: str | None = Header(default=None)):
    """Khách xin trả tại văn phòng / khi lên xe. Nhân viên Đồng ý => nhắn "Dạ vâng ạ".
    Không đồng ý => nhắn khéo mời chuyển khoản + gửi ảnh tài khoản và số tiền."""
    _check_admin(x_admin_token)
    senders = _send_to(conv_key)
    if not senders:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook (fb:...) hoặc Zalo (zalo:...)")
    send_img, send_txt = senders
    where = "khi lên xe" if req.method == "lên xe" else "tại văn phòng"
    if req.ok:
        text = f"Dạ vâng ạ. Anh/chị thanh toán {where} giúp em nha."
        send_txt(text)
        get_agent().note_sent(conv_key, text)
        return {"ok": True, "text": text}
    if req.amount <= 0:
        raise HTTPException(400, "nhập số tiền khách cần chuyển")
    img = payment.image_path()
    if not img:
        raise HTTPException(500, "thiếu file static/thong_tin_chuyen_khoan.jpg")
    text = ("Dạ ngày này bên em khách đông nên chưa hỗ trợ giữ vé thanh toán sau được ạ. "
            "Anh/chị chuyển khoản giúp em để em giữ chắc giường cho mình nha, em gửi thông tin bên dưới ạ.")
    send_txt(text)
    try:
        send_img(img)
    except Exception:
        log.exception("Không gửi được ảnh tài khoản cho %s", conv_key)
    pay = payment.build_message(req.amount)
    send_txt(pay)
    get_agent().note_sent(conv_key, text + "\n" + pay)
    return {"ok": True, "text": text}


class HistoryRequest(BaseModel):
    trips: int
    cancels: int = 0


@app.get("/admin/customer/{phone}")
def admin_get_customer(phone: str, x_admin_token: str | None = Header(default=None)):
    _check_admin(x_admin_token)
    h = customer_history.get(store, phone)
    return {"phone": customer_history.norm_phone(phone), "history": h, "verdict": customer_history.verdict(h)}


@app.post("/admin/customer/{phone}")
def admin_set_customer(phone: str, req: HistoryRequest, x_admin_token: str | None = Header(default=None)):
    """Nhân viên ghi số lượt đi / số lần hủy của khách (xem trên Vexere) để bot xét cho trả tại văn phòng."""
    _check_admin(x_admin_token)
    try:
        customer_history.set_manual(store, phone, req.trips, req.cancels)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return admin_get_customer(phone, x_admin_token)


WRONG_TRANSFER_TEXT = "Dạ thông tin chuyển khoản chưa chính xác, quý khách vui lòng kiểm tra lại giúp em ạ."


class WrongTransferRequest(BaseModel):
    handoff_id: int = 0  # phiếu ảnh chuyển khoản nhân viên đánh dấu "Thông tin sai"


@app.post("/admin/wrong-transfer/{conv_key}")
def admin_wrong_transfer(conv_key: str, req: WrongTransferRequest, x_admin_token: str | None = Header(default=None)):
    """Nhân viên tích "Thông tin sai" trên phiếu chuyển khoản => nhắn khách kiểm tra lại giao dịch."""
    _check_admin(x_admin_token)
    senders = _send_to(conv_key)
    if not senders:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook (fb:...) hoặc Zalo (zalo:...)")
    senders[1](WRONG_TRANSFER_TEXT)
    get_agent().note_sent(conv_key, WRONG_TRANSFER_TEXT)
    if req.handoff_id:
        for h in store.list_handoffs(include_resolved=True):
            if h["id"] == req.handoff_id and h["conv_key"] == conv_key:
                store.update_handoff(h["id"], f"{h['summary']} | ❌ Nhân viên báo THÔNG TIN CHUYỂN KHOẢN SAI, "
                                              "đã nhắn khách kiểm tra lại.")
                break
    return {"ok": True, "text": WRONG_TRANSFER_TEXT}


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
        facebook.send_message(user_id, text, page_id=store.get_kv(f"fbpage:{user_id}") or "")
    elif channel == "zalo":
        zalo_client.send_text(user_id, text)
    else:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook Inbox (fb:...) hoặc Zalo OA (zalo:...)")
    tx_time = req.transaction_time.strip() or receipt_time(conv_key)
    result = {"ok": True, "conv_key": conv_key}
    card = _booking_card(conv_key)
    phone = ((card or {}).get("details") or {}).get("customer_phone") or (card or {}).get("customer_phone") or ""
    customer_history.add_trip(store, phone)  # đếm lượt đi của khách (để xét cho trả tại văn phòng)
    if not tx_time:
        result["vexere"] = "Chưa có giờ giao dịch (bot chưa đọc được ảnh chuyển khoản): nhân viên tự ghi chú vé."
    if tx_time:
        note = confirm.ticket_note(tx_time)
        result["ghi_chu_ve"] = note
        result["vexere"] = start_ticket_note(conv_key, note)
    return result


def receipt_time(conv_key: str) -> str:
    """Giờ + ngày giao dịch đọc từ ảnh chuyển khoản gần nhất khách gửi (trong 3 ngày)."""
    for h in store.list_handoffs(include_resolved=True):
        d = h.get("details") or {}
        if (h["conv_key"] == conv_key and h["reason_code"] == "PAYMENT_PROOF" and (d.get("time") or d.get("date"))
                and time.time() - h["created_at"] < 3 * 86400):
            return " ".join(x for x in (d.get("time", ""), d.get("date", "")) if x).strip()
    return ""


def _booking_card(conv_key: str) -> dict | None:
    """Phiếu đặt vé/giữ chỗ gần nhất của khách (có tuyến, ngày, giường)."""
    for h in store.list_handoffs(include_resolved=True):
        if h["conv_key"] == conv_key and h.get("details") and vexere.ticket_target(h["details"]):
            return h
    return None


def start_ticket_note(conv_key: str, note: str) -> str:
    """Tự ghi chú MB_... lên vé Vexere (chạy nền). Trả về câu báo cho nhân viên."""
    if not vexere.enabled():
        return "Chưa bật Vexere trên bot: nhân viên tự dán ghi chú vào vé."
    card = _booking_card(conv_key)
    if not card:
        return "Không tìm thấy phiếu có tuyến/ngày/giờ/giường của khách: nhân viên tự dán ghi chú vào vé."
    target = vexere.ticket_target(card["details"])

    def run():
        done, errors = vexere.write_note(target, note)
        where = f"{target['route']} {target['hour']} {target['date']}"
        if done:
            store.update_handoff(card["id"], f"{card['summary']} | ✅ Bot đã ghi {note} lên vé {', '.join(done)}.")
        if errors:
            data = {"reason_code": "PAYMENT_PROOF", "priority": "HIGH", "customer_phone": target.get("phone", ""),
                    "summary": f"⚠️ Bot CHƯA ghi được {note} lên vé ({where}): {'; '.join(errors)}. "
                               "Nhân viên tự dán ghi chú vào vé trên Vexere."}
            hid = store.add_handoff(conv_key, card["channel"], data)
            notify_staff(format_handoff(hid, conv_key, card["channel"], data))

    threading.Thread(target=run, daemon=True, name="vexere-note").start()
    return f"Bot đang tự ghi {note} lên vé {', '.join(target['seats'])} ({target['route']} {target['hour']} {target['date']}). Lỗi sẽ hiện thành phiếu mới."


MAX_FILE_BYTES = 5 * 1024 * 1024


def _deliver_file(conv_key: str, name: str, content: bytes, mime: str, text: str) -> None:
    channel, _, user_id = conv_key.partition(":")
    if channel == "zalo":
        zalo_client.send_file(user_id, name, content)
        zalo_client.send_text(user_id, text)
    elif channel == "fb":
        page = store.get_kv(f"fbpage:{user_id}") or ""
        facebook.send_file(user_id, name, content, mime, page_id=page)
        facebook.send_message(user_id, text, page_id=page)
    else:
        raise HTTPException(400, "chỉ gửi được cho khách Facebook Inbox (fb:...) hoặc Zalo OA (zalo:...)")


async def _read_upload(file: UploadFile) -> tuple[str, bytes, str]:
    content = await file.read()
    if not content:
        raise HTTPException(400, "file trống")
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(400, "file quá 5MB")
    return file.filename or "hoa_don.pdf", content, file.content_type or "application/pdf"


@app.post("/admin/send-file/{conv_key}")
async def admin_send_file(conv_key: str, file: UploadFile = File(...), message: str = Form(""),
                          x_admin_token: str | None = Header(default=None)):
    """Nhân viên tải file (ví dụ PDF hóa đơn lấy từ nhóm Zalo) lên, bot gửi thẳng cho khách."""
    _check_admin(x_admin_token)
    name, content, mime = await _read_upload(file)
    try:
        _deliver_file(conv_key, name, content, mime, message.strip() or "Dạ em gửi anh/chị hóa đơn ạ.")
    except HTTPException:
        raise
    except Exception as e:
        log.exception("Gửi file cho %s lỗi", conv_key)
        raise HTTPException(502, f"gửi file lỗi: {e}")
    return {"ok": True, "conv_key": conv_key, "file": name}


@app.post("/admin/send-file-by-phone")
async def admin_send_file_by_phone(file: UploadFile = File(...), phone: str = Form(""), message: str = Form(""),
                                   x_admin_token: str | None = Header(default=None)):
    """Tải file hóa đơn lên, bot tự tìm khách theo SĐT (ô nhập > tên file > nội dung PDF) rồi gửi."""
    _check_admin(x_admin_token)
    name, content, mime = await _read_upload(file)
    from .invoice_files import find_phones
    from .store import normalize_phone
    phones = [normalize_phone(phone)] if normalize_phone(phone) else find_phones(name, content)
    if not phones:
        raise HTTPException(400, "không thấy số điện thoại trong tên file hay nội dung file, hãy nhập SĐT")
    for ph in phones:
        conv = store.find_conv_by_phone(ph)
        if conv:
            try:
                _deliver_file(conv, name, content, mime, message.strip() or "Dạ em gửi anh/chị hóa đơn ạ.")
            except HTTPException:
                raise
            except Exception as e:
                log.exception("Gửi file cho %s lỗi", conv)
                raise HTTPException(502, f"gửi file lỗi: {e}")
            return {"ok": True, "phone": ph, "conv_key": conv, "file": name}
    raise HTTPException(404, f"không tìm thấy khách đã nhắn tin với SĐT {', '.join(phones)}. "
                             "Khách cần nhắn Zalo OA/Facebook và cho bot SĐT trước, hoặc nhân viên gửi tay.")


@app.post("/admin/find-customer")
async def admin_find_customer(file: UploadFile | None = File(None), phone: str = Form(""),
                              x_admin_token: str | None = Header(default=None)):
    """Tìm khách theo SĐT (ô nhập hoặc trong file) để nhân viên xác nhận trước khi gửi. Không gửi gì."""
    _check_admin(x_admin_token)
    from .invoice_files import find_phones
    from .store import normalize_phone
    phones = [normalize_phone(phone)] if normalize_phone(phone) else []
    name = ""
    if not phones and file is not None:
        name, content, _ = await _read_upload(file)
        phones = find_phones(name, content)
    if not phones:
        raise HTTPException(400, "không thấy số điện thoại trong tên file hay nội dung file")
    for ph in phones:
        conv = store.find_conv_by_phone(ph)
        if conv:
            h = store.latest_handoff(conv) or {}
            det = h.get("details") or {}
            return {
                "phone": ph, "conv_key": conv, "channel": conv.split(":")[0],
                "name": det.get("customer_name", ""), "summary": h.get("summary", ""),
                "phones_in_file": phones, "file": name,
            }
    raise HTTPException(404, f"không tìm thấy khách đã nhắn tin với SĐT {', '.join(phones)}")

