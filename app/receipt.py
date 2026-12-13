"""Đọc ảnh chụp màn hình chuyển khoản: lấy số tiền, giờ/ngày giao dịch, nội dung chuyển khoản.

Chỉ để HỖ TRỢ nhân viên (tạo sẵn ghi chú vé "MB_giờ ngày"). Bot KHÔNG tự xác nhận đã thanh toán:
ảnh có thể bị sửa, nhân viên vẫn phải kiểm tra tiền đã vào tài khoản.
"""

import base64
import json
import logging
import re
import unicodedata

import httpx

from . import config

log = logging.getLogger("phucan.receipt")

MAX_IMAGE_BYTES = 8 * 1024 * 1024

PROMPT = """Đây là ảnh khách gửi cho nhà xe. Xác định có phải ảnh chụp màn hình CHUYỂN KHOẢN NGÂN HÀNG thành công không.
Trả về DUY NHẤT một đối tượng JSON, không thêm chữ nào khác:
{"is_receipt": true/false,
 "amount": "số tiền, ví dụ 700.000đ (rỗng nếu không thấy)",
 "time": "giờ giao dịch dạng HH:MM (rỗng nếu không thấy)",
 "date": "ngày giao dịch dạng DD/MM/YYYY (rỗng nếu không thấy)",
 "content": "nội dung/lời nhắn chuyển khoản (rỗng nếu không thấy)",
 "receiver": "TÊN người nhận tiền (chủ tài khoản nhận) nếu thấy",
 "receiver_account": "SỐ TÀI KHOẢN nhận tiền nếu thấy (giữ nguyên dấu * nếu bị che)",
 "receiver_bank": "NGÂN HÀNG của tài khoản NHẬN tiền nếu thấy",
 "bank": "ngân hàng hoặc ứng dụng của người CHUYỂN",
 "is_ticket": true/false (ảnh VÉ XE / thông tin vé / phiếu đặt chỗ cũ có tên hành khách, SĐT, giường hoặc chuyến),
 "passengers": [{"name": "họ tên hành khách", "birth_year": "năm sinh nếu có"}],
 "phone": "SĐT trên vé",
 "route": "tuyến/chiều đi trên vé",
 "travel_date": "ngày đi DD/MM/YYYY",
 "departure_time": "giờ chuyến",
 "seats": "mã giường/phòng",
 "pickup": "điểm đón trên vé"}
Ảnh VÉ XE / phiếu vé / thông tin đặt chỗ (kể cả có ghi "đã thanh toán", giá vé, mã vé) KHÔNG phải chuyển khoản:
is_receipt=false, is_ticket=true. Chỉ is_receipt=true khi là màn hình GIAO DỊCH NGÂN HÀNG/VÍ (có người nhận/số tài khoản
nhận hoặc ngân hàng, mã giao dịch).
Chỉ chép đúng những gì nhìn thấy trên ảnh, không đoán."""


def note_from(info: dict) -> str:
    """Ghi chú dán vào vé: MB_giờ ngày, ví dụ 'MB_09:35 30/11/2026'."""
    when = " ".join(x for x in (info.get("time", ""), info.get("date", "")) if x).strip()
    return f"MB_{when}" if when else ""


def _parse_json(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


_cache: dict[str, tuple[bytes, str]] = {}  # ảnh vừa tải (đọc biên lai + lưu cho nhân viên xem, khỏi tải 2 lần)


def download(url: str) -> tuple[bytes, str] | None:
    if url in _cache:
        return _cache[url]
    try:
        r = httpx.get(url, timeout=20, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("Không tải được ảnh: %s", e)
        return None
    if len(r.content) > MAX_IMAGE_BYTES:
        return None
    mime = r.headers.get("content-type", "image/jpeg").split(";")[0].strip()
    if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif"}:
        mime = "image/jpeg"
    if len(_cache) > 8:
        _cache.pop(next(iter(_cache)))
    _cache[url] = (r.content, mime)
    return r.content, mime


def _ask_claude(data: bytes, mime: str) -> str:
    import anthropic
    client = anthropic.Anthropic()
    resp = client.messages.create(
        model=config.CLAUDE_MODEL,
        max_tokens=2000,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime,
                                          "data": base64.b64encode(data).decode()}},
            {"type": "text", "text": PROMPT},
        ]}],
    )
    return "".join(b.text for b in resp.content if b.type == "text")


def _ask_openai(data: bytes, mime: str) -> str:
    import openai
    client = openai.OpenAI()
    from .agent_openai import chat
    resp = chat(
        client,
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}},
        ]}],
    )
    return resp.choices[0].message.content or ""


UNREADABLE = {"unreadable": True}
OLD_TICKET_SEP = "|| chuyến trên vé cũ (KHÔNG dùng cho vé mới):"
_parsed: dict[str, dict] = {}  # kết quả đọc ảnh gần đây (ảnh vé cũ => đưa thông tin cho bot)


