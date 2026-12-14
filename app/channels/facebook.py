"""Facebook Page: nhận tin nhắn Inbox và bình luận qua Webhook, gửi trả lời qua Graph API."""

import hashlib
import hmac
import json
import logging
import random
import re

import httpx

from .. import config

log = logging.getLogger("phucan.facebook")

BOT_METADATA = "phucan-bot"  # đánh dấu tin do bot gửi, để phân biệt với tin nhân viên gõ tay
MAX_LEN = 1900  # Messenger giới hạn 2000 ký tự mỗi tin
IMAGE_TEXT = "(Khách gửi một hình ảnh, không có chữ. Có thể là ảnh chụp chuyển khoản.)"

PUBLIC_COMMENT_REPLIES = [
    "Dạ Phúc An cảm ơn anh/chị đã quan tâm ạ. Em vừa nhắn tin riêng, anh/chị kiểm tra Inbox giúp em nhé!",
    "Dạ em đã gửi thông tin chi tiết qua tin nhắn riêng, anh/chị xem Inbox giúp em ạ!",
    "Dạ Phúc An đã nhận được bình luận, anh/chị kiểm tra Inbox để em hỗ trợ chi tiết nhé ạ!",
]

_PHONE_RE = re.compile(r"(\+?84|0)[\s.\-]?\d{2,3}[\s.\-]?\d{3}[\s.\-]?\d{3,4}")


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    if not config.FB_APP_SECRET:
        log.error("Chưa cấu hình FB_APP_SECRET, từ chối webhook.")
        return False
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(config.FB_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("sha256="))


def parse_events(payload: dict) -> list[dict]:
    """Rút các sự kiện cần xử lý từ payload webhook.

    Trả về danh sách dict với type: 'message' | 'comment' | 'staff_reply'.
    """
    events = []
    if payload.get("object") != "page":
        return events
    for entry in payload.get("entry", []):
        page_id = str(entry.get("id", ""))
        for ev in entry.get("messaging", []):
            react = ev.get("reaction") or {}
            if react and react.get("action", "react") == "react" and (ev.get("sender") or {}).get("id"):
                events.append({"type": "reaction", "user_id": ev["sender"]["id"], "page_id": page_id})
                continue
            msg = ev.get("message") or {}
            if msg.get("is_echo"):
                # Tin do Page gửi đi. Không phải bot gửi => nhân viên đang trả lời tay.
                if msg.get("metadata") != BOT_METADATA:
                    events.append({"type": "staff_reply", "user_id": ev["recipient"]["id"], "page_id": page_id,
                                   "text": msg.get("text") or ""})
                continue
            if msg.get("text"):
                events.append({
                    "type": "message",
                    "event_id": f"fb:{msg.get('mid')}",
                    "user_id": ev["sender"]["id"],
                    "text": msg["text"],
                    "page_id": page_id,
                })
            elif msg.get("attachments"):
                images = [a for a in msg["attachments"] if a.get("type") == "image"]
                is_image = bool(images)
                if not is_image and any(a.get("type") in ("audio", "video") for a in msg["attachments"]):
                    events.append({"type": "message", "event_id": f"fb:{msg.get('mid')}", "user_id": ev["sender"]["id"],
                                   "text": "(Khách gửi tin thoại/video)", "media": "audio", "page_id": page_id})
                    continue
                events.append({
                    "type": "message",
                    "event_id": f"fb:{msg.get('mid')}",
                    "user_id": ev["sender"]["id"],
                    "text": IMAGE_TEXT if is_image else "(Khách gửi tệp đính kèm, không có chữ)",
                    "is_image": is_image,
                    "image_url": ((images[0].get("payload") or {}).get("url", "")) if images else "",
                    "image_urls": [u for u in ((a.get("payload") or {}).get("url") for a in images) if u],
                    "page_id": page_id,
                })
        for change in entry.get("changes", []):
            val = change.get("value") or {}
            if change.get("field") != "feed" or val.get("item") != "comment" or val.get("verb") != "add":
                continue
            sender = (val.get("from") or {}).get("id")
            if not sender or sender == page_id or sender in config.FB_PAGES or sender == config.FB_PAGE_ID:
                continue  # bỏ qua bình luận của chính Page
            events.append({
                "type": "comment",
                "event_id": f"fbc:{val.get('comment_id')}",
                "comment_id": val.get("comment_id"),
                "user_id": sender,
                "text": val.get("message", ""),
                "page_id": page_id,
            })
    return events


