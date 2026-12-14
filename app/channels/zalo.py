"""Zalo Official Account: nhận tin qua Webhook, gửi tin tư vấn qua Zalo OA Open API.

Lưu ý: các định dạng dưới đây theo tài liệu Zalo for Developers tại thời điểm viết.
Zalo hay thay đổi API; nếu gửi tin lỗi, đối chiếu lại tài liệu mới nhất trên developers.zalo.me.
"""

import hashlib
import hmac
import json
import logging
import time

import httpx

from .. import config
from ..store import Store

log = logging.getLogger("phucan.zalo")

SEND_URL = "https://openapi.zalo.me/v3.0/oa/message/cs"
TOKEN_URL = "https://oauth.zaloapp.com/v4/oa/access_token"
UPLOAD_FILE_URL = "https://openapi.zalo.me/v2.0/oa/upload/file"
UPLOAD_IMAGE_URL = "https://openapi.zalo.me/v2.0/oa/upload/image"
MAX_LEN = 2000
TOKEN_ERRORS = {-216, -124}  # access token hết hạn / không hợp lệ


def verify_signature(raw_body: bytes, header: str | None) -> bool:
    """X-ZEvent-Signature = 'mac=' + sha256(app_id + body + timestamp + oa_secret_key)."""
    if not config.ZALO_VERIFY_SIGNATURE:
        return True
    if not (header and config.ZALO_APP_ID and config.ZALO_OA_SECRET):
        return False
    try:
        timestamp = str(json.loads(raw_body).get("timestamp", ""))
    except ValueError:
        return False
    base = config.ZALO_APP_ID + raw_body.decode("utf-8") + timestamp + config.ZALO_OA_SECRET
    expected = hashlib.sha256(base.encode("utf-8")).hexdigest()
    return hmac.compare_digest(expected, header.removeprefix("mac="))


def _first_attachment_url(msg: dict) -> str:
    for a in msg.get("attachments") or []:
        url = (a.get("payload") or {}).get("url")
        if url:
            return url
    return ""


def parse_events(payload: dict) -> list[dict]:
    name = payload.get("event_name")
    sender = (payload.get("sender") or {}).get("id")
    msg = payload.get("message") or {}
    if name in {"oa_send_text", "oa_send_sticker"}:
        # Tin OA gửi đi (nhân viên nhắn trong Zalo OA, hoặc chính bot). main.py phân biệt bằng dấu tin bot.
        recipient = (payload.get("recipient") or {}).get("id")
        if recipient:
            return [{"type": "oa_sent", "user_id": recipient, "text": msg.get("text") or ""}]
        return []
    if name in {"user_reacted_message", "user_react_message"} and sender:
        return [{"type": "reaction", "user_id": sender}]
    if name == "user_send_text" and sender and msg.get("text"):
        return [{"type": "message", "event_id": f"zalo:{msg.get('msg_id')}", "user_id": sender, "text": msg["text"]}]
    if name == "user_send_image" and sender:
        return [{
            "type": "message",
            "event_id": f"zalo:{msg.get('msg_id')}",
            "user_id": sender,
            "text": "(Khách gửi một hình ảnh, không có chữ. Có thể là ảnh chụp chuyển khoản.)",
            "is_image": True,
            "image_url": _first_attachment_url(msg),
            "image_urls": [u for u in ((a.get("payload") or {}).get("url") for a in msg.get("attachments") or []) if u],
        }]
    if name in {"user_send_audio", "user_send_voice", "user_send_video"} and sender:
        # tin thoại / video: bot không nghe được => main.py báo khách nhắn bằng chữ
        return [{"type": "message", "event_id": f"zalo:{msg.get('msg_id')}", "user_id": sender,
                 "text": "(Khách gửi tin thoại/video)", "media": "audio"}]
    if name in {"user_send_file", "user_send_sticker"} and sender:
        return [{
            "type": "message",
            "event_id": f"zalo:{msg.get('msg_id')}",
            "user_id": sender,
            "text": "(Khách gửi tệp/sticker, không có chữ)",
        }]
    return []