def ticket_text(url: str) -> str:
    """Ảnh khách gửi là VÉ CŨ => câu mô tả thông tin trên vé cho bot đọc; không phải vé => ''."""
    info = _parsed.get(url) or {}
    if not info.get("is_ticket") or info.get("is_receipt"):
        return ""
    people = []
    for p in info.get("passengers") or []:
        if isinstance(p, dict) and str(p.get("name") or "").strip():
            y = str(p.get("birth_year") or "").strip()
            people.append(str(p["name"]).strip() + (f" ({y})" if y else ""))
    who = [("hành khách: " + ", ".join(people)) if people else ""]
    if str(info.get("phone") or "").strip():
        who.append(f"SĐT {str(info['phone']).strip()}")
    old = []
    for key, label in (("route", "tuyến"), ("travel_date", "ngày"), ("departure_time", "giờ"),
                       ("seats", "giường"), ("pickup", "điểm đón")):
        v = str(info.get(key) or "").strip()
        if v:
            old.append(f"{label} {v}")
    who_s, old_s = "; ".join(x for x in who if x), "; ".join(old)
    if not (who_s or old_s):
        return ""
    return (f"(Khách gửi ẢNH VÉ CŨ. Người đi trên vé: {who_s or 'không đọc được'} {OLD_TICKET_SEP} {old_s or '-'}. "
            "Họ tên/năm sinh/SĐT dùng cho vé mới nếu khách nói đi như vé này; ngày, giờ, giường, tuyến của vé mới "
            "theo điều khách nói BÂY GIỜ, KHÔNG lấy theo vé cũ.)")


def read_receipt(url: str) -> dict | None:
    """Ảnh chuyển khoản => thông tin đọc được; không phải => None; không đọc được ảnh => UNREADABLE."""
    got = download(url)
    if not got:
        return UNREADABLE
    try:
        raw = _ask_openai(*got) if config.PROVIDER == "openai" else _ask_claude(*got)
    except Exception:
        log.exception("Không đọc được ảnh chuyển khoản")
        return UNREADABLE
    info = _parse_json(raw)
    if not info:
        return UNREADABLE
    _parsed[url] = info
    while len(_parsed) > 20:
        _parsed.pop(next(iter(_parsed)))
    if not info.get("is_receipt"):
        return None
    if info.get("is_ticket") and not any(str(info.get(k) or "").strip()
                                         for k in ("receiver", "receiver_account", "receiver_bank", "bank")):
        # ảnh VÉ CŨ (có "đã thanh toán", giá vé) bị nhận nhầm là chuyển khoản => coi là vé, không phải biên lai
        info["is_receipt"] = False
        _parsed[url] = info
        return None
    keys = ("amount", "time", "date", "content", "receiver", "receiver_account", "receiver_bank", "bank")
    info = {k: str(info.get(k) or "").strip() for k in keys}
    info["note"] = note_from(info)
    info["account_check"], info["account_check_text"] = check_receiver(info)
    return info


def _norm(text: str) -> str:
    """Bỏ dấu, viết hoa, chỉ giữ chữ và số: 'Nguyễn Thị Phương Dung' -> 'NGUYENTHIPHUONGDUNG'."""
    text = unicodedata.normalize("NFD", text or "").replace("đ", "d").replace("Đ", "D")
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def check_receiver(info: dict) -> tuple[str, str]:
    """Đối chiếu tài khoản NHẬN trên ảnh với tài khoản nhà xe.

    Trả về (OK | SAI | KHONG_RO, lời giải thích cho nhân viên).
    """
    want_name, want_acc = _norm(config.PAYMENT_ACCOUNT_NAME), re.sub(r"\D", "", config.PAYMENT_ACCOUNT_NUMBER)
    want_bank = _norm(config.PAYMENT_BANK)
    name, bank = _norm(info.get("receiver", "")), _norm(info.get("receiver_bank", ""))
    acc_raw = info.get("receiver_account", "")
    acc_digits = re.sub(r"\D", "", acc_raw)
    problems, matched = [], []

    if name:
        (matched if want_name and (want_name in name or name in want_name) else problems).append("tên người nhận")
    if acc_digits:
        if "*" in acc_raw or "x" in acc_raw.lower():  # số tài khoản bị che một phần: so phần còn thấy
            tail = re.sub(r"\D", "", acc_raw.split("*")[-1].lower().split("x")[-1])
            ok = bool(tail) and want_acc.endswith(tail)
        else:
            ok = acc_digits == want_acc
        (matched if ok else problems).append("số tài khoản")
    if bank:
        (matched if want_bank and want_bank in bank else problems).append("ngân hàng nhận")

    if problems:
        return "SAI", "⚠️ KHÔNG KHỚP tài khoản nhà xe: " + ", ".join(problems) + \
            f". Tài khoản đúng: {config.PAYMENT_BANK} - {config.PAYMENT_ACCOUNT_NAME} - {config.PAYMENT_ACCOUNT_NUMBER}."
    if matched:
        return "OK", "✅ Khớp tài khoản nhà xe (" + ", ".join(matched) + ")."
    return "KHONG_RO", "❔ Ảnh không hiện rõ tài khoản nhận, cần kiểm tra thủ công."