def safe_public_text() -> str:
    """Câu trả lời công khai dưới bình luận: dùng mẫu cố định, không bao giờ chứa dữ liệu cá nhân."""
    text = random.choice(PUBLIC_COMMENT_REPLIES)
    assert not _PHONE_RE.search(text)
    return text


def _graph(path: str) -> str:
    return f"https://graph.facebook.com/{config.FB_GRAPH_VERSION}/{path}"


def _post(path: str, body: dict, page_id: str = "") -> None:
    r = httpx.post(_graph(path), params={"access_token": config.fb_token(page_id)}, json=body, timeout=15)
    if r.status_code >= 400:
        log.error("Facebook API lỗi %s: %s", r.status_code, r.text[:500])
    r.raise_for_status()


def _chunks(text: str) -> list[str]:
    parts, buf = [], ""
    for para in text.split("\n"):
        if len(buf) + len(para) + 1 > MAX_LEN and buf:
            parts.append(buf)
            buf = ""
        buf = f"{buf}\n{para}" if buf else para
    if buf:
        parts.append(buf)
    return [p[:MAX_LEN] for p in parts]


def send_message(psid: str, text: str, page_id: str = "") -> None:
    for part in _chunks(text):
        _post("me/messages", {
            "recipient": {"id": psid},
            "messaging_type": "RESPONSE",
            "message": {"text": part, "metadata": BOT_METADATA},
        }, page_id)


def send_image(psid: str, url: str, page_id: str = "") -> None:
    """url là đường dẫn https hoặc file ảnh trên máy bot (file trên máy được tải thẳng lên Facebook)."""
    if not url.startswith("http"):
        from pathlib import Path
        p = Path(url)
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        return send_file(psid, p.name, p.read_bytes(), mime, page_id, kind="image")
    _post("me/messages", {
        "recipient": {"id": psid},
        "messaging_type": "RESPONSE",
        "message": {
            "attachment": {"type": "image", "payload": {"url": url, "is_reusable": True}},
            "metadata": BOT_METADATA,
        },
    }, page_id)


def send_file(psid: str, filename: str, content: bytes, mime: str, page_id: str = "", kind: str = "file") -> None:
    """Gửi file đính kèm (tải thẳng lên Facebook, không cần đường dẫn công khai)."""
    r = httpx.post(
        _graph("me/messages"),
        params={"access_token": config.fb_token(page_id)},
        data={
            "recipient": json.dumps({"id": psid}),
            "messaging_type": "RESPONSE",
            "message": json.dumps({"attachment": {"type": kind, "payload": {"is_reusable": False}},
                                   "metadata": BOT_METADATA}),
        },
        files={"filedata": (filename, content, mime)},
        timeout=60,
    )
    if r.status_code >= 400:
        log.error("Facebook gửi file lỗi %s: %s", r.status_code, r.text[:500])
    r.raise_for_status()


def send_private_reply(comment_id: str, text: str, page_id: str = "") -> None:
    """Nhắn riêng cho người bình luận (Facebook chỉ cho gửi 1 tin riêng cho mỗi bình luận)."""
    _post("me/messages", {
        "recipient": {"comment_id": comment_id},
        "message": {"text": _chunks(text)[0], "metadata": BOT_METADATA},
    }, page_id)


def reply_comment(comment_id: str, text: str, page_id: str = "") -> None:
    _post(f"{comment_id}/comments", {"message": text}, page_id)