class ZaloClient:
    def __init__(self, store: Store):
        self.store = store

    def _refresh(self) -> str:
        refresh_token = self.store.get_kv("zalo_refresh_token") or config.ZALO_REFRESH_TOKEN
        if not refresh_token:
            raise RuntimeError("Chưa có ZALO_REFRESH_TOKEN, xem HUONG_DAN.md mục Zalo OA.")
        r = httpx.post(
            TOKEN_URL,
            headers={"secret_key": config.ZALO_APP_SECRET},
            data={"refresh_token": refresh_token, "app_id": config.ZALO_APP_ID, "grant_type": "refresh_token"},
            timeout=15,
        )
        data = r.json()
        if "access_token" not in data:
            raise RuntimeError(f"Làm mới token Zalo thất bại: {data}")
        # Zalo cấp refresh token mới mỗi lần làm mới; token cũ hết hiệu lực nên phải lưu lại.
        self.store.set_kv("zalo_refresh_token", data["refresh_token"])
        self.store.set_kv("zalo_access_token", data["access_token"])
        self.store.set_kv("zalo_access_expires", str(time.time() + int(data.get("expires_in", 3600)) - 300))
        return data["access_token"]

    def _token(self) -> str:
        token = self.store.get_kv("zalo_access_token")
        expires = float(self.store.get_kv("zalo_access_expires") or 0)
        if token and time.time() < expires:
            return token
        return self._refresh()

    def send_text(self, user_id: str, text: str) -> None:
        for start in range(0, len(text), MAX_LEN):
            self._send_one(user_id, text[start:start + MAX_LEN])

    def send_image(self, user_id: str, url: str) -> None:
        """url là đường dẫn https hoặc file ảnh trên máy bot (file trên máy được tải thẳng lên Zalo,
        không cần Zalo truy cập được máy bot)."""
        if url.startswith("http"):
            element = {"media_type": "image", "url": url}
        else:
            element = {"media_type": "image", "attachment_id": self._upload_image(url)}
        self._send_message(user_id, {
            "attachment": {"type": "template", "payload": {"template_type": "media", "elements": [element]}}
        })

    def _upload_image(self, path: str, retried: bool = False) -> str:
        from pathlib import Path
        p = Path(path)
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        r = httpx.post(UPLOAD_IMAGE_URL, headers={"access_token": self._token()},
                       files={"file": (p.name, p.read_bytes(), mime)}, timeout=60)
        data = r.json()
        if data.get("error", 0) != 0:
            if data.get("error") in TOKEN_ERRORS and not retried:
                self._refresh()
                return self._upload_image(path, retried=True)
            raise RuntimeError(f"Zalo tải ảnh lỗi: {data}")
        return (data.get("data") or {})["attachment_id"]

    def send_file(self, user_id: str, filename: str, content: bytes, retried: bool = False) -> None:
        """Gửi file (PDF hóa đơn...) cho khách: tải file lên Zalo lấy token rồi gửi tin đính kèm."""
        r = httpx.post(UPLOAD_FILE_URL, headers={"access_token": self._token()},
                       files={"file": (filename, content, "application/pdf")}, timeout=60)
        data = r.json()
        if data.get("error", 0) != 0:
            if data.get("error") in TOKEN_ERRORS and not retried:
                self._refresh()
                return self.send_file(user_id, filename, content, retried=True)
            raise RuntimeError(f"Zalo tải file lỗi: {data}")
        token = (data.get("data") or {}).get("token")
        self._send_message(user_id, {"attachment": {"type": "file", "payload": {"token": token}}})

    def _send_one(self, user_id: str, text: str) -> None:
        # Ghi dấu TRƯỚC khi gửi: Zalo báo lại sự kiện oa_send_text gần như ngay lập tức,
        # phải nhận ra đó là tin bot để không tưởng nhầm là nhân viên nhắn.
        try:
            self.store.mark_bot_sent(text)
        except Exception:  # không để việc ghi dấu làm hỏng gửi tin
            log.exception("Không ghi được dấu tin bot đã gửi")
        self._send_message(user_id, {"text": text})

    def _send_message(self, user_id: str, message: dict, retried: bool = False) -> None:
        body = {"recipient": {"user_id": user_id}, "message": message}
        r = httpx.post(SEND_URL, headers={"access_token": self._token()}, json=body, timeout=15)
        data = r.json()
        if data.get("error", 0) == 0:
            return
        if data.get("error") in TOKEN_ERRORS and not retried:
            self._refresh()
            return self._send_message(user_id, message, retried=True)
        raise RuntimeError(f"Zalo gửi tin lỗi: {data}")
