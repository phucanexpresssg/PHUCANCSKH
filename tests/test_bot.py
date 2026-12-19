"""Kiểm thử không cần API key: Claude được thay bằng bản giả trả lời theo kịch bản."""

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field

import pytest

from app import config, kb
from app.agent import MAX_TOOL_ROUNDS, MSG_SYSTEM_ERROR, Agent, explain_error
from app.channels import facebook, zalo
from app.store import Store

config.MESSAGE_DEBOUNCE_SECONDS = 0  # kiểm thử không chờ gộp tin


# ---------------- Claude giả ----------------
@dataclass
class Block:
    type: str
    text: str = ""
    id: str = ""
    name: str = ""
    input: dict = field(default_factory=dict)

    def model_dump(self, **_):
        if self.type == "text":
            return {"type": "text", "text": self.text}
        return {"type": "tool_use", "id": self.id, "name": self.name, "input": self.input}


@dataclass
class Resp:
    content: list
    stop_reason: str


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        outer = self

        class _Messages:
            def create(self, **kw):
                outer.calls.append(json.loads(json.dumps(kw["messages"])))
                return outer.script.pop(0)

        class _Beta:
            messages = _Messages()

        self.beta = _Beta()



def _day(n: int) -> str:
    """Ngày hôm nay + n (giờ Việt Nam), dạng dd/mm/yyyy."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    return (_dt.datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")) + _dt.timedelta(days=n)).strftime("%d/%m/%Y")


def text(t):
    return Resp([Block("text", text=t)], "end_turn")


def tool(name, args, tid="t1"):
    return Resp([Block("tool_use", id=tid, name=name, input=args)], "tool_use")


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "t.db"))


# ---------------- Kho kiến thức ----------------
def test_kb_hides_placeholders_and_returns_not_found_for_empty_category(tmp_path):
    (tmp_path / "gui_hang.md").write_text("# Gửi hàng\n- Cước: [CẦN ĐIỀN]\n", encoding="utf-8")
    assert kb.query("CARGO_SHIPPING", "cước gửi hàng", tmp_path).startswith("NOT_FOUND")


def test_kb_change_cancel_policy():
    out = kb.query("CHANGE_CANCEL", "hủy vé")
    assert "6 tiếng" in out and "4 tiếng" in out and "3 ngày" in out
    assert "[CẦN ĐIỀN" not in out


def test_kb_returns_real_content_without_placeholders():
    out = kb.query("TICKET_BOOKING", "cọc vé Tết")
    assert "30/12/2026" in out and "cọc 380.000đ" in out and "cọc 550.000đ" in out
    assert "[CẦN ĐIỀN" not in out
    assert "Ngã 4 Thủ Đức" in out and "Bến xe Vũng Tàu" in out  # điểm đón dọc đường
    assert "Chuyến 20h00: Văn phòng Q1 có mặt 19h45" in out and "264 Mai Chí Thọ" in out  # giờ có mặt ở SG


def test_kb_unknown_category():
    assert kb.query("XYZ", "?").startswith("KB_ERROR")


# ---------------- Vòng trả lời ----------------
def test_simple_reply_and_history_saved(store):
    client = FakeClient([text("Dạ em chào anh/chị ạ!")])
    agent = Agent(store, client)
    assert agent.reply("fb:1", "FB_INBOX", "alo") == "Dạ em chào anh/chị ạ!"
    msgs = store.load_messages("fb:1")
    assert msgs[0]["role"] == "user" and "[Kênh: FB_INBOX" in msgs[0]["content"]
    assert msgs[1]["role"] == "assistant"


def test_kb_tool_result_is_sent_back(store):
    client = FakeClient([
        tool("query_knowledge_base", {"category": "TICKET_BOOKING", "question": "giá vé"}),
        text("Dạ giá vé 330.000đ ạ."),
    ])
    agent = Agent(store, client)
    assert "330.000đ" in agent.reply("fb:2", "FB_INBOX", "giá vé sao em")
    tool_result = client.calls[1][-1]["content"][0]
    assert tool_result["type"] == "tool_result" and "330.000" in tool_result["content"]


def test_handoff_pauses_bot(store):
    client = FakeClient([
        tool("handoff_to_human", {
            "reason_code": "COMPLAINT", "priority": "HIGH",
            "customer_phone": "0901234567", "booking_code": "", "summary": "Khách báo xe trễ 2 tiếng",
        }),
        text("Dạ em xin lỗi anh/chị, em đã chuyển điều hành ạ."),
    ])
    agent = Agent(store, client)
    assert "xin lỗi" in agent.reply("zalo:9", "ZALO_OA", "xe trễ quá vậy")
    assert store.is_paused("zalo:9")
    assert agent.reply("zalo:9", "ZALO_OA", "alo") is None  # nhân viên xử lý, bot im
    h = store.list_handoffs()[0]
    assert h["reason_code"] == "COMPLAINT" and h["customer_phone"] == "0901234567" and h["booking_code"] is None
    store.resume("zalo:9")
    assert not store.is_paused("zalo:9") and store.list_handoffs() == []


def test_refusal_hands_off_and_does_not_save_partial_turn(store):
    client = FakeClient([Resp([], "refusal")])
    agent = Agent(store, client)
    assert agent.reply("fb:3", "FB_INBOX", "...") == MSG_SYSTEM_ERROR
    assert store.load_messages("fb:3") == []
    assert not store.is_paused("fb:3") and store.list_handoffs()[0]["reason_code"] == "API_ERROR"


def test_too_many_tool_rounds_hands_off(store):
    loop = [tool("query_knowledge_base", {"category": "TICKET_BOOKING", "question": "x"}, f"t{i}") for i in range(MAX_TOOL_ROUNDS)]
    agent = Agent(store, FakeClient(loop))
    assert agent.reply("fb:4", "FB_INBOX", "x") == MSG_SYSTEM_ERROR
    assert store.load_messages("fb:4") == []


# ---------------- Facebook ----------------
def test_fb_signature(monkeypatch):
    monkeypatch.setattr(config, "FB_APP_SECRET", "s3cret")
    body = b'{"object":"page"}'
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert facebook.verify_signature(body, sig)
    assert not facebook.verify_signature(body, "sha256=deadbeef")
    assert not facebook.verify_signature(body, None)


def test_fb_parse_message_comment_and_staff_echo(monkeypatch):
    monkeypatch.setattr(config, "FB_PAGE_ID", "PAGE")
    payload = {"object": "page", "entry": [{
        "messaging": [
            {"sender": {"id": "U1"}, "recipient": {"id": "PAGE"}, "message": {"mid": "m1", "text": "còn vé ko"}},
            {"sender": {"id": "PAGE"}, "recipient": {"id": "U2"}, "message": {"mid": "m2", "text": "hi", "is_echo": True}},
            {"sender": {"id": "PAGE"}, "recipient": {"id": "U3"},
             "message": {"mid": "m3", "text": "bot", "is_echo": True, "metadata": facebook.BOT_METADATA}},
        ],
        "changes": [
            {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "C1",
                                        "from": {"id": "U4"}, "message": "giá vé tết?"}},
            {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "C2",
                                        "from": {"id": "PAGE"}, "message": "page tự bình luận"}},
        ],
    }]}
    evs = facebook.parse_events(payload)
    assert [e["type"] for e in evs] == ["message", "staff_reply", "comment"]
    assert evs[1]["user_id"] == "U2" and evs[2]["comment_id"] == "C1"


def test_public_comment_reply_never_contains_phone():
    for _ in range(20):
        assert not facebook._PHONE_RE.search(facebook.safe_public_text())
    assert facebook._PHONE_RE.search("gọi 0901 234 567 nhé")


def test_fb_webhook_end_to_end(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main

    monkeypatch.setattr(config, "FB_APP_SECRET", "s3cret")
    monkeypatch.setattr(config, "FB_PAGE_ID", "PAGE")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "e2e.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([text("Dạ em chào anh/chị ạ!")])))
    sent = []
    monkeypatch.setattr(facebook, "send_message", lambda psid, t, page_id="": sent.append((psid, t)))

    body = json.dumps({"object": "page", "entry": [{"messaging": [
        {"sender": {"id": "U1"}, "recipient": {"id": "PAGE"}, "message": {"mid": "m1", "text": "alo"}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    c = TestClient(main.app)
    r = c.post("/webhook/facebook", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    assert r.status_code == 200 and sent == [("U1", "Dạ em chào anh/chị ạ!")]
    # Facebook gửi lại cùng sự kiện => không trả lời lần hai
    c.post("/webhook/facebook", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    assert len(sent) == 1
    # Sai chữ ký => từ chối
    assert c.post("/webhook/facebook", content=body, headers={"X-Hub-Signature-256": "sha256=x"}).status_code == 403


# ---------------- Zalo ----------------
def test_zalo_signature_and_parse(monkeypatch):
    monkeypatch.setattr(config, "ZALO_VERIFY_SIGNATURE", True)
    monkeypatch.setattr(config, "ZALO_APP_ID", "APP")
    monkeypatch.setattr(config, "ZALO_OA_SECRET", "OASEC")
    payload = {"event_name": "user_send_text", "timestamp": "1700000000000",
               "sender": {"id": "Z1"}, "message": {"msg_id": "z1", "text": "đặt vé"}}
    raw = json.dumps(payload).encode()
    mac = hashlib.sha256(("APP" + raw.decode() + "1700000000000" + "OASEC").encode()).hexdigest()
    assert zalo.verify_signature(raw, "mac=" + mac)
    assert not zalo.verify_signature(raw, "mac=abc")
    evs = zalo.parse_events(payload)
    assert evs == [{"type": "message", "event_id": "zalo:z1", "user_id": "Z1", "text": "đặt vé"}]
    assert zalo.parse_events({"event_name": "follow"}) == []


# ---------------- Gửi thông tin thanh toán ----------------
def test_payment_message_format():
    from app import payment
    msg = payment.build_message(660000)
    assert "thanh toán giúp em 660.000đ ạ" in msg and "SỐ ĐIỆN THOẠI ĐẶT VÉ" in msg


def test_admin_send_payment(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main

    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://bot.example.vn/")
    sent = []
    monkeypatch.setattr(facebook, "send_image", lambda u, url, page_id="": sent.append(("img", u, url)))
    monkeypatch.setattr(facebook, "send_message", lambda u, t, page_id="": sent.append(("txt", u, t)))
    c = TestClient(main.app)
    assert c.post("/admin/send-payment/fb:U1", json={"amount": 660000}).status_code == 401
    r = c.post("/admin/send-payment/fb:U1", json={"amount": 660000}, headers={"X-Admin-Token": "pw"})
    assert r.status_code == 200
    assert sent[0][:2] == ("img", "U1") and sent[0][2].endswith("thong_tin_chuyen_khoan.jpg")  # tải thẳng file lên
    assert sent[1][0] == "txt" and "660.000đ" in sent[1][2]
    assert c.get("/static/thong_tin_chuyen_khoan.jpg").status_code == 200
    bad = c.post("/admin/send-payment/fbc:C1", json={"amount": 1}, headers={"X-Admin-Token": "pw"})
    assert bad.status_code == 400


def test_zalo_image_payload(monkeypatch, tmp_path):
    client = zalo.ZaloClient(Store(str(tmp_path / "z.db")))
    captured = {}
    monkeypatch.setattr(client, "_token", lambda: "tok")

    class R:
        def json(self):
            return {"error": 0}

    def fake_post(url, headers, json, timeout):
        captured.update(json)
        return R()

    monkeypatch.setattr(zalo.httpx, "post", fake_post)
    client.send_image("Z1", "https://x/y.jpg")
    el = captured["message"]["attachment"]["payload"]["elements"][0]
    assert captured["recipient"] == {"user_id": "Z1"} and el == {"media_type": "image", "url": "https://x/y.jpg"}


# ---------------- Xác nhận thanh toán ----------------
def test_confirm_templates():
    from app import confirm
    assert confirm.pick_template(2, False) is confirm.STANDARD
    assert confirm.pick_template(4, False) is confirm.GROUP
    assert confirm.pick_template(10, True) is confirm.NO_CHANGE
    assert "6 tiếng" in confirm.STANDARD and "03 ngày" in confirm.GROUP and "Không hỗ trợ đổi, hủy vé" in confirm.NO_CHANGE
    for t in (confirm.STANDARD, confirm.GROUP, confirm.NO_CHANGE):
        assert t.startswith("Vé đã được cập nhật thanh toán thành công") and len(t) < 1900
    assert confirm.ticket_note(" 09:35 30/11/2026 ") == "MB_09:35 30/11/2026"


def test_admin_confirm_paid(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main
    from app import confirm

    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append((u, t)))
    c = TestClient(main.app)
    r = c.post("/admin/confirm-paid/zalo:Z1", json={"tickets": 5, "transaction_time": "09:35 30/11/2026"},
               headers={"X-Admin-Token": "pw"})
    assert r.status_code == 200 and r.json()["ghi_chu_ve"] == "MB_09:35 30/11/2026"
    assert sent == [("Z1", confirm.GROUP)]


def test_image_while_paused_notifies_staff(monkeypatch, tmp_path):
    import app.main as main

    monkeypatch.setattr(main, "store", Store(str(tmp_path / "p.db")))
    main.store.pause("zalo:Z9")
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([])))
    alerts = []
    monkeypatch.setattr(main, "notify_staff", lambda t: alerts.append(t))
    evs = zalo.parse_events({"event_name": "user_send_image", "sender": {"id": "Z9"}, "message": {"msg_id": "i1"}})
    main.handle_zalo_event(evs[0])
    assert len(alerts) == 1 and "zalo:Z9" in alerts[0] and "chuyển khoản" in alerts[0]


def test_invoice_request_notifies_without_pausing(store, monkeypatch):
    import app.agent as agent_mod
    alerts = []
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: alerts.append(t))
    client = FakeClient([
        tool("handoff_to_human", {
            "reason_code": "INVOICE_REQUEST", "priority": "NORMAL", "customer_phone": "0901234567",
            "booking_code": "", "summary": "Xuất hóa đơn: Nguyễn Thị B, sinh 1990, đi 05/12, Zalo 0901234567",
        }),
        text("Dạ em đã chuyển thông tin xuất hóa đơn ạ."),
        text("Dạ còn gì em hỗ trợ thêm ạ?"),
    ])
    agent = Agent(store, client)
    agent.reply("zalo:H1", "ZALO_OA", "xuất hóa đơn giúp chị")
    assert not store.is_paused("zalo:H1")
    assert "nhóm Zalo XUẤT HÓA ĐƠN" in alerts[0] and "Xuất hóa đơn" in alerts[0]
    assert agent.reply("zalo:H1", "ZALO_OA", "cảm ơn em") == "Dạ còn gì em hỗ trợ thêm ạ?"


def test_admin_page_served():
    from fastapi.testclient import TestClient
    import app.main as main
    r = TestClient(main.app).get("/admin")
    assert r.status_code == 200 and "Điều hành Phúc An" in r.text


def test_zalo_domain_verification(monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main
    c = TestClient(main.app)
    monkeypatch.setattr(config, "ZALO_SITE_VERIFICATION", "")
    assert c.get("/").status_code == 200 and "zalo-platform" not in c.get("/").text
    assert c.get("/zalo_verifierABC123.html").status_code == 404
    monkeypatch.setattr(config, "ZALO_SITE_VERIFICATION", "ABC123")
    assert 'content="ABC123"' in c.get("/").text
    assert '<meta name="zalo-platform-site-verification" content="ABC123"' in c.get("/").text
    assert 'content="ABC123"' in c.get("/zalo_verifierABC123.html").text
    assert c.get("/zalo_verifierXYZ.html").status_code == 404


# ---------------- Bản chạy bằng OpenAI ----------------
from types import SimpleNamespace as NS


def oa_text(t, finish="stop"):
    return NS(choices=[NS(finish_reason=finish, message=NS(content=t, tool_calls=None, refusal=None))])


def oa_tool(name, args, tid="call_1"):
    tc = NS(id=tid, type="function", function=NS(name=name, arguments=json.dumps(args, ensure_ascii=False)))
    return NS(choices=[NS(finish_reason="tool_calls", message=NS(content=None, tool_calls=[tc], refusal=None))])


class FakeOpenAI:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        outer = self

        class _Completions:
            def create(self, **kw):
                outer.calls.append(json.loads(json.dumps(kw["messages"])))
                return outer.script.pop(0)

        self.chat = NS(completions=_Completions())


def test_openai_agent_kb_and_handoff(store):
    from app.agent_openai import OpenAIAgent
    client = FakeOpenAI([
        oa_tool("query_knowledge_base", {"category": "TICKET_BOOKING", "question": "giá vé"}),
        oa_text("Dạ xe 32 giường 330.000đ ạ."),
        oa_text("Dạ xe 32 giường 330.000đ ạ.\n\nAnh/chị đi ngày nào ạ?"),  # hệ thống bắt thêm bước tiếp theo
        oa_tool("handoff_to_human", {"reason_code": "CUSTOMER_REQUEST", "priority": "NORMAL",
                                     "customer_phone": "0901234567", "booking_code": "", "summary": "Đặt 1 vé"}),
        oa_text("Dạ em đã chuyển điều hành ạ."),
    ])
    agent = OpenAIAgent(store, client)
    assert agent.reply("zalo:O1", "ZALO_OA", "giá vé?") == "Dạ xe 32 giường 330.000đ ạ.\n\nAnh/chị đi ngày nào ạ?"
    sent = client.calls[1]
    assert sent[0]["role"] == "system"
    assert sent[-2]["tool_calls"][0]["function"]["name"] == "query_knowledge_base"
    assert sent[-1]["role"] == "tool" and "330.000đ" in sent[-1]["content"]
    agent.reply("zalo:O1", "ZALO_OA", "đặt giúp em")
    assert store.is_paused("zalo:O1")
    # lịch sử OpenAI lưu riêng, không lẫn với lịch sử Claude
    assert store.load_messages("zalo:O1") == [] and len(store.load_messages("openai|zalo:O1")) == 8


def test_openai_agent_refusal_and_api_error(store):
    import openai
    from app.agent_openai import OpenAIAgent
    agent = OpenAIAgent(store, FakeOpenAI([oa_text(None, finish="content_filter")]))
    assert agent.reply("fb:O2", "FB_INBOX", "x") == MSG_SYSTEM_ERROR and not store.is_paused("fb:O2")

    class Boom:
        chat = NS(completions=NS(create=lambda **kw: (_ for _ in ()).throw(
            openai.APIConnectionError(request=__import__("httpx").Request("POST", "https://x")))))
    agent2 = OpenAIAgent(store, Boom())
    assert agent2.reply("fb:O3", "FB_INBOX", "x") == MSG_SYSTEM_ERROR


def test_openai_real_sdk_request_shape(store, monkeypatch):
    """Dùng SDK OpenAI thật với transport giả để chắc request gửi đi đúng định dạng."""
    import httpx
    import openai
    from app.agent_openai import OpenAIAgent
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-test")
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={
            "id": "c1", "object": "chat.completion", "created": 1, "model": "gpt-test",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "Dạ em chào anh/chị ạ!"}}],
        })

    client = openai.OpenAI(api_key="sk-test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert OpenAIAgent(store, client).reply("cli:O4", "FB_INBOX", "alo") == "Dạ em chào anh/chị ạ!"
    b = seen["body"]
    assert b["model"] == "gpt-test" and b["messages"][0]["role"] == "system"
    fn = b["tools"][0]["function"]
    assert fn["name"] == "query_knowledge_base" and fn["strict"] is True
    assert fn["parameters"]["additionalProperties"] is False


def test_create_agent_picks_provider(store, monkeypatch):
    from app.agent import create_agent
    from app.agent_openai import OpenAIAgent
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(config, "PROVIDER", "openai")
    assert isinstance(create_agent(store), OpenAIAgent)
    monkeypatch.setattr(config, "PROVIDER", "claude")
    assert type(create_agent(store)) is Agent


def test_routes_and_fixed_pickups_only():
    out = kb.query("TICKET_BOOKING", "đón tận nhà được không")
    assert "Sài Gòn ⇄ Nha Trang (tuyến chính)" in out and "Vũng Tàu ⇄ Nha Trang (tuyến chính)" in out
    assert "KHÔNG đón tận nhà" in out and "5–7 km" not in out and "Ngã 4 67" in out
    assert "TRUNG CHUYỂN" in out and "94 Lê Hồng Phong" in out and "VĂN PHÒNG CHÍNH" in out
    assert "BÁO TÀI XẾ KHI LÊN XE" in out


def test_polite_prefix_in_fixed_messages():
    from app.agent import MSG_SYSTEM_ERROR
    from app.prompt import SYSTEM_PROMPT
    texts = [MSG_SYSTEM_ERROR, *facebook.PUBLIC_COMMENT_REPLIES]
    assert all(t.startswith("Dạ ") and "Dạ thưa" not in t for t in texts)
    assert 'mở đầu bằng "Dạ"' in SYSTEM_PROMPT and 'KHÔNG dùng "Dạ thưa"' in SYSTEM_PROMPT


# ---------------- Phiếu đặt vé ----------------
BOOKING = {
    "customer_name": "Nguyễn Văn A", "birth_year": "1990", "customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang",
    "travel_date": "31/12/2026", "departure_time": "20h00", "vehicle_type": "Xe VIP - phòng đôi",
    "rooms": "1", "adults": "2", "children": "", "pickup_point": "Ngã 4 Thủ Đức",
    "dropoff_point": "", "estimated_price": "700.000đ", "is_tet_deposit": False,
    "invoice_needed": False, "notes": "",
}


def test_booking_request_creates_ticket_and_pauses(store, monkeypatch):
    import app.agent as agent_mod
    alerts = []
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: alerts.append(t))
    client = FakeClient([tool("submit_booking_request", BOOKING), text("Dạ em đã gửi điều hành ạ.")])
    agent = Agent(store, client)
    agent.reply("zalo:B1", "ZALO_OA", "ok chốt giúp em")
    assert store.is_paused("zalo:B1")
    h = store.list_handoffs()[0]
    assert h["reason_code"] == "BOOKING_REQUEST" and h["details"]["pickup_point"] == "Ngã 4 Thủ Đức"
    assert "Sài Gòn → Nha Trang" in h["summary"] and "2 người lớn" in h["summary"]
    assert "📋 PHIẾU ĐẶT VÉ" in alerts[0] and "Loại xe: Xe VIP - phòng đôi" in alerts[0]
    assert "Năm sinh: 1990" in alerts[0] and "Nguyễn Văn A (1990) 0901234567" in h["summary"]
    assert "Cọc Tết" not in alerts[0]  # trường False không hiện
    assert "CHƯA được xác nhận" in client.calls[1][-1]["content"][0]["content"]


def test_booking_request_openai(store):
    from app.agent_openai import OpenAIAgent
    agent = OpenAIAgent(store, FakeOpenAI([oa_tool("submit_booking_request", BOOKING), oa_text("Dạ em đã gửi ạ.")]))
    agent.reply("fb:B2", "FB_INBOX", "chốt")
    assert store.is_paused("fb:B2") and store.list_handoffs()[0]["details"]["rooms"] == "1"


def test_old_database_is_upgraded(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE handoffs (id INTEGER PRIMARY KEY AUTOINCREMENT, conv_key TEXT NOT NULL,
        channel TEXT NOT NULL, reason_code TEXT NOT NULL, priority TEXT NOT NULL, customer_phone TEXT,
        booking_code TEXT, summary TEXT NOT NULL, created_at REAL NOT NULL, resolved INTEGER NOT NULL DEFAULT 0)""")
    db.execute("INSERT INTO handoffs (conv_key, channel, reason_code, priority, summary, created_at) "
               "VALUES ('fb:1','FB_INBOX','COMPLAINT','HIGH','cũ',1)")
    db.commit(); db.close()
    s = Store(path)
    assert s.list_handoffs()[0]["details"] is None
    s.add_handoff("fb:2", "FB_INBOX", {"reason_code": "BOOKING_REQUEST", "summary": "mới"}, {"route": "x"})
    assert s.list_handoffs()[0]["details"] == {"route": "x"}


# ---------------- Đọc ảnh chuyển khoản ----------------
def test_receipt_note_and_json_parsing():
    from app import receipt
    assert receipt.note_from({"time": "09:35", "date": "30/11/2026"}) == "MB_09:35 30/11/2026"
    assert receipt.note_from({"time": "", "date": ""}) == ""
    assert receipt._parse_json('Kết quả: {"is_receipt": true, "amount": "700.000đ"} xong')["amount"] == "700.000đ"
    assert receipt._parse_json("không phải json") is None


def test_read_receipt_with_fake_model(monkeypatch):
    from app import receipt
    monkeypatch.setattr(receipt, "download", lambda url: (b"img", "image/jpeg"))
    monkeypatch.setattr(config, "PROVIDER", "openai")
    monkeypatch.setattr(receipt, "_ask_openai", lambda d, m: json.dumps({
        "is_receipt": True, "amount": "700.000đ", "time": "09:35", "date": "30/11/2026",
        "content": "0901234567", "receiver": "NGUYEN THI PHUONG DUNG", "receiver_account": "0978253953",
        "receiver_bank": "MB Bank", "bank": "Vietcombank"}))
    info = receipt.read_receipt("https://x/img.jpg")
    assert info["note"] == "MB_09:35 30/11/2026" and info["content"] == "0901234567"
    assert info["account_check"] == "OK"
    monkeypatch.setattr(receipt, "_ask_openai", lambda d, m: '{"is_receipt": false}')
    assert receipt.read_receipt("https://x/img.jpg") is None


def test_receipt_image_flow_zalo(monkeypatch, tmp_path):
    import app.main as main
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "r.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([])))  # không được gọi tới AI
    monkeypatch.setattr(main.receipt, "read_receipt", lambda url: {
        "amount": "700.000đ", "time": "09:35", "date": "30/11/2026", "content": "0901234567",
        "receiver": "", "receiver_account": "", "receiver_bank": "", "bank": "MB",
        "note": "MB_09:35 30/11/2026", "account_check": "SAI",
        "account_check_text": "⚠️ KHÔNG KHỚP tài khoản nhà xe: số tài khoản."})
    alerts, sent = [], []
    monkeypatch.setattr(main, "notify_staff", lambda t: alerts.append(t))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append((u, t)))
    ev = zalo.parse_events({"event_name": "user_send_image", "sender": {"id": "Z5"},
                            "message": {"msg_id": "i5", "attachments": [{"payload": {"url": "https://x/a.jpg"}}]}})[0]
    assert ev["image_url"] == "https://x/a.jpg"
    main.handle_zalo_event(ev)
    assert sent == [("Z5", main.RECEIPT_ACK)]
    assert "📝 Ghi chú vé: MB_09:35 30/11/2026" in alerts[0] and "Số tiền: 700.000đ" in alerts[0]
    h = main.store.list_handoffs()[0]
    assert h["reason_code"] == "PAYMENT_PROOF" and h["details"]["note"] == "MB_09:35 30/11/2026"
    assert h["priority"] == "URGENT" and h["summary"].startswith("🚨 CHUYỂN KHOẢN KHÔNG KHỚP: SAI TÀI KHOẢN NHẬN")
    assert "⚠️ KHÔNG KHỚP" in alerts[0]
    assert main.store.is_paused("zalo:Z5")


def test_non_receipt_image_falls_back(monkeypatch, tmp_path):
    import app.main as main
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "n.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([text("Dạ em xem ảnh rồi ạ.")])))
    monkeypatch.setattr(main.receipt, "read_receipt", lambda url: None)
    sent = []
    monkeypatch.setattr(facebook, "send_message", lambda u, t, page_id="": sent.append(t))
    payload = {"object": "page", "entry": [{"messaging": [{"sender": {"id": "U7"}, "recipient": {"id": "P"},
               "message": {"mid": "m7", "attachments": [{"type": "image", "payload": {"url": "https://x/b.jpg"}}]}}]}]}
    ev = facebook.parse_events(payload)[0]
    assert ev["image_url"] == "https://x/b.jpg"
    main.handle_fb_event(ev)
    assert sent == []  # chỉ gửi ảnh, không phải biên lai => bot im, nhân viên xem


def test_burst_messages_merged_into_one_reply():
    import threading as _th
    import app.main as main
    old = config.MESSAGE_DEBOUNCE_SECONDS
    config.MESSAGE_DEBOUNCE_SECONDS = 0.3
    try:
        out = []
        ts = [_th.Thread(target=lambda t=t: out.append(main.collect_burst("zalo:B1", t)))
              for t in ("cho 2 vé tối nay", main.IMAGE_MARK, "sg đi nha trang")]
        for t in ts:
            t.start()
            __import__("time").sleep(0.05)
        for t in ts:
            t.join()
    finally:
        config.MESSAGE_DEBOUNCE_SECONDS = old
    merged = [o for o in out if o]
    assert len(merged) == 1 and out.count(None) == 2
    assert "cho 2 vé tối nay" in merged[0] and "sg đi nha trang" in merged[0] and main.IMAGE_MARK in merged[0]


def test_check_receiver_cases():
    from app.receipt import check_receiver
    ok = check_receiver({"receiver": "Nguyễn Thị Phương Dung", "receiver_account": "0978 253 953", "receiver_bank": "MBBank"})
    assert ok[0] == "OK"
    masked = check_receiver({"receiver": "NGUYEN THI PHUONG DUNG", "receiver_account": "****3953", "receiver_bank": ""})
    assert masked[0] == "OK"
    wrong = check_receiver({"receiver": "TRAN VAN B", "receiver_account": "123456789", "receiver_bank": "ACB"})
    assert wrong[0] == "SAI" and "tên người nhận" in wrong[1] and "0978253953" in wrong[1]
    assert check_receiver({"receiver": "", "receiver_account": "", "receiver_bank": ""})[0] == "KHONG_RO"


def test_zalo_verifier_file_from_static(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "zalo_verifierXYZ789.html").write_text("<html>noi dung tu Zalo</html>", encoding="utf-8")
    c = TestClient(main.app)
    r = c.get("/zalo_verifierXYZ789.html")
    assert r.status_code == 200 and "noi dung tu Zalo" in r.text
    assert c.get("/zalo_verifier..%2Fsecret.html").status_code == 404


def test_zalo_webhook_bad_signature_returns_200_but_ignored(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ZALO_VERIFY_SIGNATURE", True)
    monkeypatch.setattr(config, "ZALO_OA_SECRET", "")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "w.db")))
    called = []
    monkeypatch.setattr(main, "handle_zalo_event", lambda ev: called.append(ev))
    c = TestClient(main.app)
    body = {"event_name": "user_send_text", "sender": {"id": "Z1"}, "message": {"msg_id": "1", "text": "hi"}}
    r = c.post("/webhook/zalo", json=body)
    assert r.status_code == 200 and r.json().get("ignored") is True and called == []
    assert c.post("/webhook/zalo", content=b"", headers={"Content-Type": "application/json"}).status_code == 200
    monkeypatch.setattr(config, "ZALO_VERIFY_SIGNATURE", False)
    assert c.post("/webhook/zalo", json=body).status_code == 200 and len(called) == 1


def test_privacy_page():
    from fastapi.testclient import TestClient
    import app.main as main
    c = TestClient(main.app)
    for path in ("/privacy", "/chinh-sach-bao-mat"):
        r = c.get(path)
        assert r.status_code == 200 and "Chính sách quyền riêng tư" in r.text and "xóa dữ liệu" in r.text and "Data deletion" in r.text.replace("data deletion", "Data deletion")


def test_two_facebook_pages_use_own_tokens(monkeypatch, tmp_path):
    import app.main as main
    monkeypatch.setattr(config, "FB_PAGES", {"P1": "TOKEN_ONE", "P2": "TOKEN_TWO"})
    monkeypatch.setattr(config, "FB_PAGE_ACCESS_TOKEN", "")
    assert config.fb_token("P2") == "TOKEN_TWO" and config.fb_token("") == "TOKEN_ONE"
    used = []

    class R:
        status_code = 200
        text = ""

        def raise_for_status(self):
            pass

    monkeypatch.setattr(facebook.httpx, "post", lambda url, params, json, timeout: (used.append((url, params["access_token"])), R())[1])
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "p.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([text("Dạ chào anh/chị ạ."), text("Dạ em nhắn riêng ạ.")])))
    payload = {"object": "page", "entry": [
        {"id": "P2", "messaging": [{"sender": {"id": "U9"}, "recipient": {"id": "P2"}, "message": {"mid": "m9", "text": "alo"}}]},
        {"id": "P1", "changes": [
            {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "C9", "from": {"id": "U8"}, "message": "giá?"}},
            {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "C10", "from": {"id": "P2"}, "message": "page 2 tự bình luận"}},
        ]},
    ]}
    evs = facebook.parse_events(payload)
    assert [(e["type"], e["page_id"]) for e in evs] == [("message", "P2"), ("comment", "P1")]
    for ev in evs:
        main.handle_fb_event(ev)
    assert [t for _, t in used] == ["TOKEN_TWO", "TOKEN_ONE", "TOKEN_ONE"]
    assert main.store.get_kv("fbpage:U9") == "P2"


def test_pay_on_board_and_nga4_vung_tau_alias():
    assert "lên xe rồi mới thanh toán" in kb.query("CHANGE_CANCEL", "lên xe thanh toán được không")
    assert "Ngã 4 Vũng Tàu" in kb.query("TICKET_BOOKING", "đón ngã 4 vũng tàu")


def test_openai_short_reply_settings(store, monkeypatch):
    import httpx
    import openai
    from app.agent_openai import OpenAIAgent
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-5-mini")
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 1, "model": "gpt-5-mini",
                                         "choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": "Dạ được ạ."}}]})

    client = openai.OpenAI(api_key="sk-test", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    OpenAIAgent(store, client).reply("cli:V", "ZALO_OA", "lên xe trả tiền được ko")
    assert seen["body"]["verbosity"] == "low" and seen["body"]["reasoning_effort"] == "low"
    from app.prompt import SYSTEM_PROMPT
    assert "NGẮN và ĐÚNG TRỌNG TÂM" in SYSTEM_PROMPT


def test_invoice_followup_notifies_without_pausing(store, monkeypatch):
    import app.agent as agent_mod
    alerts = []
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: alerts.append(t))
    client = FakeClient([
        tool("handoff_to_human", {"reason_code": "INVOICE_FOLLOWUP", "priority": "HIGH", "customer_phone": "0901234567",
                                  "booking_code": "", "summary": "Khách chưa nhận hóa đơn đã báo xuất"}),
        text("Dạ em đã báo nhân viên gửi hóa đơn qua Zalo cho anh/chị ạ."),
    ])
    Agent(store, client).reply("zalo:H2", "ZALO_OA", "chị chưa nhận được hóa đơn")
    assert not store.is_paused("zalo:H2")
    assert "Khách lấy hóa đơn" in alerts[0] and "nhóm Zalo XUẤT HÓA ĐƠN" in alerts[0] and "Gửi file" in alerts[0]
    from app.prompt import SYSTEM_PROMPT
    assert "HỌ VÀ TÊN + NĂM SINH + SỐ ĐIỆN THOẠI" in SYSTEM_PROMPT and "INVOICE_FOLLOWUP" in SYSTEM_PROMPT


def test_invoice_same_day_rule():
    from app.prompt import SYSTEM_PROMPT
    assert "chỉ xuất TRONG NGÀY" in SYSTEM_PROMPT and "đồng ý xuất hóa đơn ngày hôm nay" in SYSTEM_PROMPT
    assert '"Dạ em xác nhận ạ."' in SYSTEM_PROMPT
    assert "NGÀY HÔM NAY nếu khách đồng ý" in kb.query("CHANGE_CANCEL", "xuất hóa đơn hôm qua")


def test_invoice_followup_checked_first():
    from app.prompt import SYSTEM_PROMPT
    a = SYSTEM_PROMPT.index("(A) LẤY HÓA ĐƠN ĐÃ XUẤT")
    b = SYSTEM_PROMPT.index("(B) MUỐN XUẤT HÓA ĐƠN MỚI")
    assert a < b and "KHÔNG hỏi ngày đi" in SYSTEM_PROMPT


def test_admin_send_file_zalo_and_fb(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "f.db")))
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_file", lambda u, n, c: sent.append(("zfile", u, n, len(c))))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append(("ztxt", u, t)))
    monkeypatch.setattr(facebook, "send_file", lambda u, n, c, m, page_id="": sent.append(("ffile", u, n, page_id)))
    monkeypatch.setattr(facebook, "send_message", lambda u, t, page_id="": sent.append(("ftxt", u, t)))
    main.store.set_kv("fbpage:U1", "P2")
    c = TestClient(main.app)
    f = {"file": ("hoa_don.pdf", b"%PDF-1.4 test", "application/pdf")}
    assert c.post("/admin/send-file/zalo:Z1", files=f).status_code == 401
    r = c.post("/admin/send-file/zalo:Z1", files=f, headers={"X-Admin-Token": "pw"})
    assert r.status_code == 200 and sent[0] == ("zfile", "Z1", "hoa_don.pdf", 13) and sent[1][0] == "ztxt"
    r = c.post("/admin/send-file/fb:U1", files=f, data={"message": "Dạ hóa đơn của anh ạ"}, headers={"X-Admin-Token": "pw"})
    assert r.status_code == 200 and sent[2] == ("ffile", "U1", "hoa_don.pdf", "P2") and sent[3][2] == "Dạ hóa đơn của anh ạ"
    empty = {"file": ("x.pdf", b"", "application/pdf")}
    assert c.post("/admin/send-file/zalo:Z1", files=empty, headers={"X-Admin-Token": "pw"}).status_code == 400


def test_zalo_send_file_payload(monkeypatch, tmp_path):
    client = zalo.ZaloClient(Store(str(tmp_path / "z2.db")))
    monkeypatch.setattr(client, "_token", lambda: "tok")
    calls = []

    class R:
        def __init__(self, d): self.d = d
        def json(self): return self.d

    def fake_post(url, headers, timeout, json=None, files=None):
        calls.append((url, json, files))
        return R({"error": 0, "data": {"token": "FILETOKEN"}} if files else {"error": 0})

    monkeypatch.setattr(zalo.httpx, "post", fake_post)
    client.send_file("Z1", "hd.pdf", b"%PDF")
    assert calls[0][0] == zalo.UPLOAD_FILE_URL and calls[0][2]["file"][0] == "hd.pdf"
    assert calls[1][1]["message"] == {"attachment": {"type": "file", "payload": {"token": "FILETOKEN"}}}


def _pdf_with_text(text: str) -> bytes:
    """Tạo file PDF tối giản có chữ, để thử đọc SĐT trong nội dung."""
    stream = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out)); out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    x = len(out)
    out += f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF".encode()
    return out


def test_find_phones_in_filename_and_pdf():
    from app.invoice_files import find_phones
    from app.store import normalize_phone
    assert normalize_phone("+84 901 234 567") == "0901234567" and normalize_phone("123") == ""
    assert find_phones("HD_Nguyen Van A_0901.234.567.pdf", b"") == ["0901234567"]
    assert find_phones("hoadon.pdf", _pdf_with_text("Khach hang: Tran B  SDT: 0912345678")) == ["0912345678"]
    assert find_phones("hoadon.pdf", _pdf_with_text("khong co so")) == []


def test_admin_send_file_by_phone(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "bp.db")))
    main.store.add_handoff("zalo:Z77", "ZALO_OA", {"reason_code": "INVOICE_FOLLOWUP", "customer_phone": "0901 234 567", "summary": "x"})
    main.store.add_handoff("fb:U88", "FB_INBOX", {"reason_code": "BOOKING_REQUEST", "summary": "y"}, {"customer_phone": "+84912345678"})
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_file", lambda u, n, c: sent.append(("z", u, n)))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: None)
    monkeypatch.setattr(facebook, "send_file", lambda u, n, c, m, page_id="": sent.append(("f", u, n)))
    monkeypatch.setattr(facebook, "send_message", lambda u, t, page_id="": None)
    c = TestClient(main.app)
    h = {"X-Admin-Token": "pw"}
    r = c.post("/admin/send-file-by-phone", files={"file": ("HD_0901234567.pdf", b"%PDF-1.4", "application/pdf")}, headers=h)
    assert r.status_code == 200 and r.json()["conv_key"] == "zalo:Z77" and sent[-1] == ("z", "Z77", "HD_0901234567.pdf")
    r = c.post("/admin/send-file-by-phone", files={"file": ("hd.pdf", _pdf_with_text("SDT 0912345678"), "application/pdf")}, headers=h)
    assert r.status_code == 200 and r.json()["conv_key"] == "fb:U88"
    r = c.post("/admin/send-file-by-phone", files={"file": ("hd.pdf", b"%PDF-1.4", "application/pdf")},
               data={"phone": "0999999999"}, headers=h)
    assert r.status_code == 404 and "0999999999" in r.json()["detail"]
    r = c.post("/admin/send-file-by-phone", files={"file": ("hd.pdf", b"%PDF-1.4", "application/pdf")}, headers=h)
    assert r.status_code == 400


def test_admin_find_customer(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "fc.db")))
    main.store.add_handoff("zalo:Z5", "ZALO_OA", {"reason_code": "BOOKING_REQUEST", "customer_phone": "0901234567",
                                                  "summary": "Đặt vé"}, {"customer_name": "Nguyễn Văn A"})
    c = TestClient(main.app)
    h = {"X-Admin-Token": "pw"}
    r = c.post("/admin/find-customer", files={"file": ("HD_0901234567.pdf", b"%PDF", "application/pdf")}, headers=h)
    assert r.status_code == 200 and r.json()["conv_key"] == "zalo:Z5" and r.json()["name"] == "Nguyễn Văn A"
    assert c.post("/admin/find-customer", data={"phone": "0901 234 567"}, headers=h).json()["channel"] == "zalo"
    assert c.post("/admin/find-customer", data={"phone": "0999999999"}, headers=h).status_code == 404
    assert c.post("/admin/find-customer", files={"file": ("x.pdf", b"%PDF", "application/pdf")}, headers=h).status_code == 400


def test_handoff_done_reopen_delete(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "d.db")))
    st = main.store
    a = st.add_handoff("zalo:A", "ZALO_OA", {"reason_code": "COMPLAINT", "summary": "1"})
    b = st.add_handoff("zalo:A", "ZALO_OA", {"reason_code": "BOOKING_REQUEST", "summary": "2"})
    st.pause("zalo:A")
    c = TestClient(main.app); h = {"X-Admin-Token": "pw"}
    assert c.get("/admin/handoffs/count", headers=h).json() == {"pending": 2}
    r = c.post(f"/admin/handoffs/{a}/done", headers=h).json()
    assert r["bot_resumed"] is False and st.is_paused("zalo:A")  # còn 1 yêu cầu chờ => chưa bật bot
    r = c.post(f"/admin/handoffs/{b}/done", headers=h).json()
    assert r["bot_resumed"] is True and not st.is_paused("zalo:A")
    done = c.get("/admin/handoffs?status=done", headers=h).json()
    assert {d["id"] for d in done} == {a, b} and all(d["resolved_at"] for d in done)
    assert c.get("/admin/handoffs", headers=h).json() == []
    c.post(f"/admin/handoffs/{a}/reopen", headers=h)
    assert [d["id"] for d in c.get("/admin/handoffs", headers=h).json()] == [a]
    assert c.delete(f"/admin/handoffs/{b}", headers=h).status_code == 200
    assert c.delete(f"/admin/handoffs/{b}", headers=h).status_code == 404
    assert c.post("/admin/handoffs/9999/done", headers=h).status_code == 404


def test_prompt_understands_slang():
    from app.prompt import SYSTEM_PROMPT
    assert "VIẾT TẮT" in SYSTEM_PROMPT and "ntrang" in SYSTEM_PROMPT and "khum" in SYSTEM_PROMPT


def test_tet_am_duong():
    out = kb.query("TICKET_BOOKING", "vé tết")
    assert "Tết Dương lịch (Tết Tây) hay Tết Âm lịch" in out and "ĐÃ MỞ ĐẶT VÉ" in out and "cọc 380.000đ" in out


def test_booking_asks_less_and_schedule():
    from app.prompt import SYSTEM_PROMPT
    assert "ĐÚNG THỨ TỰ các bước" in SYSTEM_PROMPT and "KHÔNG hỏi riêng: điểm trả" in SYSTEM_PROMPT
    assert "anh/chị đang ở khu vực nào" in SYSTEM_PROMPT
    assert "MỖI TIN CHỈ HỎI TỐI ĐA 1 CÂU HỎI" in SYSTEM_PROMPT and "BƯỚC 3" in SYSTEM_PROMPT
    assert "gợi ý 1 điểm GẦN NHẤT" in SYSTEM_PROMPT
    out = kb.query("TICKET_BOOKING", "có chuyến sáng không")
    assert "Chuyến trưa 12h15 xe VIP 22 phòng: TÙY NGÀY" in out
    assert "xe thường (32 giường) 20h00 và 22h30; xe VIP (22 phòng) 22h15" in out
    assert "từ 5 tuổi trở xuống" in out and "6–10 tuổi: phụ thu 50%" in out and "7–13" not in out


def test_greeting_rule():
    from app.prompt import SYSTEM_PROMPT
    assert "CHÀO HỎI / MỞ ĐẦU" in SYSTEM_PROMPT and '"hú"' in SYSTEM_PROMPT and "alo" in SYSTEM_PROMPT


def test_promise_without_tool_creates_handoff(store, monkeypatch):
    import app.agent as agent_mod
    alerts = []
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: alerts.append(t))
    agent = Agent(store, FakeClient([text("Dạ em sẽ báo điều hành kiểm tra giúp anh/chị ạ."),
                                     text("Dạ giá xe 32 giường là 330.000đ ạ.")]))
    agent.reply("zalo:P1", "ZALO_OA", "chuyến 12h thứ 3 có không em")
    h = store.list_handoffs()
    assert len(h) == 1 and h[0]["reason_code"] == "BOT_PROMISED" and "chuyến 12h" in h[0]["summary"]
    assert not store.is_paused("zalo:P1") and "Bot đã hứa báo nhân viên" in alerts[0]
    agent.reply("zalo:P1", "ZALO_OA", "giá bao nhiêu")
    assert len(store.list_handoffs()) == 1  # câu thường không tạo thêm


def test_promise_with_real_tool_no_duplicate(store):
    client = FakeClient([
        tool("handoff_to_human", {"reason_code": "COMPLAINT", "priority": "HIGH", "customer_phone": "",
                                  "booking_code": "", "summary": "Xe trễ"}),
        text("Dạ em đã báo điều hành, nhân viên sẽ liên hệ anh/chị ạ."),
    ])
    Agent(store, client).reply("zalo:P2", "ZALO_OA", "xe trễ quá")
    assert [h["reason_code"] for h in store.list_handoffs()] == ["COMPLAINT"]


def test_promises_staff_detection():
    from app.agent import promises_staff
    assert promises_staff("Dạ em chuyển thông tin cho bộ phận điều hành ạ")
    assert promises_staff("Nhân viên bên em sẽ liên hệ lại anh/chị")
    assert not promises_staff("Dạ giá vé VIP là 450.000đ ạ.")
    assert not promises_staff(None)


def test_done_starts_fresh_conversation(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ADMIN_TOKEN", "pw")
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "fr.db")))
    st = main.store
    st.save_messages("zalo:F1", [{"role": "user", "content": "đặt vé cũ"}])
    st.save_messages("openai|zalo:F1", [{"role": "user", "content": "đặt vé cũ"}])
    hid = st.add_handoff("zalo:F1", "ZALO_OA", {"reason_code": "BOOKING_REQUEST", "summary": "vé cũ"})
    st.pause("zalo:F1")
    TestClient(main.app).post(f"/admin/handoffs/{hid}/done", headers={"X-Admin-Token": "pw"})
    assert not st.is_paused("zalo:F1")
    assert st.load_messages("zalo:F1") == [] and st.load_messages("openai|zalo:F1") == []
    from app.prompt import SYSTEM_PROMPT
    assert "Vé ĐÃ ĐẶT/PHIẾU ĐÃ GỬI là việc đó XONG" in SYSTEM_PROMPT


def test_strict_pickup_points():
    from app.prompt import SYSTEM_PROMPT
    assert "ĐIỂM ĐÓN – QUY TẮC CỨNG" in SYSTEM_PROMPT and "TUYỆT ĐỐI KHÔNG nhận/hứa đón" in SYSTEM_PROMPT
    assert "TUYỆT ĐỐI không nhận đón ở nơi khác" in kb.query("TICKET_BOOKING", "đón ở nhà")


def test_unrelated_message_rule():
    from app.prompt import SYSTEM_PROMPT
    assert "TIN KHÔNG LIÊN QUAN" in SYSTEM_PROMPT and '"Dạ anh/chị cần hỗ trợ gì ạ?"' in SYSTEM_PROMPT


def test_area_to_pickup_table():
    out = kb.query("TICKET_BOOKING", "em ở quận 12")
    assert "KHU VỰC → ĐIỂM ĐÓN GỢI Ý" in out and "Quận 12" in out
    line = next(l for l in out.splitlines() if "Quận 12" in l)
    assert "Gò Vấp" in line and "Văn phòng Quận 1" in line
    from app.prompt import SYSTEM_PROMPT
    assert "KHU VỰC LÀ ĐỦ" in SYSTEM_PROMPT


def test_zalo_export_masks_and_labels(store, monkeypatch):
    from app import zalo_export

    store.mark_bot_sent("Dạ anh/chị đi ngày nào, mấy người ạ?")
    oa, u = "OA1", "U1"
    recent = [{"from_id": u, "to_id": oa}, {"from_id": oa, "to_id": "U2"}]
    conv = [
        {"from_id": u, "to_id": oa, "from_display_name": "Nguyễn Văn An", "time": 1764900000000,
         "type": "text", "message": "đặt vé, sđt 0901 234 567, tên Nguyễn Văn An"},
        {"from_id": oa, "to_id": u, "to_display_name": "Nguyễn Văn An", "time": 1764900060000,
         "type": "text", "message": "Dạ anh/chị đi ngày nào, mấy người ạ?"},
        {"from_id": oa, "to_id": u, "time": 1764900120000, "type": "text",
         "message": "Dạ em giữ 2 giường tối nay, chuyển khoản 0978253953 nha"},
        {"from_id": u, "to_id": oa, "time": 1764900180000, "type": "photo", "message": ""},
    ]

    class FakeClient:
        def _token(self):
            return "tok"

        def _refresh(self):
            return "tok"

    calls = []

    def fake_get(self, url, data, retried=False):
        calls.append((url, data))
        if url == zalo_export.RECENT_URL:
            return recent if data["offset"] == 0 else []
        return conv if data["user_id"] == u and data["offset"] == 0 else []

    monkeypatch.setattr(zalo_export.Exporter, "_get", fake_get)
    text, stats = zalo_export.Exporter(store, FakeClient(), pause=0).run(10, 20, progress=lambda *_: None)
    assert "0901" not in text and "234 567" not in text and "0978253953" not in text
    assert "Nguyễn Văn An" not in text and "[tên khách]" in text
    assert "BOT: Dạ anh/chị đi ngày nào" in text
    assert "NHÂN VIÊN: Dạ em giữ 2 giường" in text
    assert "KHÁCH: (ảnh)" in text
    assert stats["NHÂN VIÊN"] == 1 and stats["BOT"] == 1


def test_zalo_staff_reply_pauses_bot_but_bot_own_message_does_not(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ZALO_VERIFY_SIGNATURE", False)
    st = Store(str(tmp_path / "s.db"))
    monkeypatch.setattr(main, "store", st)
    called = []
    monkeypatch.setattr(main, "handle_zalo_event", lambda ev: called.append(ev))
    c = TestClient(main.app)
    st.mark_bot_sent("Dạ anh/chị đi ngày nào, mấy người ạ?")
    bot_echo = {"event_name": "oa_send_text", "sender": {"id": "OA"}, "recipient": {"id": "Z9"},
                "message": {"msg_id": "m1", "text": "Dạ anh/chị đi ngày nào, mấy người ạ?"}}
    assert c.post("/webhook/zalo", json=bot_echo).status_code == 200
    assert not st.is_paused("zalo:Z9") and called == []
    staff = dict(bot_echo, message={"msg_id": "m2", "text": "Dạ chị ơi em giữ 2 giường cho chị rồi nha"})
    c.post("/webhook/zalo", json=staff)
    assert st.is_paused("zalo:Z9") and called == []


def test_zalo_send_marks_bot_text_before_sending(store, monkeypatch):
    seen = []
    cl = zalo.ZaloClient(store)
    monkeypatch.setattr(cl, "_send_message", lambda uid, m: seen.append(store.is_bot_sent(m["text"])))
    cl.send_text("Z1", "Dạ em chào anh ạ")
    assert seen == [True]


def test_staff_reply_pause_is_one_hour(monkeypatch, tmp_path):
    import time as _t
    from fastapi.testclient import TestClient
    import app.main as main
    monkeypatch.setattr(config, "ZALO_VERIFY_SIGNATURE", False)
    st = Store(str(tmp_path / "p.db"))
    monkeypatch.setattr(main, "store", st)
    TestClient(main.app).post("/webhook/zalo", json={"event_name": "oa_send_text", "recipient": {"id": "Z5"},
                                                     "message": {"text": "nhân viên nhắn"}})
    until = st._db.execute("SELECT paused_until FROM conversations WHERE conv_key='zalo:Z5'").fetchone()[0]
    assert 3500 < until - _t.time() <= 3600


def test_export_mask_full_names_but_keeps_places():
    from app.zalo_export import mask
    assert "Hiền" not in mask("Người đi Nguyễn Thị Hiền 1985")
    assert "XUÂN" not in mask("TRƯƠNG NHẬT XUÂN MAI 2007")
    assert "Lê Hồng Phong" in mask("ra 94 Lê Hồng Phong nha")
    assert mask("để nhân viên hỗ trợ", ["hân"]) == "để nhân viên hỗ trợ"


def test_cargo_price_asks_photo_weight_size():
    from app.prompt import SYSTEM_PROMPT
    assert "hình ảnh, cân nặng và kích thước hàng" in SYSTEM_PROMPT
    out = kb.query("CARGO_SHIPPING", "gửi hàng bao nhiêu")
    assert "TẠM TÍNH" in out and "N2 Dốc Lết" in kb.query("TICKET_BOOKING", "đón ở đâu")


def test_ql1a_points_only_on_20h_trip():
    out = kb.query("TICKET_BOOKING", "đón ở long khánh")
    assert "Long Khánh (tượng đài, bệnh viện, bến xe) [CHỈ CHUYẾN 20h00" in out and "đi CAO TỐC" in out


def test_all_trips_end_at_ninh_diem():
    from app.prompt import SYSTEM_PROMPT
    assert "NINH DIÊM là điểm cuối" in SYSTEM_PROMPT
    assert "NINH DIÊM – ĐIỂM CUỐI" in kb.query("TICKET_BOOKING", "có đi ninh diêm không")


def test_expressway_trip_pickups():
    out = kb.query("TICKET_BOOKING", "đón ở biên hòa chuyến 22h30")
    assert "Vòng xoay cao tốc Long Thành" in out and "CHUYẾN XE THƯỜNG SỚM NHẤT (20h30 ở Nha Trang, xe đón ở Ninh Diêm khoảng 18h45" in out and "đi Quốc lộ 1A" in out


def test_confirmed_answers_round3():
    from app.prompt import SYSTEM_PROMPT
    assert "CHỈ nói có khi công cụ liệt kê" in SYSTEM_PROMPT
    assert "Vạn Giã – Vạn Ninh (đã ngưng tuyến" in kb.query("TICKET_BOOKING", "vạn giã")
    assert "tính cả bé đúng 5 tuổi" in kb.query("TICKET_BOOKING", "bé 5 tuổi")


def test_dropoff_anywhere_along_route():
    assert "TRẢ KHÁCH ĐƯỢC HẾT" in kb.query("TICKET_BOOKING", "xuống ở cam ranh được không")


def test_long_answer_is_shortened(store):
    long = "Dạ " + "bên em có nhiều chuyến và nhiều điểm đón dọc đường ạ, " * 10
    client = FakeClient([text(long)])

    class _Short:
        def create(self, **kw):
            assert "Rút" in kw["system"] or "rút" in kw["system"]
            return text("Dạ bên em có chuyến 20h và 22h30 ạ.")

    client.messages = _Short()
    a = Agent(store, client=client)
    out = a.reply("fb:short", "facebook", "có chuyến nào")
    assert out == "Dạ bên em có chuyến 20h và 22h30 ạ."
    hist = json.dumps(store.load_messages(a._history_key("fb:short")), ensure_ascii=False)
    assert "22h30" in hist and "nhiều điểm đón" not in hist


def test_shorten_failure_keeps_original(store):
    long = "Dạ " + "thông tin dài " * 40
    a = Agent(store, client=FakeClient([text(long)]))  # không có client.messages -> lỗi -> giữ nguyên
    assert a.reply("fb:keep", "facebook", "hỏi").startswith("Dạ thông tin dài")


def test_prompt_requires_vehicle_type_with_schedule():
    from app.prompt import SYSTEM_PROMPT as p
    assert "BƯỚC 2 – LOẠI XE (BẮT BUỘC" in p
    assert "- Xe thường 32 giường (330k): 20h, 22h30\n  - Xe VIP phòng (450k): 22h15\n\n  Anh/chị chọn xe nào ạ?" in p
    assert "xe thường 32 giường 330k: 20h30, 21h; xe VIP phòng 450k: 21h30" in p
    assert "TRÌNH BÀY DỄ NHÌN" in p and "1 DÒNG TRỐNG" in p
    assert "Khách bổ sung/sửa thông tin cho phiếu VỪA GỬI" in p
    assert "LOẠI XE (xe thường/VIP)" in p


def test_tet_callback_list_does_not_pause(store):
    client = FakeClient([
        tool("handoff_to_human", {"reason_code": "TET_CALLBACK", "priority": "NORMAL", "customer_phone": "0901234567",
                                  "booking_code": "", "summary": "Tết Âm, SG→NT, 2 người"}),
        text("Dạ em đã ghi anh/chị vào danh sách đặt vé Tết, bên em sẽ liên hệ lại ạ."),
    ])
    a = Agent(store, client)
    assert "danh sách đặt vé Tết" in a.reply("zalo:T1", "zalo", "gọi lại cho tôi 0901234567")
    assert not store.is_paused("zalo:T1")
    from app.prompt import SYSTEM_PROMPT
    assert "TET_CALLBACK" in SYSTEM_PROMPT
    html = open(config.ROOT / "static" / "admin.html", encoding="utf-8").read()
    assert 'TET_CALLBACK: "Khách đặt vé Tết"' in html and 'key: "tet"' in html


def test_any_tet_message_goes_to_staff(store):
    from app.agent import MSG_TET
    client = FakeClient([])
    a = Agent(store, client)
    assert a.reply("zalo:T2", "zalo", "Có vé xe tết chưa, sđt 0901 234 567") == MSG_TET
    assert client.calls == []  # không hỏi AI
    codes = sorted(h["reason_code"] for h in store.list_handoffs())
    assert codes == ["TET_CALLBACK", "TET_QUESTION"]
    q = [h for h in store.list_handoffs() if h["reason_code"] == "TET_QUESTION"][0]
    assert q["priority"] == "HIGH" and q["customer_phone"] == "0901234567" and "Có vé xe tết chưa" in q["summary"]
    assert store.is_paused("zalo:T2")  # nhân viên trả lời
    assert a.reply("zalo:T2", "zalo", "vậy sao em") is None
    # không có chữ Tết nhưng ngày đi rơi vào Tết => bot tra chuyến thì dừng, chuyển nhân viên
    client = FakeClient([tool("check_seats", {"route": "Sài Gòn - Nha Trang", "travel_date": "05/02/2027",
                                              "departure_time": "20:00"}), text("Dạ còn giường ạ.")])
    assert Agent(store, client).reply("zalo:T3", "zalo", "đặt vé sg ra nt ngày 5/2/2027 20h") == MSG_TET
    assert store.is_paused("zalo:T3")
    assert any(h["conv_key"] == "zalo:T3" and h["reason_code"] == "TET_QUESTION" for h in store.list_handoffs())


def test_tet_regex_does_not_match_other_words(store):
    a = Agent(store, FakeClient([text("Dạ ạ.")]))
    assert not a.track_tet("z:1", "zalo", "chi tiết giá vé test thôi")
    assert a.track_tet("z:1", "zalo", "Tet nay di khong")


def test_tet_entry_survives_staff_done_on_other_request(store):
    store.add_handoff("zalo:T3", "zalo", {"reason_code": "TET_CALLBACK", "summary": "tết"})
    store.add_handoff("zalo:T3", "zalo", {"reason_code": "BOOKING_REQUEST", "summary": "vé"})
    store.pause("zalo:T3")
    assert store.has_pending("zalo:T3")
    store.resume("zalo:T3")
    assert [h["reason_code"] for h in store.list_handoffs()] == ["TET_CALLBACK"]
    assert not store.has_pending("zalo:T3")


def test_unreadable_image_pauses_and_alerts(monkeypatch, tmp_path):
    import app.main as main
    from app import receipt
    monkeypatch.setattr(receipt, "download", lambda url: None)
    assert receipt.read_receipt("https://x/c.jpg") == receipt.UNREADABLE
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "u.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([])))
    alerts, sent = [], []
    monkeypatch.setattr(main, "notify_staff", lambda t: alerts.append(t))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append(t))
    ev = zalo.parse_events({"event_name": "user_send_image", "sender": {"id": "Z9"},
                            "message": {"msg_id": "i9", "attachments": [{"payload": {"url": "https://x/c.jpg"}}]}})[0]
    main.handle_zalo_event(ev)
    assert sent == [main.IMAGE_ACK] and alerts
    h = main.store.list_handoffs()[0]
    assert h["reason_code"] == "PAYMENT_PROOF" and "không đọc được" in h["summary"]
    assert main.store.is_paused("zalo:Z9")


# ---------------- Vexere (chỉ xem) ----------------
def test_vexere_render_and_summary():
    from app import vexere
    seats = [{"code": "C1", "pos": "1_1_1", "free": False}, {"code": "A1", "pos": "1_1_5", "free": True},
             {"code": "B1", "pos": "1_2_3", "free": True}, {"code": "C2", "pos": "2_1_1", "free": True}]
    m = vexere.render_map(seats)
    assert m.startswith("Tầng dưới:\n⚫C1  🟢A1\n🟢B1") and "Tầng trên:\n🟢C2" in m
    out = vexere.summarize("Sài Gòn - Nha Trang", "07/12/2026", "20:00", {"seats": seats, "head": ["20:00", "07/12/2026"]})
    assert out.startswith("OK:") and "còn 3/4 giường trống (A1, B1, C2)" in out
    assert vexere.summarize("X", "07/12/2026", "22:15", {"seats": seats, "head": ["20:00"]}).startswith("NOT_FOUND")
    assert vexere.summarize("X", "07/12/2026", "20:00", {"seats": []}).startswith("NOT_FOUND")
    assert vexere.trip_url("2039098", "07/12/2026", "20:00") == "https://nhaxe.vexere.com/#t=2039098&d=07.12.2026&h=20.00"
    assert vexere.normalize_hour("22h15") == "22:15" and vexere.normalize_hour("20h") == "20:00"
    assert vexere.normalize_date("7/12/2026") == "07/12/2026"


def test_check_seats_disabled_or_unknown_route(monkeypatch):
    from app import vexere
    assert vexere.check_seats("Sài Gòn - Nha Trang", "07/12/2026", "20:00")[0].startswith("NOT_FOUND")
    monkeypatch.setattr(vexere, "enabled", lambda: True)
    monkeypatch.setattr(vexere, "ROUTES", {"Sài Gòn - Nha Trang": "1"})
    assert "chưa khai mã tuyến" in vexere.check_seats("Nha Trang - Sài Gòn", "07/12/2026", "20:30")[0]
    monkeypatch.setattr(vexere._worker, "ask", lambda r, d, h: (f"OK {r} {d} {h}", []))
    assert vexere.check_seats("Sài Gòn - Nha Trang", "7/12/2026", "20h")[0] == "OK Sài Gòn - Nha Trang 07/12/2026 20:00"


def test_agent_runs_check_seats_tool(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK: còn 2 giường\n🟢A1", []))
    client = FakeClient([tool("check_seats", {"route": "Sài Gòn - Nha Trang", "travel_date": _day(0),
                                              "departure_time": "20:00"}), text("Dạ còn giường ạ.")])
    Agent(store, client).reply("zalo:V1", "zalo", "còn giường 20h tối nay không")
    assert "🟢A1" in json.dumps(client.calls[1], ensure_ascii=False)


def test_seat_image_is_sent_before_answer(monkeypatch, tmp_path):
    import app.main as main
    from app import seatmap, vexere
    seats = [{"code": "C1", "pos": "1_1_1", "free": False}, {"code": "A1", "pos": "1_1_5", "free": True},
             {"code": "C2", "pos": "2_1_1", "free": True}, {"code": "A2", "pos": "2_1_5", "free": False}]
    png = seatmap.render_png(seats, "Sài Gòn - Nha Trang • 20:00 • 08/12/2026")
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    monkeypatch.setattr(seatmap, "DIR", tmp_path / "maps")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "https://bot.example")
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK: còn 2/4 giường trống (A1, C2).\nSƠ ĐỒ CHỮ (x):\n...", seats))
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "s.db")))
    client = FakeClient([tool("check_seats", {"route": "Sài Gòn - Nha Trang", "travel_date": _day(1),
                                              "departure_time": "20:00"}),
                         text("Dạ em gửi sơ đồ giường, ô đỏ là đã có người. Anh/chị chọn giường nào ạ?")])
    monkeypatch.setattr(main, "_agent", Agent(main.store, client))
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_image", lambda u, url: sent.append(("img", url)))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append(("txt", t)))
    ev = zalo.parse_events({"event_name": "user_send_text", "sender": {"id": "Z8"},
                            "message": {"msg_id": "t8", "text": "20h mai còn giường không"}})[0]
    main.handle_zalo_event(ev)
    assert sent[0][0] == "img" and sent[0][1].startswith(str(tmp_path / "maps")) and sent[0][1].endswith(".png")
    assert sent[1] == ("txt", "Dạ em gửi sơ đồ giường, ô đỏ là đã có người. Anh/chị chọn giường nào ạ?")
    assert "TỰ GỬI" in json.dumps(client.calls[1], ensure_ascii=False)
    name = sent[0][1].rsplit("/", 1)[1][:-4]
    from fastapi.testclient import TestClient
    r = TestClient(main.app).get(f"/seatmap/{name}.png")
    assert r.status_code == 200 and r.content[:4] == b"\x89PNG"
    assert TestClient(main.app).get("/seatmap/..%2Fx.png").status_code == 404


def test_ok_during_booking_is_not_goodbye():
    from app.prompt import SYSTEM_PROMPT as p
    assert "ĐANG ĐẶT VÉ DỞ" in p and "KHÔNG phải kết thúc" in p
    assert "Chỉ khi KHÔNG còn việc dở" in p


def test_hold_seats_validation_and_agent_flow(store, monkeypatch):
    from app import vexere
    assert vexere.hold_seats("Sài Gòn - Nha Trang", "08/12/2026", "20:00", ["A7"], "An", "0901234567")[1]  # tắt
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    assert "SĐT" in vexere.hold_seats("Sài Gòn - Nha Trang", "08/12/2026", "20:00", ["A7"], "An", "123")[1][0]
    assert "quá" in vexere.hold_seats("Sài Gòn - Nha Trang", "08/12/2026", "20:00", list("ABCDE"), "An",
                                      "0901234567")[1][0]
    calls = []
    monkeypatch.setattr(vexere._worker, "hold", lambda r, d, h, seat, info: calls.append((seat, info)) or "OK")
    held, err = vexere.hold_seats("Sài Gòn - Nha Trang", "8/12/2026", "20h", ["a7", "B5"], "Nguyễn An",
                                  "0901 234 567", "1990", "264 Mai Chí Thọ", "ZALO_OA")
    assert held == ["A7", "B5"] and not err
    assert calls[0][1]["phone"] == "0901234567" and calls[0][1]["name"] == "NGUYỄN AN"
    assert calls[0][1]["note"] == "" and calls[0][1]["pickup"] == "264 Mai Chí Thọ"  # giữ chỗ không ghi chú

    alerts = []
    import app.agent as agent_mod
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: alerts.append(t))
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: (["A7"], []))
    args = {"route": "Sài Gòn - Nha Trang", "travel_date": "08/12/2026", "departure_time": "20:00", "seats": ["A7"],
            "customer_name": "An", "customer_phone": "0901234567", "birth_year": "1990", "pickup_point": "VP Q1"}
    a = Agent(store, FakeClient([]))
    assert a._hold_seats("zalo:H1", "ZALO_OA", args).startswith("HELD")
    a._flush_hold("zalo:H1")  # bot tự đặt => chưa báo điều hành, chỉ theo dõi đơn
    assert not store.list_handoffs()
    from app import booking_flow
    assert "ĐÃ GIỮ A7" in booking_flow.get(store, "zalo:H1")["details"]["vexere_hold"]
    assert a._hold_seats("zalo:H1", "ZALO_OA", args).startswith("ALREADY_HELD")  # không giữ lặp
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: ([], ["A7: SEAT_TAKEN: giường A7 vừa có người đặt."]))
    assert "check_seats" in a._hold_seats("zalo:H2", "ZALO_OA", args)


def test_pickup_without_time_and_meeting_table():
    from app.prompt import SYSTEM_PROMPT as p
    assert "KHÔNG hẹn giờ" in p and "ngày đi sẽ có nhân viên gọi xác nhận giờ và điểm đón" in p
    assert "KHÔNG kèm giờ" in p and "xe tới khoảng 15 phút" not in p
    out = kb.query("TICKET_BOOKING", "giờ đón ở Sài Gòn")
    assert "Chuyến 12h15 (trưa, tùy ngày): Văn phòng Q1 có mặt 11h45" in out and "KHÔNG BÁO GIỜ CHO KHÁCH" in out
    assert "Cây xăng số 6 có mặt 22h00" in out and "[CẦN ĐIỀN" not in out


def test_local_images_are_uploaded_not_linked(monkeypatch, tmp_path):
    from app.channels import facebook, zalo
    img = tmp_path / "a.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nxx")
    got = {}

    class R:
        status_code = 200
        text = ""

        def __init__(self, data=None):
            self._d = data or {}

        def json(self):
            return self._d

        def raise_for_status(self):
            pass

    def fake_post(url, **kw):
        got.setdefault("urls", []).append(url)
        got.setdefault("kw", []).append(kw)
        return R({"error": 0, "data": {"attachment_id": "ATT1"}})
    monkeypatch.setattr(zalo.httpx, "post", fake_post)
    monkeypatch.setattr(facebook.httpx, "post", fake_post)
    monkeypatch.setattr(config, "fb_token", lambda page="": "tok", raising=False)
    zc = zalo.ZaloClient.__new__(zalo.ZaloClient)
    monkeypatch.setattr(zc, "_token", lambda: "tok", raising=False)
    zc.send_image("U1", str(img))
    assert got["urls"][0] == zalo.UPLOAD_IMAGE_URL
    assert got["kw"][1]["json"]["message"]["attachment"]["payload"]["elements"][0]["attachment_id"] == "ATT1"
    facebook.send_image("P1", str(img))
    assert '"type": "image"' in got["kw"][2]["data"]["message"] and "filedata" in got["kw"][2]["files"]


def test_submit_without_hold_still_pauses(store):
    booking = {"customer_name": "An", "birth_year": "1990", "customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang",
               "travel_date": "08/12/2026", "departure_time": "20h00", "vehicle_type": "Xe 32 giường", "rooms": "",
               "adults": "1", "children": "", "pickup_point": "VP Q1"}
    Agent(store, FakeClient([tool("submit_booking_request", booking), text("Dạ điều hành sẽ gửi ạ.")])).reply(
        "zalo:P2", "zalo", "đặt vé")
    assert store.is_paused("zalo:P2")


def test_image_alert_goes_to_admin_once(monkeypatch, tmp_path):
    import app.main as main
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "img.db")))
    monkeypatch.setattr(main, "notify_staff", lambda t: None)
    main.notify_image("zalo:IMG1")
    main.notify_image("zalo:IMG1")
    cards = main.store.list_handoffs()
    assert len(cards) == 1 and cards[0]["reason_code"] == "PAYMENT_PROOF" and "gửi thêm ảnh" in cards[0]["summary"]


def test_20h_thu_duc_pickup_at_gas_station():
    out = kb.query("TICKET_BOOKING", "điểm đón thủ đức chuyến 20h")
    assert "Chuyến 20h00 (đi Quốc lộ 1A): Cây xăng số 6 có mặt 20h45" in out
    assert "kể cả chuyến 20h00 đi Quốc lộ 1A" in out
    from app.prompt import SYSTEM_PROMPT as p
    assert "Khách Thủ Đức (mọi chuyến, kể cả 20h00) ra Cây xăng PVOIL số 6" in p


def test_confirm_paid_writes_note_to_vexere(monkeypatch, tmp_path):
    import threading as th
    import app.main as main
    from app import vexere
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "n.db")))
    monkeypatch.setattr(config, "ADMIN_TOKEN", "t")
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: None)
    monkeypatch.setattr(main, "notify_staff", lambda t: None)
    monkeypatch.setattr(vexere, "enabled", lambda: True)
    details = {"customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang", "vehicle_type": "Xe 32 giường",
               "travel_date": "08/12/2026", "departure_time": "20h00", "rooms": "2 giường: A7, B5",
               "vexere": {"route": "Sài Gòn - Nha Trang", "date": "08/12/2026", "hour": "20:00", "seats": ["A7", "B5"]}}
    hid = main.store.add_handoff("zalo:P1", "ZALO_OA", {"reason_code": "SEAT_HOLD", "summary": "giữ"}, details)
    calls, done = [], th.Event()

    def fake_note(target, text):
        calls.append((target, text))
        done.set()
        return ["A7"], ["B5: SĐT trên vé giường B5 khác SĐT khách, KHÔNG ghi chú."]
    monkeypatch.setattr(vexere, "write_note", fake_note)
    r = TestClient(main.app).post("/admin/confirm-paid/zalo:P1", headers={"X-Admin-Token": "t"},
                                  json={"tickets": 2, "transaction_time": "09:35 07/12/2026"})
    assert r.json()["ghi_chu_ve"] == "MB_09:35 07/12/2026" and "A7, B5" in r.json()["vexere"]
    done.wait(5)
    for _ in range(50):
        if len(main.store.list_handoffs(include_resolved=True)) == 2:
            break
        time.sleep(0.05)
    assert calls[0][0]["seats"] == ["A7", "B5"] and calls[0][1] == "MB_09:35 07/12/2026"
    cards = {h["id"]: h for h in main.store.list_handoffs(include_resolved=True)}
    assert "✅ Bot đã ghi MB_09:35 07/12/2026 lên vé A7" in cards[hid]["summary"]
    err = [h for h in cards.values() if h["id"] != hid][0]
    assert err["reason_code"] == "PAYMENT_PROOF" and "CHƯA ghi được" in err["summary"]


def test_ticket_target_from_plain_booking():
    from app import vexere
    t = vexere.ticket_target({"route": "Ninh Hòa → Sài Gòn", "vehicle_type": "Xe VIP - phòng đôi",
                              "travel_date": "9/12/2026", "departure_time": "21h30", "rooms": "VIP5"})
    assert t == {"route": "Nha Trang - Sài Gòn (VIP)", "date": "09/12/2026", "hour": "21:30", "seats": ["VIP5"], "phone": ""}
    assert vexere.ticket_target({"route": "Sài Gòn → Nha Trang", "travel_date": "9/12/2026",
                                 "departure_time": "20h", "rooms": "1"}) is None  # chưa có giường


def test_confirm_paid_takes_time_from_customer_receipt(monkeypatch, tmp_path):
    import app.main as main
    from app import vexere
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "rt.db")))
    monkeypatch.setattr(config, "ADMIN_TOKEN", "t")
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: None)
    monkeypatch.setattr(vexere, "enabled", lambda: False)
    main.store.add_handoff("zalo:R1", "ZALO_OA", {"reason_code": "PAYMENT_PROOF", "summary": "ck"},
                           {"time": "14:02", "date": "07/12/2026", "amount": "330.000đ"})
    c = TestClient(main.app)
    r = c.post("/admin/confirm-paid/zalo:R1", headers={"X-Admin-Token": "t"}, json={"tickets": 1})
    assert r.json()["ghi_chu_ve"] == "MB_14:02 07/12/2026"
    r = c.post("/admin/confirm-paid/zalo:R2", headers={"X-Admin-Token": "t"}, json={"tickets": 1})
    assert "ghi_chu_ve" not in r.json() and "Chưa có giờ giao dịch" in r.json()["vexere"]


def test_seat_step_is_mandatory_and_ticket_info_sent():
    from app.prompt import SYSTEM_PROMPT as p
    assert "gọi check_seats LUÔN trong lượt đó, TRƯỚC khi hỏi khu vực/điểm đón" in p
    assert "gọi hold_seats NGAY trong lượt đó (không hỏi khách xác nhận lại, KHÔNG gửi điều hành" in p


HOLD_ARGS = {"route": "Sài Gòn - Nha Trang", "travel_date": "08/12/2026", "departure_time": "20:00",
             "seats": ["A7", "B5"], "customer_name": "An", "customer_phone": "0901234567", "birth_year": "1990",
             "pickup_point": "VP Q1", "ticket_price": "330.000đ x 2", "total_amount": 660000}


def _booked(store, monkeypatch, conv, extra=()):
    import tempfile
    from pathlib import Path
    from app import seatmap, vexere
    monkeypatch.setattr(seatmap, "DIR", Path(tempfile.mkdtemp()))
    import app.agent as agent_mod
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: (["A7", "B5"], []))
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: None)
    client = FakeClient([tool("hold_seats", HOLD_ARGS, "t1"),
                         text("Dạ em đã đặt vé cho anh/chị ạ.\n\n- Giường: A7, B5\n- Giá vé: 330.000đ x 2\n\n"
                              "Anh/chị kiểm tra lại giúp em, thông tin đúng thì em gửi thông tin chuyển khoản ạ."),
                         *extra])
    agent = Agent(store, client)
    out = agent.reply(conv, "zalo", "Nguyễn An 1990 0901234567")
    agent.ticket_imgs = agent.pop_after_images(conv)  # ảnh thông tin vé gửi SAU tin chữ
    assert not agent.pop_images(conv)
    return agent, client, out


def test_bot_books_and_sends_ticket_without_admin_card(store, monkeypatch):
    agent, client, out = _booked(store, monkeypatch, "zalo:B1")
    assert "kiểm tra lại" in out and not store.is_paused("zalo:B1")
    assert not store.list_handoffs()  # chưa đẩy điều hành
    sent = json.dumps(client.calls[1], ensure_ascii=False)
    assert "KHÔNG gọi submit_booking_request" in sent and "ẢNH THÔNG TIN VÉ" in sent
    assert "Dạ em xác nhận đặt vé" in sent and "ra đón ở <điểm đón>" in sent
    from app.prompt import SYSTEM_PROMPT as p
    assert "LUÔN nói tên điểm đón cho khách trong tin trả lời, KỂ CẢ khi đặt vé luôn" in p
    assert len(agent.ticket_imgs) == 1 and open(agent.ticket_imgs[0], "rb").read()[:4] == b"\x89PNG"


def test_ticket_card_image_renders_vietnamese():
    from app import seatmap
    png = seatmap.render_ticket({"phone": "0901234567", "name": "Nguyễn Văn An", "birth_year": "1990",
                                 "seats": ["VIP8", "VIP14"], "hour": "22:00", "date": "24/11/2026",
                                 "route": "Nha Trang - Sài Gòn (VIP)", "price": "900.000đ", "pickup": "VP Nha Trang"})
    assert png[:4] == b"\x89PNG" and len(png) > 2000


def test_customer_confirms_then_bot_sends_payment_once(store, monkeypatch):
    agent, client, _ = _booked(store, monkeypatch, "zalo:B2", [
        tool("send_payment_info", {}, "t2"), text("Dạ đây ạ."),
        tool("send_payment_info", {}, "t3"), text("Dạ."),
    ])
    out = agent.reply("zalo:B2", "zalo", "đúng rồi em")
    assert "660.000đ" in out and "SỐ ĐIỆN THOẠI ĐẶT VÉ" in out
    assert agent.pop_images("zalo:B2")[0].endswith("thong_tin_chuyen_khoan.jpg")
    assert agent.reply("zalo:B2", "zalo", "ok") == "Dạ."  # không gửi lần 2
    assert "NOT_SENT" in json.dumps(client.calls[-1], ensure_ascii=False)


def test_payment_sent_on_reaction_or_after_5_minutes(store, monkeypatch, tmp_path):
    import app.main as main
    from app import booking_flow
    agent, _, _ = _booked(store, monkeypatch, "zalo:B3")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "get_agent", lambda: agent)
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_image", lambda u, url: sent.append(("img", u)))
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append(("txt", u, t)))
    assert booking_flow.due(store) == []  # chưa đủ 5 phút
    b = json.loads(store.get_kv("booking:zalo:B3"))
    b["ts"] -= 301
    store.set_kv("booking:zalo:B3", json.dumps(b))
    assert booking_flow.due(store) == ["zalo:B3"]
    assert main.deliver_payment("zalo:B3", "im 5 phút")
    assert sent[0] == ("img", "B3") and "660.000đ" in sent[1][2]
    assert not main.deliver_payment("zalo:B3", "thả cảm xúc") and len(sent) == 2  # chỉ 1 lần
    assert booking_flow.due(store) == []
    assert "660.000đ" in store.get_kv("botnote:zalo:B3")
    from app.channels import zalo as zch, facebook as fbch
    assert zch.parse_events({"event_name": "user_reacted_message", "sender": {"id": "B3"}})[0]["type"] == "reaction"
    fb = {"object": "page", "entry": [{"id": "P", "messaging": [
        {"sender": {"id": "U"}, "recipient": {"id": "P"}, "reaction": {"reaction": "like", "action": "react"}}]}]}
    assert fbch.parse_events(fb)[0]["type"] == "reaction"


def test_receipt_pushes_full_ticket_with_price_to_admin(store, monkeypatch):
    import app.main as main
    agent, _, _ = _booked(store, monkeypatch, "zalo:B4")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "notify_staff", lambda t: None)
    monkeypatch.setattr(main.receipt, "read_receipt", lambda url: {
        "amount": "600.000đ", "time": "09:35", "date": "08/12/2026", "content": "0901234567", "receiver": "",
        "receiver_account": "", "receiver_bank": "", "bank": "", "account_check": "OK",
        "account_check_text": "Đúng tài khoản", "note": "MB_09:35 08/12/2026"})
    replies = []
    assert main.handle_receipt("zalo:B4", "ZALO_OA", "https://x/img.jpg", replies.append)
    card = store.list_handoffs()[0]
    assert card["reason_code"] == "PAYMENT_PROOF" and store.is_paused("zalo:B4")
    assert "Vé bot đã đặt: giường A7, B5" in card["summary"] and "GIÁ VÉ 660.000đ" in card["summary"]
    assert "KHÁC GIÁ VÉ" in card["summary"]  # chuyển 600k mà vé 660k
    d = card["details"]
    assert d["customer_name"] == "An" and d["estimated_price"].startswith("660.000đ") and d["time"] == "09:35"
    assert d["vexere"]["seats"] == ["A7", "B5"]  # để nhân viên xác nhận xong bot ghi MB_ lên vé


def test_parse_vexere_ticket_cards_counts_trips_and_cancels():
    import datetime as dt
    from app import vexere
    cards = ["0901234567 • NGUYỄN AN 1990\n22:01 • 24/11/2026 • Nha Trang - Sài Gòn (VIP)\nĐã hủy VIP8, VIP14\n900,000đ",
             "0901234567 • NGUYỄN AN 1990\n20:00 • 01/11/2026 • Sài Gòn - Nha Trang\nĐã thanh toán A7\n330,000đ",
             "0901234567 • NGUYỄN AN 1990\n20:00 • 20/12/2026 • Sài Gòn - Nha Trang\nGiữ chỗ B5\n330,000đ"]
    h = vexere.parse_ticket_cards(cards, dt.date(2026, 12, 7))
    assert (h["trips"], h["cancels"], h["upcoming"]) == (1, 1, 1)


def test_customer_verdicts():
    from app import customer_history as ch
    assert ch.verdict(None) == "NEW"
    assert ch.verdict({"trips": 3, "cancels": 1}) == "TRUSTED"
    assert ch.verdict({"trips": 1, "cancels": 2}) == "MANY_CANCELS"
    assert ch.verdict({"trips": 0, "cancels": 1}) == "MANY_CANCELS"
    assert ch.verdict({"trips": 2, "cancels": 0}) == "NEW"
    assert ch.verdict({"trips": 3, "cancels": 5}) == "MANY_CANCELS"


def test_pay_at_office_goes_to_staff(store, monkeypatch):
    from app import customer_history as ch, vexere, booking_flow
    from fastapi.testclient import TestClient
    agent, _, _ = _booked(store, monkeypatch, "zalo:C1")
    monkeypatch.setattr(vexere, "customer_lookup", lambda p: {"trips": 5, "cancels": 0, "upcoming": 0, "source": "Vexere"})
    out = agent._check_customer("zalo:C1", "zalo", "0901234567", "lên xe")
    assert out.startswith("SENT_TO_STAFF") and "báo nhân viên xác nhận" in out
    card = store.list_handoffs()[0]
    assert card["reason_code"] == "PAY_AT_OFFICE" and "GIÁ VÉ 660.000đ" in card["summary"]
    assert "khi lên xe" in card["summary"] and "khách quen" in card["summary"]
    assert not store.is_paused("zalo:C1") and booking_flow.due(store) == []  # không tự gửi CK nữa
    assert booking_flow.claim_payment(store, "zalo:C1") is None

    monkeypatch.setattr(vexere, "customer_lookup", lambda p: {"trips": 1, "cancels": 3, "upcoming": 0, "source": "Vexere"})
    agent._check_customer("zalo:C2", "zalo", "0907654321", "văn phòng")
    c2 = [h for h in store.list_handoffs() if h["conv_key"] == "zalo:C2"][0]
    assert "hủy nhiều" in c2["summary"] and "tại văn phòng" in c2["summary"]
    ch.set_manual(store, "0911111111", 4, 0)
    agent._check_customer("zalo:C3", "zalo", "0911111111", "văn phòng")
    assert "khách quen" in [h for h in store.list_handoffs() if h["conv_key"] == "zalo:C3"][0]["summary"]
    assert agent._check_customer("zalo:C4", "zalo", "123").startswith("NEED_PHONE")

    from app import main
    sent = []
    monkeypatch.setattr(main, "_send_to", lambda k: (lambda u: None, lambda t: sent.append(t)))
    monkeypatch.setattr(main.config, "ADMIN_TOKEN", "t")
    r = TestClient(main.app).post("/admin/pay-later/zalo:C1", json={"method": "lên xe"}, headers={"X-Admin-Token": "t"})
    assert r.status_code == 200 and sent[0] == "Dạ vâng ạ. Anh/chị thanh toán khi lên xe giúp em nha."
    imgs = []
    monkeypatch.setattr(main, "_send_to", lambda k: (lambda u: imgs.append(u), lambda t: sent.append(t)))
    monkeypatch.setattr(main.payment, "image_path", lambda: "acc.jpg")
    r = TestClient(main.app).post("/admin/pay-later/zalo:C2", json={"method": "văn phòng", "ok": False, "amount": 330000},
                                  headers={"X-Admin-Token": "t"})
    assert r.status_code == 200 and "khách đông" in sent[1] and imgs == ["acc.jpg"] and "330.000" in sent[2]
    r = TestClient(main.app).post("/admin/pay-later/zalo:C2", json={"ok": False, "amount": 0}, headers={"X-Admin-Token": "t"})
    assert r.status_code == 400


def test_submit_redirected_to_hold_when_auto_booking_on(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: (["A2", "A4"], []))
    booking = {"customer_name": "An", "birth_year": "2005", "customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang",
               "travel_date": "08/12/2026", "departure_time": "20h00", "vehicle_type": "Xe 32 giường", "rooms": "A2, A4",
               "adults": "2", "children": "", "pickup_point": "Cây xăng PVOIL số 6"}
    args = dict(HOLD_ARGS, seats=["A2", "A4"], pickup_point="Cây xăng PVOIL số 6")
    client = FakeClient([tool("submit_booking_request", booking, "s1"), tool("hold_seats", args, "h1"),
                         text("Dạ khu Thủ Đức anh/chị ra đón ở Cây xăng PVOIL số 6 ạ.\n\nDạ em xác nhận đặt vé ...")])
    import tempfile
    from pathlib import Path
    from app import seatmap
    monkeypatch.setattr(seatmap, "DIR", Path(tempfile.mkdtemp()))
    agent = Agent(store, client)
    out = agent.reply("zalo:N1", "zalo", "Thủ đức, tên An 0901234567")
    assert "CALL_HOLD_FIRST" in json.dumps(client.calls[1], ensure_ascii=False)
    assert "Cây xăng PVOIL số 6" in out and not store.list_handoffs() and not store.is_paused("zalo:N1")
    assert len(agent.pop_after_images("zalo:N1")) == 1


def test_known_info_prevents_asking_again(store):
    from app.agent import known_info
    assert known_info(["A2", "A4", "Huỳnh Ngọc Thông 2005 0342 547 122"]) == \
        "SĐT 0342547122; năm sinh 2005; giường A2, A4"
    assert known_info(["mai 2 người đi 20h"]).startswith("2 người; chuyến 20h00 Sài Gòn → Nha Trang = xe thường 32 giường 330.000đ")
    assert "chuyến 20h00" in known_info(["Thủ Đức về Nha Trang", "cho chị chuyến 8g tối"])
    assert "xe VIP phòng 450.000đ" in known_info(["sg đi nt", "22h15"])
    assert "chuyến 21h00 Nha Trang → Sài Gòn = xe thường" in known_info(["từ nha trang về sài gòn 9h tối"])
    assert "giờ 9h45" in known_info(["chuyến 9h45 sáng"])
    assert known_info(["đón ở 264 Mai Chí Thọ"]) == ""
    assert "nơi đi/khu vực đón: thủ đức; nơi đến: nha trang" in known_info(["Thủ đức", "Về nha trang", "20g ngày mai"])
    client = FakeClient([text("Dạ em ghi nhận ạ."), text("Dạ khu Thủ Đức anh/chị ra đón ở Cây xăng PVOIL số 6 ạ.")])
    a = Agent(store, client)
    a.reply("zalo:K1", "zalo", "Huỳnh Văn A 2005 0901234567")
    a.reply("zalo:K1", "zalo", "Thủ đức")
    last = client.calls[1][-1]["content"]
    assert "[Khách ĐÃ cung cấp trong cuộc trò chuyện: nơi đi/khu vực đón: thủ đức; SĐT 0901234567; năm sinh 2005 => KHÔNG hỏi lại]" in last
    from app.prompt import SYSTEM_PROMPT as p
    assert "KHÔNG HỎI LẠI" in p


def test_my_tickets_only_for_phone_linked_to_conversation(store, monkeypatch):
    from app import vexere
    agent, _, _ = _booked(store, monkeypatch, "zalo:T1")  # khách này đặt vé bằng 0901234567
    monkeypatch.setattr(vexere, "customer_lookup", lambda p: {"trips": 0, "cancels": 0, "upcoming": 1, "source": "Vexere",
        "cards": ["0901234567 • AN 1990 | 20:00 • 08/12/2026 • Sài Gòn - Nha Trang | Giữ chỗ A7, B5 | 660,000đ"]})
    out = agent._my_tickets("zalo:T1", "0901 234 567")
    assert out.startswith("OK") and "A7, B5" in out
    assert agent._my_tickets("zalo:T2", "0901234567").startswith("NOT_ALLOWED")  # người khác dò SĐT
    assert agent._my_tickets("zalo:T1", "12").startswith("NEED_PHONE")


def test_not_held_reason_goes_on_staff_card(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: ([], ["A2: Không mở được chuyến 20:00 ngày 08/12/2026."]))
    booking = {"customer_name": "An", "birth_year": "2005", "customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang",
               "travel_date": "08/12/2026", "departure_time": "20h00", "vehicle_type": "Xe 32 giường", "rooms": "A2",
               "adults": "1", "children": "", "pickup_point": "Cây xăng PVOIL số 6"}
    client = FakeClient([tool("hold_seats", dict(HOLD_ARGS, seats=["A2"], total_amount=330000), "h"), tool("submit_booking_request", booking, "s"),
                         text("Dạ em đã báo điều hành giữ chỗ ạ.")])
    Agent(store, client).reply("zalo:E1", "zalo", "ok An 0901234567")
    card = store.list_handoffs()[0]
    assert "Không mở được chuyến 20:00" in card["summary"] and card["details"]["vexere_hold"].startswith("⚠️")


def test_seat_taken_apology_then_retry_keeps_held_seat(store, monkeypatch):
    from app import vexere
    calls = []

    def fake(route, date, hour, seats, *a):
        calls.append(list(seats))
        if seats == ["A2", "A4"]:
            return ["A4"], ["A2: SEAT_TAKEN: giường A2 vừa có người đặt."]
        return list(seats), []
    monkeypatch.setattr(vexere, "hold_seats", fake)
    import tempfile
    from pathlib import Path
    from app import seatmap
    monkeypatch.setattr(seatmap, "DIR", Path(tempfile.mkdtemp()))
    two = [{"name": "Nguyễn An", "birth_year": "1990"}, {"name": "Trần Bình", "birth_year": "1992"}]
    args = dict(HOLD_ARGS, seats=["A2", "A4"], passengers=two, double_room=False)
    a = Agent(store, FakeClient([]))
    out = a._hold_seats("zalo:S1", "zalo", args)
    assert out.startswith("SEAT_TAKEN") and "thành thật xin lỗi" in out and "giường A4 em đã giữ" in out
    out = a._hold_seats("zalo:S1", "zalo", dict(args, seats=["A6", "A4"]))
    assert out.startswith("HELD") and calls[-1] == ["A6"]  # A4 không giữ lại lần 2


def test_two_people_need_two_seats_or_vip_double_room(store, monkeypatch):
    from app import vexere
    got = {}
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: got.setdefault("a", a) and (list(a[3]), []))
    two = [{"name": "Nguyễn An", "birth_year": "1990"}, {"name": "Trần Bình", "birth_year": "1992"}]
    a = Agent(store, FakeClient([]))
    out = a._hold_seats("zalo:D1", "zalo", dict(HOLD_ARGS, seats=["A2"], passengers=two, double_room=False))
    assert out.startswith("NEED_INFO") and "2 giường" in out
    assert a._hold_seats("zalo:D1", "zalo", dict(HOLD_ARGS, seats=["VIP8"], passengers=two,
                                                  double_room=True)).startswith("NOT_HELD")  # xe thường không có phòng đôi
    vip = dict(HOLD_ARGS, route="Sài Gòn - Nha Trang (VIP)", seats=["VIP8"], passengers=two, double_room=True,
               ticket_price="700.000đ (phòng đôi)", total_amount=700000)
    import tempfile
    from pathlib import Path
    from app import seatmap
    monkeypatch.setattr(seatmap, "DIR", Path(tempfile.mkdtemp()))
    assert a._hold_seats("zalo:D2", "zalo", vip).startswith("HELD")
    assert got["a"][-2] == two and got["a"][-1] is True
    from app.prompt import SYSTEM_PROMPT as p
    assert "700.000đ/phòng" in p and "TỪNG người" in p


def test_double_room_note_has_second_passenger(monkeypatch):
    from app import vexere
    infos = []
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    monkeypatch.setattr(vexere._worker, "hold", lambda r, d, h, seat, info: infos.append((seat, info)) or "OK")
    two = [{"name": "Nguyễn An", "birth_year": "1990"}, {"name": "Trần Bình", "birth_year": "1992"}]
    held, err = vexere.hold_seats("Sài Gòn - Nha Trang (VIP)", "08/12/2026", "22:15", ["VIP8"], "Nguyễn An",
                                  "0901234567", "1990", "VP Q1", "zalo", "700.000đ", two, True)
    assert held == ["VIP8"] and infos[0][1]["name"] == "NGUYỄN AN" and "người 2: TRẦN BÌNH (1992)" in infos[0][1]["note"]
    infos.clear()
    vexere.hold_seats("Sài Gòn - Nha Trang", "08/12/2026", "20:00", ["A2", "A4"], "Nguyễn An", "0901234567", "1990",
                      "VP Q1", "zalo", "660.000đ", two, False)
    assert [i[1]["name"] for i in infos] == ["NGUYỄN AN", "TRẦN BÌNH"] and infos[1][1]["birth_year"] == "1992"


def test_staff_card_says_why_bot_did_not_book(store, monkeypatch):
    from app import vexere
    booking = {"customer_name": "An", "birth_year": "2005", "customer_phone": "0901234567", "route": "Sài Gòn → Nha Trang",
               "travel_date": "08/12/2026", "departure_time": "20h00", "vehicle_type": "Xe 32 giường", "rooms": "",
               "adults": "1", "children": "", "pickup_point": "Cây xăng PVOIL số 6"}
    Agent(store, FakeClient([tool("submit_booking_request", booking), text("Dạ.")])).reply("zalo:W1", "zalo", "ok")
    assert "tự đặt vé đang TẮT" in store.list_handoffs()[0]["summary"]
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    client = FakeClient([tool("submit_booking_request", booking, "a"), text("Dạ em gửi sơ đồ ạ.")])
    Agent(store, client).reply("zalo:W2", "zalo", "ok")
    assert "khách CHƯA chọn giường" in json.dumps(client.calls[1], ensure_ascii=False)
    assert not [h for h in store.list_handoffs() if h["conv_key"] == "zalo:W2"]


def test_hold_without_phone_asks_customer(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    called = []
    monkeypatch.setattr(vexere, "hold_seats", lambda *a, **k: called.append(1) or ([], ["x"]))
    args = dict(HOLD_ARGS, customer_phone="")
    client = FakeClient([tool("hold_seats", args), text("Dạ anh/chị cho em xin số điện thoại ạ?")])
    Agent(store, client).reply("zalo:NP", "zalo", "Thủ đức, Huỳnh Ngọc Thông, 2005")
    assert not called
    assert "SỐ ĐIỆN THOẠI" in json.dumps(client.calls[1], ensure_ascii=False)
    assert not store.list_handoffs()


def test_wrong_transfer_info_message(store, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    sent = []
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "_send_to", lambda k: (lambda u: None, lambda t: sent.append(t)))
    monkeypatch.setattr(main.config, "ADMIN_TOKEN", "t")
    monkeypatch.setattr(main, "get_agent", lambda: type("A", (), {"note_sent": lambda self, k, t: None})())
    hid = store.add_handoff("zalo:W1", "zalo", {"reason_code": "PAYMENT_PROOF", "priority": "HIGH",
                                                 "summary": "Khách gửi ảnh chuyển khoản"})
    r = TestClient(main.app).post("/admin/wrong-transfer/zalo:W1", json={"handoff_id": hid},
                                  headers={"X-Admin-Token": "t"})
    assert r.status_code == 200
    assert sent == ["Dạ thông tin chuyển khoản chưa chính xác, quý khách vui lòng kiểm tra lại giúp em ạ."]
    assert "CHUYỂN KHOẢN SAI" in store.list_handoffs()[0]["summary"]


def test_receipt_mismatch_uses_staff_booking_card(monkeypatch, tmp_path):
    import app.main as main
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "m.db")))
    monkeypatch.setattr(main, "_agent", Agent(main.store, FakeClient([])))
    assert main.parse_vnd("+330,000 VND") == 330000 and main.parse_vnd("330.000,00đ") == 330000
    # vé do nhân viên đặt (không có đơn bot theo dõi): lấy giá từ phiếu đặt vé gần nhất
    main.store.add_handoff("zalo:M1", "zalo", {"reason_code": "BOOKING_REQUEST", "priority": "HIGH", "summary": "đặt vé"},
                           {"route": "Sài Gòn → Nha Trang", "travel_date": "09/12/2026", "departure_time": "20h00",
                            "rooms": "A2, A3", "ticket_price": "330.000đ"})
    monkeypatch.setattr(main.receipt, "read_receipt", lambda url: {
        "amount": "330.000đ", "time": "09:35", "date": "08/12/2026", "content": "", "receiver": "NGUYEN VAN B",
        "receiver_account": "123456", "receiver_bank": "", "bank": "VCB", "note": "MB_09:35 08/12/2026",
        "account_check": "SAI", "account_check_text": "⚠️ KHÔNG KHỚP tài khoản nhà xe: tên người nhận, số tài khoản. x"})
    alerts = []
    monkeypatch.setattr(main, "notify_staff", lambda t: alerts.append(t))
    assert main.handle_receipt("zalo:M1", "ZALO_OA", "https://x/a.jpg", lambda t: None)
    h = [x for x in main.store.list_handoffs() if x["reason_code"] == "PAYMENT_PROOF"][0]
    assert h["priority"] == "URGENT" and h["summary"].startswith("🚨 CHUYỂN KHOẢN KHÔNG KHỚP")
    assert "SAI TÀI KHOẢN NHẬN" in h["summary"] and "KHÁC GIÁ VÉ 660.000đ" in h["summary"]
    assert h["details"]["expected_amount"] == "660.000đ" and "🚨" in alerts[0]


def test_customer_image_saved_and_admin_only(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main
    from app import customer_images, receipt
    monkeypatch.setattr(main, "store", Store(str(tmp_path / "i.db")))
    monkeypatch.setattr(customer_images, "DIR", tmp_path / "imgs")
    monkeypatch.setattr(receipt, "download", lambda url: (b"\x89PNGfake", "image/png"))
    monkeypatch.setattr(main, "notify_staff", lambda t: None)
    monkeypatch.setattr(main.config, "ADMIN_TOKEN", "t")
    main.notify_image("zalo:I1", "https://x/1.png")
    main.notify_image("zalo:I1", "https://x/2.png")  # ảnh thứ 2 gắn vào cùng phiếu
    hs = main.store.list_handoffs()
    assert len(hs) == 1 and len(hs[0]["details"]["images"]) == 2
    name = hs[0]["details"]["images"][0]
    c = TestClient(main.app)
    assert c.get(f"/admin/customer-image/{name}").status_code == 401
    r = c.get(f"/admin/customer-image/{name}", headers={"X-Admin-Token": "t"})
    assert r.status_code == 200 and r.content == b"\x89PNGfake"
    assert c.get("/admin/customer-image/..%2F.env", headers={"X-Admin-Token": "t"}).status_code == 404


def test_pickup_must_be_in_list():
    from app import kb
    for ok in ("VP Q1", "Cây xăng PVOIL số 6", "Ngã tư Thủ Đức", "264 Mai Chí Thọ", "Trung chuyển Nha Trang: 12 Trần Phú"):
        assert kb.pickup_known(ok), ok
    for bad in ("Văn phòng Thủ Đức", "Nhà khách 12 Võ Văn Ngân", ""):
        assert not kb.pickup_known(bad), bad


def test_hold_rejects_unknown_pickup(store):
    agent = Agent(store, FakeClient([]))
    out = agent._hold_seats("zalo:P1", "zalo", dict(HOLD_ARGS, pickup_point="Văn phòng Thủ Đức"))
    assert out.startswith("NEED_PICKUP")


MOVE_ARGS = {"customer_phone": "0342547122", "customer_name": "Huỳnh Ngọc Thông",
             "old_route": "Sài Gòn - Nha Trang", "old_date": "20/12/2099", "old_time": "20:00", "old_seat": "B10",
             "new_route": "Sài Gòn - Nha Trang", "new_date": "21/12/2099", "new_time": "22:30", "new_seat": "a2",
             "pickup_point": "Cây xăng PVOIL số 6", "ticket_price": "330.000đ"}


def test_move_ticket_flow(store, monkeypatch):
    import datetime as dt
    import app.agent as agent_mod
    from app import vexere
    agent = Agent(store, FakeClient([]))
    # chưa từng đặt vé qua cuộc trò chuyện này => không xác minh được chủ vé => nhân viên
    assert agent._move_ticket("zalo:M1", "zalo", MOVE_ARGS).startswith("STAFF")
    assert agent._should_pause("move_ticket", {}, "zalo:M1")
    store.add_handoff("zalo:M1", "zalo", {"reason_code": "BOOKING_REQUEST", "customer_phone": "0342547122", "summary": "x"})
    # tự dời đang tắt => phiếu Dời vé cho nhân viên
    monkeypatch.setattr(vexere, "auto_move_enabled", lambda: False)
    out = agent._move_ticket("zalo:M1", "zalo", MOVE_ARGS)
    assert out.startswith("STAFF") and "tắt" in out
    card = [h for h in store.list_handoffs() if h["reason_code"] == "TICKET_MOVE"][-1]
    assert "B10" in card["summary"] and "A2" in card["summary"]
    # khác loại xe => nhân viên
    assert "khác loại xe" in agent._move_ticket("zalo:M1", "zalo", dict(MOVE_ARGS, new_route="Sài Gòn - Nha Trang (VIP)"))
    # sát giờ => nhân viên
    soon = (dt.datetime.now(agent_mod.VN_TZ) + dt.timedelta(hours=2))
    assert "4 tiếng" in agent._move_ticket("zalo:M1", "zalo", dict(
        MOVE_ARGS, old_date=soon.strftime("%d/%m/%Y"), old_time=soon.strftime("%H:%M")))
    # bật tự dời: bấm M thành công => gửi ảnh vé mới, không dừng bot
    monkeypatch.setattr(vexere, "auto_move_enabled", lambda: True)
    calls = []
    monkeypatch.setattr(vexere, "move_ticket", lambda o, n, p: (calls.append((o, n, p)) or ("MOVED", "")))
    out = agent._move_ticket("zalo:M1", "zalo", MOVE_ARGS)
    assert out.startswith("MOVED") and calls[0][1]["seat"] == "A2" and calls[0][2] == "0342547122"
    assert not agent._should_pause("move_ticket", {}, "zalo:M1") and agent.pending_after["zalo:M1"]
    # vé vừa dời không dời tiếp lần 2
    again = dict(MOVE_ARGS, old_date="21/12/2099", old_time="22:30", old_seat="A2", new_seat="C1")
    assert "1 lần" in agent._move_ticket("zalo:M1", "zalo", again)
    # giường mới bị người khác lấy => mời chọn lại
    monkeypatch.setattr(vexere, "move_ticket", lambda o, n, p: ("ERROR", "SEAT_TAKEN: giường A2 đã có người"))
    assert agent._move_ticket("zalo:M2x", "zalo", MOVE_ARGS).startswith("STAFF")  # khác cuộc trò chuyện
    store.add_handoff("zalo:M3", "zalo", {"reason_code": "BOOKING_REQUEST", "customer_phone": "0342547122", "summary": "x"})
    assert agent._move_ticket("zalo:M3", "zalo", dict(MOVE_ARGS, old_seat="C9")).startswith("SEAT_TAKEN")


def test_more_seats_than_people_asks_customer(store, monkeypatch):
    from app import vexere
    import app.agent as agent_mod
    calls = []
    monkeypatch.setattr(vexere, "hold_seats", lambda *a, **k: (calls.append(a) or (list(a[3]), [])))
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: None)
    agent = Agent(store, FakeClient([]))
    agent._people["zalo:S4"] = 2  # khách nói "đặt 2 vé"
    four = dict(HOLD_ARGS, seats=["A1", "A2", "B1", "B2"], total_amount=1320000)
    out = agent._hold_seats("zalo:S4", "zalo", four)
    assert out.startswith("NEED_INFO") and "đi 2 người mà chọn 4 giường" in out and not calls
    # khách chọn lại đúng 2 giường => đặt bình thường
    assert agent._hold_seats("zalo:S4", "zalo", dict(HOLD_ARGS, seats=["A1", "A2"])).startswith(("HELD", "PARTIAL"))
    # hoặc khách xác nhận lấy cả 4 giường (bot gọi lại y như cũ) => đặt 4 giường
    agent._people["zalo:S5"] = 2
    agent._hold_seats("zalo:S5", "zalo", four)
    assert agent._hold_seats("zalo:S5", "zalo", four).startswith(("HELD", "PARTIAL"))
    # đếm đúng "2 vé" từ tin khách
    assert agent_mod._PEOPLE_RE.findall("đặt 2 vé sg nha trang") == ["2"]


def test_self_correction_and_fewer_seats():
    from app.agent import known_info
    assert known_info(["đặt 2 vé", "chọn A1 A2", "à nhầm, A3 A4 nha"]) == \
        "2 người; giường A3, A4; KHÁCH ĐÃ SỬA, BỎ thông tin cũ: giường A1, A2"
    assert "SĐT 0909123456; KHÁCH ĐÃ SỬA" in known_info(["sdt 0342547122", "xin lỗi số đúng là 0909123456"])
    assert known_info(["đi 2 người", "à 3 người nha em"]).startswith("3 người (MỚI NHẤT")
    assert known_info(["A2", "A4"]).endswith("giường A2, A4")  # chọn rải nhiều tin: vẫn giữ cả 2


def test_fewer_seats_than_people_asks(store, monkeypatch):
    from app import vexere
    import app.agent as agent_mod
    monkeypatch.setattr(vexere, "hold_seats", lambda *a, **k: (list(a[3]), []))
    monkeypatch.setattr(agent_mod, "notify_staff", lambda t: None)
    agent = Agent(store, FakeClient([]))
    agent._people["zalo:F1"] = 3
    out = agent._hold_seats("zalo:F1", "zalo", HOLD_ARGS)
    assert out.startswith("NOT_ENOUGH") and "cần 3" in out
    assert agent._hold_seats("zalo:F1", "zalo", HOLD_ARGS).startswith("NOT_ENOUGH")  # hỏi lại cũng không cho
    # có bé nhỏ nằm chung => hỏi lại, khách xác nhận thì được
    agent._people["zalo:F2"], agent._kids["zalo:F2"] = 3, True
    assert "chọn thêm 1 giường" in agent._hold_seats("zalo:F2", "zalo", HOLD_ARGS)
    assert agent._hold_seats("zalo:F2", "zalo", HOLD_ARGS).startswith(("HELD", "PARTIAL"))


def test_cargo_refers_to_cargo_phone():
    from app import kb
    from app.prompt import SYSTEM_PROMPT
    assert "0867112879" in SYSTEM_PROMPT and "Phòng hàng" in SYSTEM_PROMPT
    assert "0867112879" in kb.query("CARGO_SHIPPING", "gửi xe máy ra nha trang bao nhiêu")


def test_group_invite_only_once(store):
    from app.agent import GROUP_LINK
    from app.prompt import SYSTEM_PROMPT
    assert GROUP_LINK in SYSTEM_PROMPT
    bye = f"Dạ em cảm ơn anh/chị đã liên hệ Phúc An Express ạ.\n\nAnh/chị tham gia nhóm Zalo của nhà xe để nhận thông tin ưu đãi về vé nha: {GROUP_LINK}"
    client = FakeClient([text(bye), text(bye)])
    agent = Agent(store, client)
    assert GROUP_LINK in agent.reply("zalo:G1", "zalo", "cảm ơn em")
    again = agent.reply("zalo:G1", "zalo", "ok em")
    assert GROUP_LINK not in again and again.startswith("Dạ em cảm ơn")
    assert "KHÔNG gửi lại link nhóm" in json.dumps(client.calls[-1], ensure_ascii=False)


def test_booking_missing_info_not_sent_to_staff(store):
    # khách chưa báo điểm đón, chưa cho năm sinh => bot phải tự hỏi, KHÔNG gửi điều hành
    b = dict(BOOKING, pickup_point="", birth_year="")
    client = FakeClient([tool("submit_booking_request", b), text("Dạ anh/chị cho em xin điểm đón và năm sinh ạ.")])
    Agent(store, client).reply("zalo:N1", "ZALO_OA", "chốt giúp em")
    assert not store.is_paused("zalo:N1") and store.list_handoffs() == []
    res = client.calls[1][-1]["content"][0]
    assert res.get("is_error") and "điểm đón" in res["content"] and "năm sinh" in res["content"]
    # điểm đón không có trong danh sách cũng không gửi
    client = FakeClient([tool("submit_booking_request", dict(BOOKING, pickup_point="Văn phòng Thủ Đức")), text("Dạ.")])
    Agent(store, client).reply("zalo:N2", "ZALO_OA", "ok")
    assert store.list_handoffs() == [] and "không có trong danh sách" in client.calls[1][-1]["content"][0]["content"]


def test_bot_does_itself_before_handoff(store):
    h = {"reason_code": "BOOKING_REQUEST", "priority": "NORMAL", "customer_phone": "", "booking_code": "",
         "summary": "Khách muốn đặt vé"}
    client = FakeClient([tool("handoff_to_human", h), text("Dạ anh/chị đi ngày nào ạ?")])
    Agent(store, client).reply("zalo:N3", "ZALO_OA", "đặt vé")
    assert store.list_handoffs() == [] and not store.is_paused("zalo:N3")
    assert "BOT_CAN_DO" in client.calls[1][-1]["content"][0]["content"]
    # chưa tra tài liệu mà định chuyển OUT_OF_SCOPE => tra trước
    h2 = dict(h, reason_code="OUT_OF_SCOPE", summary="hỏi chó mèo")
    client = FakeClient([tool("handoff_to_human", h2), text("Dạ.")])
    Agent(store, client).reply("zalo:N4", "ZALO_OA", "mang chó được không")
    assert store.list_handoffs() == [] and "query_knowledge_base" in client.calls[1][-1]["content"][0]["content"]
    # khiếu nại / khách muốn gặp người thật vẫn chuyển ngay
    h3 = dict(h, reason_code="COMPLAINT", summary="xe trễ")
    Agent(store, FakeClient([tool("handoff_to_human", h3), text("Dạ.")])).reply("zalo:N5", "ZALO_OA", "xe trễ quá")
    assert store.is_paused("zalo:N5")


def test_midway_stop_uses_main_route_times():
    from app.prompt import SYSTEM_PROMPT
    assert "KHÔNG BIẾT GIỜ ĐÓN Ở CHẶNG GIỮA" in SYSTEM_PROMPT and "Nha Trang → Vũng Tàu: VIP 21h00" in SYSTEM_PROMPT
    assert "báo giờ chạy của tuyến chính" in kb.query("TICKET_BOOKING", "từ cam ranh về sài gòn mấy giờ")


def test_vip_seat_map_route_and_hour():
    from app import vexere
    assert vexere.fix_route("Sài Gòn - Nha Trang", "22h15") == "Sài Gòn - Nha Trang (VIP)"
    assert vexere.fix_route("Nha Trang - Sài Gòn (VIP)", "20:30") == "Nha Trang - Sài Gòn"
    assert vexere.fix_route("Vũng Tàu - Nha Trang", "20:30") == "Vũng Tàu - Nha Trang (VIP)"
    seats = [{"code": "VIP1", "pos": "1_1_1", "free": True}]
    # trang xe VIP ghi giờ kèm chữ => vẫn nhận đúng chuyến
    assert vexere.summarize("Sài Gòn - Nha Trang (VIP)", "09/12/2026", "22:15",
                            {"seats": seats, "head": ["22:15 - VIP"]}).startswith("OK")
    out = vexere.summarize("X", "09/12/2026", "22:15", {"seats": seats, "head": ["20:00"]})
    assert out.startswith("NOT_FOUND") and "trên trang thấy: 20:00" in out


def test_midway_segment_maps_to_main_route():
    from app import vexere
    from app.agent import known_info
    assert vexere.main_route("sài gòn đi cam ranh vip") == ("Sài Gòn - Nha Trang (VIP)", True)
    assert vexere.main_route("từ cam ranh về sài gòn")[0] == "Nha Trang - Sài Gòn"
    assert vexere.main_route("vũng tàu ra phan rang")[0] == "Vũng Tàu - Nha Trang (VIP)"
    assert vexere.fix_route("Sài Gòn - Cam Ranh (VIP)", "22:15") == "Sài Gòn - Nha Trang (VIP)"
    k = known_info(["sài gòn cam ranh xe vip tối mai còn phòng ko"])
    assert 'TUYẾN CHÍNH "Sài Gòn - Nha Trang (VIP)"' in k and "khu vực đón: cam ranh" not in k


def test_midway_same_listed_price():
    from app.prompt import SYSTEM_PROMPT
    assert "CÙNG 1 GIÁ" in SYSTEM_PROMPT and "giá niêm yết" in kb.query("TICKET_BOOKING", "sài gòn đi cam ranh giá bao nhiêu")


def test_vip_layout_hour_fixes():
    from app import vexere
    assert vexere.fix_hour("Vũng Tàu - Nha Trang (VIP)", "20h10") == "20:30"
    assert vexere.fix_hour("Nha Trang - Vũng Tàu (VIP)", "21:00") == "21:00"
    seats = [{"code": "VIP1", "pos": "1_1_1", "free": True}]
    # tiêu đề chuyến VIP trên Vexere: "21:30 (18:30)"
    assert vexere.summarize("Nha Trang - Sài Gòn (VIP)", "09/12/2026", "21:30",
                            {"seats": seats, "head": ["21:30 (18:30)"]}).startswith("OK")


def test_tet_lunar_2027_prices_and_rules(store):
    from app.agent import tet_status
    assert tet_status("Sài Gòn - Nha Trang", "30/01/2027") == "TET"
    assert tet_status("Vũng Tàu - Nha Trang (VIP)", "08/02/2027") == "TET"
    assert tet_status("Sài Gòn - Nha Trang", "09/02/2027") == "NO_PRICE"
    assert tet_status("Nha Trang - Sài Gòn (VIP)", "15/02/2027") == "TET"
    assert tet_status("Nha Trang - Sài Gòn", "01/02/2027") == "NO_PRICE"
    assert tet_status("Nha Trang - Sài Gòn", "16/02/2027") == "" and tet_status("Sài Gòn - Nha Trang", "29/01/2027") == ""
    out = kb.query("TICKET_BOOKING", "giá vé tết sài gòn nha trang")
    assert "650.000đ" in out and "920.000đ" in out and "Không hỗ trợ mang thú cưng" in out
    ag = Agent(store, FakeClient([]))
    # ngày Tết => nhân viên trả lời, bot không tự đặt
    a = dict(HOLD_ARGS, travel_date="02/02/2027", ticket_price="330.000đ", total_amount=330000)
    r = ag._hold_seats("zalo:T1", "zalo", a)
    assert r.startswith("TET_STAFF")
    # vé Tết không dời
    m = ag._move_ticket("zalo:T1", "zalo", {"customer_phone": "0901234567", "customer_name": "A",
        "old_route": "Sài Gòn - Nha Trang", "old_date": "02/02/2027", "old_time": "20:00", "old_seat": "A1",
        "new_route": "Sài Gòn - Nha Trang", "new_date": "03/02/2027", "new_time": "20:00", "new_seat": "A2",
        "pickup_point": "x", "ticket_price": "650.000đ"})
    assert m.startswith("NO_CHANGE_TET") and store.list_handoffs() == []


def test_no_double_room_on_tet(store):
    a = dict(HOLD_ARGS, route="Sài Gòn - Nha Trang (VIP)", travel_date="01/02/2027", seats=["VIP1"],
             double_room=True, ticket_price="920.000đ", total_amount=920000)
    r = Agent(store, FakeClient([]))._hold_seats("zalo:T2", "zalo", a)
    assert r.startswith("TET_STAFF")
    assert "Dịp LỄ, TẾT KHÔNG BÁN phòng đôi" in kb.query("TICKET_BOOKING", "phòng đôi giá bao nhiêu")


def test_route_direction_and_mismatch_guard(store):
    from app import vexere
    from app.agent import _direction
    assert vexere.direction("đặt vé nha trang vũng tàu tối mai") == "Nha Trang - Vũng Tàu"
    assert vexere.direction("dat ve nha trang vung tau") == "Nha Trang - Vũng Tàu"
    assert vexere.direction("vung tau ra nha trang") == "Vũng Tàu - Nha Trang"
    assert _direction("đi vũng tàu ngày 12") == "Nha Trang → Vũng Tàu"
    ag = Agent(store, FakeClient([]))
    ag._said_route["zalo:R1"] = "Nha Trang - Vũng Tàu"
    r = ag._hold_seats("zalo:R1", "zalo", dict(HOLD_ARGS))  # AI định đặt Sài Gòn - Nha Trang
    assert r.startswith("ROUTE_MISMATCH") and 'route="Nha Trang - Vũng Tàu (VIP)"' in r
    assert ag._check_seats("zalo:R1", {"route": "Nha Trang - Vũng Tàu (VIP)", "travel_date": "12/12/2026",
                                       "departure_time": "21:00"}) != r  # đúng tuyến thì không chặn


def test_old_ticket_image_gives_passengers_not_trip():
    from app import main, receipt
    from app.agent import known_info
    url = "https://img/x.jpg"
    receipt._parsed[url] = {"is_receipt": False, "is_ticket": True, "phone": "0912412451",
                            "passengers": [{"name": "Nguyễn Văn Thông", "birth_year": "1992"}],
                            "route": "Sài Gòn - Nha Trang", "travel_date": "01/11/2026", "departure_time": "20:00",
                            "seats": "A7", "pickup": "Ngã 4 Thủ Đức"}
    t = main.image_mark(url)
    assert "Nguyễn Văn Thông (1992)" in t and "SĐT 0912412451" in t and receipt.OLD_TICKET_SEP in t
    k = known_info([t.split(receipt.OLD_TICKET_SEP)[0], "đi như vé này, nha trang về vũng tàu 12/12"])
    assert "0912412451" in k and "1992" in k and "A7" not in k and "01/11" not in k
    assert main.image_mark("https://img/other.jpg") == main.IMAGE_MARK


def test_chat_asn_guards(store):
    from app.agent import said_hour
    from app.prompt import SYSTEM_PROMPT
    assert said_hour(["tối mai NT vũng tau", "tt tại văn phòng tối mai chuyến 21h", "có 2ng và 1 bé 7t"]) == "21:00"
    ag = Agent(store, FakeClient([]))
    ag._said_route["zalo:A"], ag._said_hour["zalo:A"] = "Nha Trang - Vũng Tàu", "21:00"
    args = {"route": "Nha Trang - Vũng Tàu (VIP)", "travel_date": "11/12/2026", "departure_time": "20:00"}
    assert ag._check_seats("zalo:A", args).startswith("HOUR_MISMATCH")
    # trẻ em xe VIP: nhắc phụ thu 1 lần
    ag._said_hour["zalo:A"] = "20:00"
    ag._kids["zalo:A"] = True
    h = dict(HOLD_ARGS, route="Nha Trang - Vũng Tàu (VIP)", travel_date="11/12/2026", seats=["VIP1", "VIP2"],
             ticket_price="450.000đ x 2", total_amount=900000)
    assert ag._hold_seats("zalo:A", "zalo", h).startswith("KID_PRICE")
    assert "BÁM SÁT KHÁCH" in SYSTEM_PROMPT and "KHÔNG phải đi tối nay" in SYSTEM_PROMPT


def test_reply_superseded_when_customer_sends_more(store, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "store", store)
    ag = Agent(store, FakeClient([text("Dạ anh/chị đi mấy người ạ?"), text("Dạ 2 người chuyến 21h ạ.")]))
    monkeypatch.setattr(main, "get_agent", lambda: ag)
    main._burst_seq["zalo:S"] = 1
    orig = ag.reply
    def reply_and_new_msg(*a, **k):
        out = orig(*a, **k)
        main._burst_seq["zalo:S"] = 2  # khách nhắn thêm trong lúc bot đang soạn
        return out
    monkeypatch.setattr(ag, "reply", reply_and_new_msg)
    assert main.reply_fresh("zalo:S", "zalo", "tối mai NT vũng tàu") is main.SUPERSEDED
    assert store.load_messages("zalo:S") == [] and "vũng tàu" in store.get_kv("carry:zalo:S")
    monkeypatch.setattr(ag, "reply", orig)
    assert main.reply_fresh("zalo:S", "zalo", "2 người 21h") == "Dạ 2 người chuyến 21h ạ."
    assert store.get_kv("carry:zalo:S") == ""
    assert "tối mai NT vũng tàu" in str(store.load_messages("zalo:S"))


def test_wrong_trip_on_page_is_refused():
    from app import vexere
    trip = {"hour": "20:00", "date": "11/12/2026", "route": "Sài Gòn - Nha Trang"}
    assert "Sài Gòn - Nha Trang" in vexere.trip_problem(trip, "Nha Trang - Vũng Tàu (VIP)", "11/12/2026", "21:00")
    assert vexere.trip_problem(trip, "Sài Gòn - Nha Trang (VIP)", "11/12/2026", "20:00")  # thường ≠ VIP
    assert vexere.trip_problem(dict(trip, route="Nha Trang - Vũng Tàu (VIP)", hour="21:00"),
                               "Nha Trang - Vũng Tàu (VIP)", "11/12/2026", "21:00") == ""
    out = vexere.summarize("Nha Trang - Vũng Tàu (VIP)", "11/12/2026", "21:00",
                           {"seats": [{"code": "A1", "pos": "1_1_1", "free": True}], "trip": trip})
    assert out.startswith("NOT_FOUND")


def test_on_route_trip_never_handed_off_as_not_served(store):
    # bot định chuyển điều hành vì tưởng nhà xe "chỉ chạy SG⇄Ninh Hòa" => chặn, nhắc tuyến có chạy
    h = {"reason_code": "OUT_OF_SCOPE", "priority": "NORMAL", "customer_phone": "", "booking_code": "",
         "summary": "Khách yêu cầu đặt vé Sài Gòn → Nha Trang ngày mai. Nhà xe chỉ chạy SG⇄Ninh Hòa và VT⇄Ninh Hòa."}
    client = FakeClient([tool("query_knowledge_base", {"category": "TICKET_BOOKING", "query": "tuyến"}),
                         tool("handoff_to_human", h), text("Dạ có chuyến 20h00, 22h30 ạ.")])
    Agent(store, client).reply("zalo:R1", "ZALO_OA", "mai đi sài gòn ra nha trang")
    assert store.list_handoffs() == []
    out = client.calls[2][-1]["content"][0]["content"]
    assert "ON_ROUTE" in out and "Quốc lộ 1A" in out and "Quốc lộ 51" in out
    # chặng giữa Vũng Tàu → Cam Ranh cũng là tuyến có chạy
    h2 = dict(h, summary="Khách hỏi Bà Rịa đi Cam Ranh, nhà xe không có tuyến này")
    client = FakeClient([tool("handoff_to_human", h2), text("Dạ có ạ.")])
    Agent(store, client).reply("zalo:R2", "ZALO_OA", "bà rịa đi cam ranh có xe không")
    assert store.list_handoffs() == [] and "ON_ROUTE" in client.calls[1][-1]["content"][0]["content"]
    assert "DỌC QUỐC LỘ 1A" in kb.query("TICKET_BOOKING", "sài gòn đi phan rang có xe không")


def test_returning_customer_gets_earlier_context(store):
    import json as _json
    from app import booking_flow
    conv = "zalo:BACK1"
    a = Agent(store, FakeClient([text("Dạ em đã giữ giường A5 cho anh/chị ạ.")]))
    a.reply(conv, "ZALO_OA", "đặt cho c 1 vé sg ra nt 20h ngày 15/12")
    booking_flow.start(store, conv, "ZALO_OA", {"route": "Sài Gòn - Nha Trang", "departure_time": "20:00",
                       "travel_date": "15/12/2026", "rooms": "A5", "customer_name": "Lan",
                       "customer_phone": "0901234567"}, 330000)
    # 2 ngày sau khách quay lại: hội thoại đã reset nhưng bot vẫn biết vé + SĐT
    store._db.execute("UPDATE conversations SET updated_at=updated_at-172800")
    raw = _json.loads(store.get_kv(booking_flow.PREFIX + conv)); raw["ts"] -= 172800
    store.set_kv(booking_flow.PREFIX + conv, _json.dumps(raw))
    client = FakeClient([text("Dạ được ạ.")])
    Agent(store, client).reply(conv, "ZALO_OA", "mai c ck dc k?")
    sent = client.calls[0][-1]["content"]
    assert "NGỮ CẢNH LẦN NHẮN TRƯỚC" in sent and "0901234567" in sent and "A5" in sent and "15/12/2026" in sent
    assert "sg ra nt 20h" in sent and "KHÔNG hỏi lại SĐT" in sent
    # khách mới hoàn toàn: không có ngữ cảnh cũ
    client = FakeClient([text("Dạ.")])
    Agent(store, client).reply("zalo:NEW9", "ZALO_OA", "chào")
    assert "NGỮ CẢNH" not in client.calls[0][-1]["content"]


def test_seat_wish_adjacent_lower_floor(store, monkeypatch):
    from app import vexere
    # tầng dưới: A1..A6 (2 dãy x 3 hàng), tầng trên B1..B6; trống A2, A4, A6 (cùng dãy dọc) và B1, B2
    seats = []
    for f, p in ((1, "A"), (2, "B")):
        for i in range(6):
            r, c = i // 2 + 1, (i % 2) * 2 + 1
            code = f"{p}{i + 1}"
            seats.append({"code": code, "pos": f"{f}_{r}_{c}", "free": code in ("A2", "A4", "A6", "B1", "B2")})
    g = vexere.seat_groups(seats, 3)
    assert g == {1: [["A2", "A4", "A6"]]}
    hints = vexere.seat_hints(seats)
    assert "tầng dưới: A2, A4, A6" in hints and "Nhóm 3 giường liền nhau còn trống: tầng dưới: A2+A4+A6" in hints
    assert "Nhóm 4 giường liền nhau còn trống: KHÔNG còn" in hints
    out = vexere.summarize("Nha Trang - Sài Gòn", "08/02/2027", "21:00", {"seats": seats})
    assert out.startswith("OK") and "Nhóm 2 giường liền nhau" in out
    # bot định chuyển điều hành "sắp xếp 3 giường liền nhau tầng dưới" => nhắc tự tra sơ đồ
    monkeypatch.setattr(vexere, "enabled", lambda: True)
    h = {"reason_code": "CUSTOMER_REQUEST", "priority": "NORMAL", "customer_phone": "0901234567", "booking_code": "",
         "summary": "Khách yêu cầu sắp xếp 3 giường liền nhau tầng dưới ngày 08/02/2027"}
    client = FakeClient([tool("handoff_to_human", h), text("Dạ.")])
    Agent(store, client).reply("zalo:SW1", "ZALO_OA", "cho c 3 giường liền nhau tầng dưới")
    assert store.list_handoffs() == []
    nudge = client.calls[1][-1]["content"][0]["content"]
    assert "check_seats" in nudge and "còn lại những giường này thôi" in nudge
    from app.prompt import SYSTEM_PROMPT
    assert "KHÁCH XIN GIƯỜNG THEO Ý" in SYSTEM_PROMPT


def test_system_error_card_explains_cause(store):
    import anthropic, httpx
    req = httpx.Request("POST", "https://x")
    e = anthropic.AuthenticationError("invalid x-api-key", response=httpx.Response(401, request=req), body=None)
    assert "KHÓA API SAI" in explain_error(e)
    e = anthropic.BadRequestError("Your credit balance is too low", response=httpx.Response(400, request=req), body=None)
    assert "HẾT TIỀN" in explain_error(e)
    assert "sk-proj-abcdefghijk" not in explain_error(ValueError("Incorrect API key provided: sk-proj-abcdefghijk123"))

    class _M:
        @staticmethod
        def create(**kw):
            raise anthropic.APIConnectionError(request=req)

    class Boom:
        messages = _M

        class beta:
            messages = _M
    Agent(store, Boom()).reply("zalo:ERR1", "ZALO_OA", "Hi")
    s = store.list_handoffs()[0]["summary"]
    assert "Nguyên nhân" in s and "kết nối" in s


def test_openai_model_deprecated_auto_switch(monkeypatch):
    import httpx, openai
    from app import agent_openai
    ids = ["gpt-5-mini", "gpt-5.2-mini", "gpt-5.2", "gpt-5.2-mini-2026-01-01", "gpt-5.2-nano", "gpt-realtime-mini",
           "gpt-4o-mini-tts", "o3", "text-embedding-3-small"]
    assert agent_openai.pick_model(ids, "gpt-5-mini") == "gpt-5.2-mini"
    monkeypatch.setattr(config, "OPENAI_MODEL", "gpt-5-mini")
    req = httpx.Request("POST", "https://x")
    used = []

    class Comp:
        @staticmethod
        def create(**kw):
            used.append(kw["model"])
            if kw["model"] == "gpt-5-mini":
                raise openai.NotFoundError("The model `gpt-5-mini` has been deprecated",
                                           response=httpx.Response(404, request=req), body=None)
            return "ok"

    class Client:
        class chat:
            completions = Comp

        class models:
            @staticmethod
            def list():
                return [type("M", (), {"id": i}) for i in ids]

    assert agent_openai.chat(Client(), messages=[]) == "ok"
    assert used == ["gpt-5-mini", "gpt-5.2-mini"] and config.OPENAI_MODEL == "gpt-5.2-mini"
    e = openai.NotFoundError("The model `gpt-5-mini` has been deprecated", response=httpx.Response(404, request=req), body=None)
    assert "MODEL AI ĐÃ BỊ NGƯNG" in explain_error(e)


def test_openai_reasoning_effort_not_supported_with_tools(monkeypatch):
    import httpx, openai
    from app import agent_openai
    req = httpx.Request("POST", "https://x")
    seen = []

    class Comp:
        @staticmethod
        def create(**kw):
            seen.append(kw.get("reasoning_effort"))
            if kw.get("reasoning_effort") not in (None, "none"):
                raise openai.BadRequestError(
                    "Function tools with reasoning_effort are not supported for gpt-5.4-mini in /v1/chat/completions. "
                    "To use function tools, use /v1/responses or set reasoning_effort to 'none'.",
                    response=httpx.Response(400, request=req), body=None)
            return "ok"

    class Client:
        class chat:
            completions = Comp

    agent_openai._STYLE_FIX.pop("gpt-5.4-mini", None)
    assert agent_openai.chat(Client(), model="gpt-5.4-mini", messages=[], tools=[]) == "ok"
    assert seen == ["low", "none"]
    agent_openai.chat(Client(), model="gpt-5.4-mini", messages=[], tools=[])
    assert seen[-1] == "none" and len(seen) == 3  # lần sau gọi thẳng tham số đã chỉnh


def test_hold_without_seat_sends_map_instead_of_asking_more(store, monkeypatch, tmp_path):
    from app import seatmap, vexere
    seats = [{"code": "VIP1", "pos": "1_1_1", "free": True}, {"code": "VIP2", "pos": "1_1_3", "free": False}]
    monkeypatch.setattr(seatmap, "DIR", tmp_path / "maps")
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK: còn 1/2 giường trống (VIP1).\nSƠ ĐỒ CHỮ (x):\n...", seats))
    a = Agent(store, FakeClient([]))
    a._people["zalo:NS1"] = 1
    args = {"route": "Sài Gòn - Nha Trang (VIP)", "travel_date": "13/12/2026", "departure_time": "22:15", "seats": [],
            "customer_name": "An", "customer_phone": "0901234567", "birth_year": "2005", "pickup_point": "PVOIL"}
    out = a._hold_seats("zalo:NS1", "ZALO_OA", args)
    assert out.startswith("NO_SEAT_CHOSEN") and "TỰ GỬI" in out and "NOT_ENOUGH" not in out
    assert a.pending_images["zalo:NS1"]
    # khách chưa nói chiều đi => nhắc bot hỏi chiều, không tự đoán
    client = FakeClient([text("Dạ anh/chị đi từ đâu đến đâu ạ?")])
    Agent(store, client).reply("zalo:NS2", "ZALO_OA", "Đặt vé xe 22 phòng ngày mai")
    assert "CHƯA nói chiều đi" in client.calls[0][-1]["content"]
    client = FakeClient([text("Dạ.")])
    Agent(store, client).reply("zalo:NS3", "ZALO_OA", "đặt vé sg ra nt mai")
    assert "CHƯA nói chiều đi" not in client.calls[0][-1]["content"]


def test_followup_when_booking_unfinished(store, monkeypatch):
    import time as _t
    from app import followup
    real_quiet = followup.quiet
    monkeypatch.setattr(followup, "quiet", lambda now=None: False)
    client = FakeClient([text("Dạ anh/chị đi ngày nào ạ?"), text("Dạ anh/chị chốt đi ngày nào để em giữ chỗ ạ?")])
    a = Agent(store, client)
    a.reply("zalo:F1", "ZALO_OA", "đặt vé sg ra nt")
    assert followup.due(store) == []                      # chưa tới 10 phút
    later = _t.time() + 11 * 60
    assert followup.due(store, later) == [("zalo:F1", "ZALO_OA", 1)]
    msg = a.followup("zalo:F1", 1)
    assert msg.startswith("Dạ") and "KHÁCH CHƯA TRẢ LỜI" in client.calls[1][-1]["content"]
    followup.mark(store, "zalo:F1", 1)
    assert followup.due(store, _t.time() + 60) == []      # lần 2 phải đợi 3 tiếng
    assert followup.due(store, _t.time() + 3 * 3600 + 5) == [("zalo:F1", "ZALO_OA", 2)]
    followup.mark(store, "zalo:F1", 2)
    assert followup.due(store, _t.time() + 9 * 3600) == []  # tối đa 2 lần
    # khách nói không đặt nữa => không nhắc
    a = Agent(store, FakeClient([text("Dạ anh/chị đi ngày nào ạ?"), text("Dạ vâng ạ.")]))
    a.reply("zalo:F2", "ZALO_OA", "đặt vé sg ra nt")
    a.reply("zalo:F2", "ZALO_OA", "thôi để sau nha em")
    assert a.followup("zalo:F2", 1) is None
    # chào hỏi không phải đặt vé, bot không hỏi gì => không nhắc
    a = Agent(store, FakeClient([text("Dạ em chào anh/chị ạ.")]))
    a.reply("zalo:F3", "ZALO_OA", "hi")
    assert a.followup("zalo:F3", 1) is None
    # nhân viên đang xử lý (bot tạm dừng) => không nhắc
    store.pause("zalo:F1")
    assert a.followup("zalo:F1", 1) is None
    assert real_quiet(_t.mktime((2026, 12, 12, 16, 0, 0, 0, 0, 0)) - _t.timezone)  # 23h VN
    assert not real_quiet(_t.mktime((2026, 12, 12, 5, 0, 0, 0, 0, 0)) - _t.timezone)  # 12h trưa VN


def test_reply_always_has_next_step_while_booking(store):
    from app.prompt import SYSTEM_PROMPT
    assert "LUÔN CÓ BƯỚC TIẾP THEO" in SYSTEM_PROMPT
    client = FakeClient([text("Dạ xe VIP 450.000đ/phòng 1 người ạ."),
                         text("Dạ xe VIP 450.000đ/phòng 1 người ạ. Anh/chị đi ngày nào để em kiểm tra chỗ ạ?")])
    out = Agent(store, client).reply("zalo:NX1", "ZALO_OA", "xe 22 phòng sg ra nt giá sao")
    assert out.endswith("kiểm tra chỗ ạ?") and "BƯỚC TIẾP THEO" in client.calls[1][-1]["content"]
    # khách nói thôi / chỉ chào hỏi => không ép thêm câu hỏi
    client = FakeClient([text("Dạ vâng ạ, khi nào cần anh/chị nhắn em nha.")])
    Agent(store, client).reply("zalo:NX2", "ZALO_OA", "thôi để sau đặt vé nha em")
    assert len(client.calls) == 1
    client = FakeClient([text("Dạ em chào anh/chị ạ.")])
    Agent(store, client).reply("zalo:NX3", "ZALO_OA", "hi")
    assert len(client.calls) == 1


def test_vip21_never_sold(monkeypatch):
    from app import vexere
    seats = [{"code": "VIP20", "pos": "2_5_1", "free": True}, {"code": "VIP21", "pos": "2_6_1", "free": True}]
    out = vexere.summarize("Sài Gòn - Nha Trang (VIP)", "13/12/2026", "22:15", {"seats": seats})
    assert "còn 1/2" in out and "VIP21" not in out.split("\n")[0].split("(")[-1]
    assert seats[1]["free"] is False  # ảnh sơ đồ tô đỏ
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    held, errs = vexere.hold_seats("Sài Gòn - Nha Trang (VIP)", "13/12/2026", "22:15", ["vip21"], "An", "0901234567")
    assert held == [] and "NOT_FOR_SALE" in errs[0]


def test_day_trips_include_extra_morning_trip(store, monkeypatch):
    from app import vexere
    cands = [{"time": "21:00", "tag": "div", "cls": "header", "parent": "x", "text": "21:00 (18:30)"},
             {"time": "11:30", "tag": "li", "cls": "trip-item", "parent": "trips", "text": "11:30 - 32 giường"},
             {"time": "20:30", "tag": "li", "cls": "trip-item", "parent": "trips", "text": "20:30"},
             {"time": "21:00", "tag": "li", "cls": "trip-item", "parent": "trips", "text": "21:00"},
             {"time": "15:57", "tag": "span", "cls": "clock", "parent": "top", "text": "15:57"}]
    assert vexere.pick_trip_times(cands) == ["11:30", "20:30", "21:00"]
    assert vexere.pick_trip_times(cands[:1]) == []  # chỉ 1 ô => không chắc, bỏ
    monkeypatch.setattr(vexere, "day_trips", lambda r, d, h="": ["11:30", "20:30", "21:00"] if "VIP" not in r else ["21:30"])
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK", [{"code": "A1", "pos": "1_1_1", "free": True}]))
    out = Agent(store, FakeClient([]))._trips_on_date({"direction": "Nha Trang → Sài Gòn", "travel_date": "20/12/2026"})
    assert "11h30 xe thường 32 giường" in out and "chuyến THÊM" in out and "21h30 xe VIP" in out
    from app.prompt import SYSTEM_PROMPT
    assert "CHUYẾN SÁNG/TRƯA/TĂNG CƯỜNG" in SYSTEM_PROMPT


def test_bot_never_claims_hold_without_holding(store):
    """Ảnh khách: 'Có' -> bot 'xác nhận đi 22h15 là em giữ vé luôn ạ' rồi 'vé đã được giữ rồi' dù chưa giữ gì."""
    client = FakeClient([text("Dạ anh/chị xác nhận đi chuyến 22h15 là em giữ vé luôn ạ."),
                         text("Dạ anh/chị đi ngày nào và mấy người để em kiểm tra giường trống ạ?")])
    out = Agent(store, client).reply("zalo:FH1", "ZALO_OA", "đặt vé sg ra ninh hoà chuyến trễ nhất, có")
    assert "giữ vé luôn" not in out and out.endswith("?")
    assert "CHƯA giữ được giường nào" in client.calls[1][-1]["content"]
    client = FakeClient([text("Dạ vé của anh/chị đã được giữ rồi ạ."), text("Dạ vé của anh/chị đã được giữ rồi ạ.")])
    out = Agent(store, client).reply("zalo:FH2", "ZALO_OA", "vé đâu")
    assert "đã được giữ" not in out and out.endswith("?")  # vẫn nói sai => câu hỏi mặc định
    # câu hỏi / điều kiện thì không phải nói sai
    client = FakeClient([text("Dạ anh/chị muốn em giữ chuyến 22h15 luôn không ạ?")])
    Agent(store, client).reply("zalo:FH3", "ZALO_OA", "sg ra nt 20/12 đặt vé 1 người")
    assert len(client.calls) == 1


def test_one_place_only_asks_where_from(store):
    client = FakeClient([text("Dạ anh/chị đi từ Sài Gòn ra Ninh Hòa hay từ Ninh Hòa về ạ?")])
    Agent(store, client).reply("zalo:NH1", "ZALO_OA", "Muốn đặt vé đi ninh hoà thì sao")
    assert "CHƯA rõ đi TỪ đâu" in client.calls[0][-1]["content"]


def test_second_ticket_reuses_customer_info(store):
    from app import booking_flow
    a = Agent(store, FakeClient([]))
    args = {"customer_name": "Nguyễn An", "birth_year": "1990", "customer_phone": "0901234567",
            "route": "Sài Gòn - Nha Trang", "travel_date": "20/12/2026", "departure_time": "22:30",
            "pickup_point": "Ngã 4 Thủ Đức", "total_amount": 330000}
    a._holds["zalo:RE1"] = {"text": "ĐÃ GIỮ A1", "args": args, "channel": "ZALO_OA",
                            "target": {"route": "Sài Gòn - Nha Trang", "date": "20/12/2026", "hour": "22:30", "seats": ["A1"]}}
    a._flush_hold("zalo:RE1")
    client = FakeClient([text("Dạ anh/chị về ngày nào ạ?")])
    Agent(store, client).reply("zalo:RE1", "ZALO_OA", "đặt thêm vé về nt ra sg")
    note = client.calls[0][-1]["content"]
    assert "Nguyễn An (1990), SĐT 0901234567" in note and "KHÔNG hỏi lại" in note
    # vé thứ 2 khi vé đầu chưa gửi thanh toán => gộp tiền, vé đầu vẫn ghi lại cho nhân viên
    args2 = {**args, "route": "Nha Trang - Sài Gòn", "travel_date": "25/12/2026", "departure_time": "20:30"}
    a._holds["zalo:RE1"] = {"text": "ĐÃ GIỮ B2", "args": args2, "channel": "ZALO_OA",
                            "target": {"route": "Nha Trang - Sài Gòn", "date": "25/12/2026", "hour": "20:30", "seats": ["B2"]}}
    a._flush_hold("zalo:RE1")
    b = booking_flow.get(store, "zalo:RE1")
    assert b["amount"] == 660000 and "GỘP THANH TOÁN" in b["details"]["notes"] and "A1" in b["details"]["notes"]


def test_dong_nai_only_2030_regular_from_nha_trang(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK", []))
    a = Agent(store, FakeClient([text("Dạ ạ?")]))
    a.reply("zalo:DN1", "ZALO_OA", "mai từ nha trang về biên hòa có chuyến nào")
    for route, hour in (("Nha Trang - Sài Gòn", "21:00"), ("Nha Trang - Sài Gòn (VIP)", "21:30")):
        assert a._check_seats("zalo:DN1", {"route": route, "travel_date": "20/12/2026", "departure_time": hour}).startswith("DONG_NAI_2030")
    assert a._dong_nai_block("zalo:DN1", "Nha Trang - Sài Gòn", "20:30") == ""
    assert a._dong_nai_block("zalo:DN1", "Sài Gòn - Nha Trang", "22:30") == ""  # chiều đi Nha Trang không giới hạn
    client = FakeClient([text("Dạ ạ?")])
    Agent(store, client).reply("zalo:DN2", "ZALO_OA", "về trảng bom đặt vé")
    assert "XE THƯỜNG 20:30" in client.calls[0][-1]["content"]


def test_old_ticket_with_paid_label_not_taken_as_transfer(store, monkeypatch):
    """Ảnh vé cũ ghi 'đã thanh toán 330.000đ' bị AI đọc nhầm là chuyển khoản => không được báo đã nhận CK."""
    from app import main, receipt, booking_flow
    url = "https://img/oldticket.jpg"
    monkeypatch.setattr(receipt, "download", lambda u: (b"x", "image/jpeg"))
    raw = ('{"is_receipt": true, "amount": "330.000đ", "is_ticket": true, "phone": "0912412451", '
           '"passengers": [{"name": "Nguyễn Văn Thông", "birth_year": "1992"}], "route": "Sài Gòn - Nha Trang"}')
    monkeypatch.setattr(receipt, "_ask_openai", lambda *a: raw)
    monkeypatch.setattr(receipt, "_ask_claude", lambda *a: raw)
    booking_flow.start(store, "zalo:OT1", "ZALO_OA", {"route": "Sài Gòn - Nha Trang"}, 330000)
    sent = []
    assert main.handle_receipt("zalo:OT1", "ZALO_OA", url, sent.append) is False and not sent
    assert booking_flow.get(store, "zalo:OT1")  # đơn đang chờ CK vẫn còn
    assert "Nguyễn Văn Thông (1992)" in main.image_mark(url)


def test_said_date_and_date_guard(store, monkeypatch):
    import datetime as dt
    from app import vexere
    from app.agent import said_date, VN_TZ, DONG_NAI
    now = dt.datetime(2026, 12, 13, 15, 0, tzinfo=VN_TZ)  # Chủ nhật
    cases = {"mai đi sg": "14/12/2026", "tối nay còn chỗ k": "13/12/2026", "20/12": "20/12/2026",
             "đi thứ 7": "19/12/2026", "mốt về": "15/12/2026", "5/1": "05/01/2027", "1.5 tiếng": "",
             "đón công viên 30/4": "", "đường 2/9 vũng tàu": "", "thứ 2 tuần sau": "", "đón ở mai chí thọ": "",
             "chị Mai đặt vé": "", "ngày 21/12 đón cv 30/4": "21/12/2026", "giá 330.000": ""}
    for t, want in cases.items():
        assert said_date([t], now) == want, t
    assert said_date(["mai đi"], dt.datetime(2026, 12, 13, 1, 0, tzinfo=VN_TZ)) == ""  # nửa đêm: không chắc
    assert all(DONG_NAI.search(t) for t in ("về biên hoà", "BIÊN HÒA", "long thanh"))
    assert not DONG_NAI.search("thống nhất giá nhé")
    # AI tra nhầm ngày (mốt thay vì mai) => bị chặn 1 lần, phải tra lại đúng ngày
    if dt.datetime.now(VN_TZ).hour < 4:
        return  # nửa đêm "mai" không chắc => không chặn
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK", []))
    a = Agent(store, FakeClient([text("Dạ ạ?")]))
    a.reply("zalo:DT1", "ZALO_OA", "mai sg ra nt chuyến 22h30 2 người")
    out = a._check_seats("zalo:DT1", {"route": "Sài Gòn - Nha Trang", "travel_date": _day(2), "departure_time": "22:30"})
    assert out.startswith("DATE_MISMATCH") and _day(1) in out
    assert not a._check_seats("zalo:DT1", {"route": "Sài Gòn - Nha Trang", "travel_date": _day(1),
                                            "departure_time": "22:30"}).startswith("DATE_MISMATCH")


def test_hold_refuses_phone_or_name_customer_never_sent(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: (["A7"], []))
    a = Agent(store, FakeClient([text("Dạ ạ?")]))
    a.reply("zalo:IV1", "ZALO_OA", "sg ra nt 20h 08/12 1 người, tên nguyen van an 1990 sdt 0901 234 567")
    base = dict(HOLD_ARGS, seats=["A7"], ticket_price="330.000đ", total_amount=330000)
    assert "KHÁCH CHƯA NHẮN" in a._hold_seats("zalo:IV1", "ZALO_OA", dict(base, customer_phone="0909999999"))
    assert "KHÁCH CHƯA NHẮN" in a._hold_seats("zalo:IV1", "ZALO_OA", dict(base, customer_name="Trần Thị Bích"))
    assert "KHÁCH CHƯA NHẮN" not in a._hold_seats("zalo:IV1", "ZALO_OA", dict(base, customer_name="Nguyễn Văn An"))


def test_remaining_wrong_booking_cases(store, monkeypatch):
    from app import vexere
    from app.agent import said_hour, tet_status
    # Tết Dương lịch: ngày đi rơi vào dịp Tết (dù khách không nói chữ "Tết") => nhân viên trả lời
    assert tet_status("Sài Gòn - Nha Trang", "31/12/2026") == "TET_DL"
    assert tet_status("Nha Trang - Sài Gòn", "04/01/2027") == "TET_DL"
    assert tet_status("Nha Trang - Sài Gòn", "31/12/2026") == ""  # chiều về chưa vào dịp
    a = Agent(store, FakeClient([]))
    assert a._check_seats("zalo:TD1", {"route": "Sài Gòn - Nha Trang", "travel_date": "31/12/2026",
                                       "departure_time": "22:30"}).startswith("TET_STAFF")
    # giờ chuyến sáng/trưa/chuyến thêm khách nói rõ => có chốt chặn giờ
    assert said_hour(["chuyến 11h30 trưa"]) == "11:30" and said_hour(["đi 12h15 trưa"]) == "12:15"
    assert said_hour(["xe tới lúc 5h sáng hả"]) == "" and said_hour(["đón lúc 5h chiều"]) == ""
    # họ tên phải khớp đủ các chữ khách nhắn
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    monkeypatch.setattr(vexere, "hold_seats", lambda *a: (["A7"], []))
    b = Agent(store, FakeClient([text("Dạ ạ?")]))
    b.reply("zalo:NM1", "ZALO_OA", "sg ra nt 20h 08/12 1 người, Nguyễn Văn An 1990 0901234567")
    base = dict(HOLD_ARGS, seats=["A7"], ticket_price="330.000đ", total_amount=330000)
    assert "KHÁCH CHƯA NHẮN" in b._hold_seats("zalo:NM1", "ZALO_OA", dict(base, customer_name="Trần Văn An"))


def test_said_date_kept_from_message_time_across_midnight(store, monkeypatch):
    """Khách nhắn 'mai đi' lúc 21h, qua 0h30 mới gửi tên/SĐT => ngày đi vẫn là ngày khách nói lúc 21h."""
    import datetime as dt
    from app import agent as agent_mod
    calls = {"n": 0}
    real = agent_mod.said_date

    def fake(texts, now=None):
        calls["n"] += 1
        return real(texts, dt.datetime(2026, 12, 13, 21, 0, tzinfo=agent_mod.VN_TZ) if calls["n"] == 1
                    else dt.datetime(2026, 12, 14, 0, 30, tzinfo=agent_mod.VN_TZ))
    monkeypatch.setattr(agent_mod, "said_date", fake)
    a = Agent(store, FakeClient([text("Dạ ạ?"), text("Dạ ạ?"), text("Dạ ạ?")]))
    a.reply("zalo:MN1", "ZALO_OA", "mai sg ra nt 22h30")
    assert a._said_date["zalo:MN1"] == "14/12/2026"
    a.reply("zalo:MN1", "ZALO_OA", "An 1990 0901234567")
    assert a._said_date["zalo:MN1"] == "14/12/2026"  # không lệch sang 15/12
    a.reply("zalo:MN1", "ZALO_OA", "à đổi qua thứ 2 tuần sau")
    assert a._said_date["zalo:MN1"] == ""  # không chắc => không chặn


def test_after_midnight_sang_mai_is_asked_not_guessed():
    import datetime as dt
    from app.agent import midnight_note, said_date, VN_TZ
    now = dt.datetime(2026, 12, 14, 0, 12, tzinfo=VN_TZ)
    note = midnight_note("sáng mai có chuyến không", now)
    assert "SÁNG NAY 14/12" in note and "sáng 15/12" in note and "hỏi lại khách" in note
    assert said_date(["sáng mai có chuyến không"], now) == ""  # không chắc => không chặn theo ngày đoán
    assert midnight_note("sáng mai có chuyến không", dt.datetime(2026, 12, 14, 9, 0, tzinfo=VN_TZ)) == ""
    assert midnight_note("đón ở mai chí thọ", now) == ""


def test_voice_message_asks_customer_to_type(store, monkeypatch):
    from app import main
    from app.channels import zalo, facebook
    monkeypatch.setattr(main, "store", store)
    ev = zalo.parse_events({"event_name": "user_send_audio", "sender": {"id": "V1"}, "message": {"msg_id": "a1"}})[0]
    assert ev["media"] == "audio"
    sent = []
    monkeypatch.setattr(main.zalo_client, "send_text", lambda u, t: sent.append(t))
    main.handle_zalo_event(ev)
    main.handle_zalo_event(dict(ev, event_id="zalo:a2"))  # gửi thêm tin thoại ngay sau => không nhắc lặp
    assert sent == [main.MSG_VOICE]
    store.pause("zalo:V2")  # khách đang được nhân viên xử lý => để nhân viên nghe
    main.handle_zalo_event(dict(ev, user_id="V2"))
    assert sent == [main.MSG_VOICE]
    fb = facebook.parse_events({"object": "page", "entry": [{"id": "P", "messaging": [
        {"sender": {"id": "F1"}, "message": {"mid": "m1", "attachments": [{"type": "audio", "payload": {"url": "u"}}]}}]}]})
    assert fb[0]["media"] == "audio"


def test_vexere_two_browsers_work_in_parallel(tmp_path, monkeypatch):
    """2 khách cùng tra chỗ => 2 trình duyệt làm cùng lúc (không phải chờ nhau)."""
    import threading, time as _t
    from app import vexere
    monkeypatch.setattr(vexere, "PROFILE", tmp_path / "vexere_profile")
    (tmp_path / "vexere_profile").mkdir()
    (tmp_path / "vexere_profile" / "Cookies").write_text("x")
    monkeypatch.setattr(vexere, "worker_count", lambda: 2)
    import contextlib, types
    import playwright.sync_api as psa
    fake_p = types.SimpleNamespace(chromium=types.SimpleNamespace(
        launch_persistent_context=lambda *a, **k: types.SimpleNamespace(close=lambda: None, pages=[])))
    monkeypatch.setattr(psa, "sync_playwright", lambda: contextlib.nullcontext(fake_p))
    w = vexere._Worker()
    who = []

    def slow(ctx, route, date, hour):
        who.append(threading.current_thread().name)
        _t.sleep(1.5)
        return ("OK", [])
    monkeypatch.setattr(w, "_read", slow)
    start = _t.time()
    ts = [threading.Thread(target=w.ask, args=("Sài Gòn - Nha Trang", f"2{i}/12/2026", "22:30")) for i in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    took = _t.time() - start
    for _ in w.threads:
        w.q.put(None)
    assert sorted(who) == ["vexere1", "vexere2"] and took < 2.9  # chạy song song
    assert (tmp_path / "vexere_profile_2" / "Cookies").exists()  # trình duyệt phụ có bản sao đăng nhập


def test_second_browser_not_logged_in_hands_work_back(tmp_path, monkeypatch):
    import contextlib, threading, types
    import playwright.sync_api as psa
    from app import vexere
    monkeypatch.setattr(vexere, "PROFILE", tmp_path / "vexere_profile")
    monkeypatch.setattr(vexere, "worker_count", lambda: 2)
    fake_p = types.SimpleNamespace(chromium=types.SimpleNamespace(
        launch_persistent_context=lambda path, **k: types.SimpleNamespace(close=lambda: None, pages=[], path=path)))
    monkeypatch.setattr(psa, "sync_playwright", lambda: contextlib.nullcontext(fake_p))
    w = vexere._Worker()

    def read(ctx, route, date, hour):
        if ctx.path.endswith("_2"):
            raise vexere.VexereError("NEED_LOGIN: chưa đăng nhập")
        return ("OK", [threading.current_thread().name])
    monkeypatch.setattr(w, "_read", read)
    outs = [w.ask("Sài Gòn - Nha Trang", f"2{i}/12/2026", "22:30") for i in range(3)]
    for _ in w.threads:
        w.q.put(None)
    assert all(o[1] == ["vexere1"] for o in outs) and w.disabled == {1}


def test_normal_day_price_checked(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "auto_hold_enabled", lambda: True)
    monkeypatch.setattr(vexere, "hold_seats", lambda *a, **k: (list(a[3]), []))
    a = Agent(store, FakeClient([]))
    vip = dict(HOLD_ARGS, route="Sài Gòn - Nha Trang (VIP)", departure_time="22:15", seats=["VIP3"],
               ticket_price="330.000đ", total_amount=330000)
    out = a._hold_seats("zalo:PR1", "zalo", vip)
    assert out.startswith("WRONG_PRICE") and "450.000đ" in out
    assert not a._hold_seats("zalo:PR1", "zalo", dict(vip, total_amount=450000)).startswith("WRONG_PRICE")
    dbl = dict(vip, seats=["VIP5"], double_room=True, total_amount=900000)
    assert "700.000đ" in a._hold_seats("zalo:PR2", "zalo", dbl)


def test_changed_trip_not_charged_twice(store):
    from app import booking_flow
    a = Agent(store, FakeClient([]))
    args = {"customer_name": "An", "birth_year": "1990", "customer_phone": "0901234567", "route": "Sài Gòn - Nha Trang",
            "travel_date": "20/12/2026", "departure_time": "22:30", "pickup_point": "Ngã 4 Thủ Đức", "total_amount": 330000}

    def hold(conv, date, seat, last):
        a._last_text[conv] = last
        a._holds[conv] = {"text": f"ĐÃ GIỮ {seat}", "args": dict(args, travel_date=date), "channel": "ZALO_OA",
                          "target": {"route": "Sài Gòn - Nha Trang", "date": date, "hour": "22:30", "seats": [seat]}}
        a._flush_hold(conv)
    hold("zalo:CH1", "20/12/2026", "A1", "đặt A1")
    hold("zalo:CH1", "21/12/2026", "A3", "à đổi qua ngày 21 nha")
    b = booking_flow.get(store, "zalo:CH1")
    assert b["amount"] == 330000 and "HỦY giữ chỗ cũ" in b["details"]["notes"]
    card = store.list_handoffs()[0]
    assert card["reason_code"] == "CHANGE_TRIP" and "A1" in card["summary"] and not store.is_paused("zalo:CH1")
    # mua thêm vé về => gộp tiền
    hold("zalo:CH2", "20/12/2026", "A1", "đặt A1")
    a._holds["zalo:CH2"] = {"text": "ĐÃ GIỮ B2", "args": dict(args, route="Nha Trang - Sài Gòn", travel_date="25/12/2026"),
                            "channel": "ZALO_OA", "target": {"route": "Nha Trang - Sài Gòn", "date": "25/12/2026",
                                                             "hour": "20:30", "seats": ["B2"]}}
    a._last_text["zalo:CH2"] = "đặt thêm vé về 25/12"
    a._flush_hold("zalo:CH2")
    assert booking_flow.get(store, "zalo:CH2")["amount"] == 660000


def test_no_morning_trip_bot_must_not_say_yes(store, monkeypatch):
    """Khách hỏi sáng mai có chuyến không, ngày đó không có => công cụ nói rõ KHÔNG CÓ, chặn tra/giữ giờ sáng."""
    from app import vexere
    monkeypatch.setattr(vexere, "day_trips", lambda r, d, h="": ["20:00", "22:30"] if "VIP" not in r else ["22:15"])
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK", [{"code": "A1", "pos": "1_1_1", "free": True}]))
    a = Agent(store, FakeClient([]))
    out = a._trips_on_date({"direction": "Sài Gòn → Nha Trang", "travel_date": "20/12/2026"})
    assert "không có chuyến sáng/trưa" in out and "9h45" not in out and "12h15" not in out
    assert "- 22h15 xe VIP phòng 450.000đ" in out and "- 20h00 xe thường" in out and "- 22h30" in out
    blocked = a._check_seats("zalo:MT1", {"route": "Sài Gòn - Nha Trang (VIP)", "travel_date": "20/12/2026",
                                          "departure_time": "12:15"})
    assert blocked.startswith("NO_TRIP")
    # chuyến thêm đọc được nhưng KHÔNG mở được sơ đồ => không báo khách
    monkeypatch.setattr(vexere, "day_trips", lambda r, d, h="": ["09:45", "20:00", "22:30"] if "VIP" not in r else ["22:15"])
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("WRONG_TRIP", []) if h == "09:45" else
                        ("OK", [{"code": "A1", "pos": "1_1_1", "free": True}]))
    out = a._trips_on_date({"direction": "Sài Gòn → Nha Trang", "travel_date": "21/12/2026"})
    assert "09h45" not in out and "không có chuyến sáng/trưa" in out
    # không đọc được lịch => không được nói có
    monkeypatch.setattr(vexere, "day_trips", lambda r, d, h="": None)
    out = a._trips_on_date({"direction": "Sài Gòn → Nha Trang", "travel_date": "22/12/2026"})
    assert "chưa thấy chuyến sáng/trưa" in out and "22h15" in out


def test_bot_says_morning_trip_without_checking_is_redone(store, monkeypatch):
    from app import vexere
    monkeypatch.setattr(vexere, "day_trips", lambda r, d, h="": ["20:00", "22:30"] if "VIP" not in r else ["22:15"])
    monkeypatch.setattr(vexere, "check_seats", lambda r, d, h: ("OK", [{"code": "A1", "pos": "1_1_1", "free": True}]))
    client = FakeClient([text("Dạ sáng mai bên em có chuyến 9h45 ạ."),
                         tool("check_trips_on_date", {"direction": "Sài Gòn → Nha Trang", "travel_date": _day(1)}),
                         text("Dạ ngày mai bên em không có chuyến sáng/trưa ạ. Anh/chị đi chuyến tối 20h00, 22h15 hay 22h30 ạ?")])
    out = Agent(store, client).reply("zalo:MS1", "ZALO_OA", "sg ra nt sáng mai có chuyến không")
    assert "không có chuyến sáng" in out and "CHƯA tra lịch" in client.calls[1][-1]["content"]


def test_route_from_split_messages(store):
    client = FakeClient([text("Dạ ạ?"), text("Dạ ạ?")])
    a = Agent(store, client)
    for t in ("SG về", "Cam Ranh"):
        a.reply("zalo:SP1", "ZALO_OA", t)
    assert a._said_route["zalo:SP1"] == "Sài Gòn - Nha Trang"


def test_vexere_retries_once_before_staff(monkeypatch):
    from app import vexere
    calls = []

    def ask(route, date, hour):
        calls.append(1)
        if len(calls) == 1:
            raise vexere.VexereError("PAGE_NOT_LOADED: chậm")
        return "Còn giường: A1, A2", ["A1", "A2"]

    monkeypatch.setattr(vexere._worker, "ask", ask)
    monkeypatch.setattr(vexere, "enabled", lambda: True)
    text, seats = vexere.check_seats("Sài Gòn - Nha Trang", _day(3), "20:00")
    assert len(calls) == 2 and seats == ["A1", "A2"]


def test_prompt_reduces_handoff():
    from app.prompt import SYSTEM_PROMPT as P
    assert "HẠN CHẾ TỐI ĐA chuyển nhân viên" in P and "TỰ gọi lookup_my_tickets" in P
    assert "em TỰ làm: gọi check_seats chuyến mới" in P


def test_bot_learns_from_staff_after_approval(tmp_path):
    from app import lessons
    store = Store(str(tmp_path / "l.db"))
    conv = "zalo:L1"
    # nhân viên nhắn mà không có tin khách trước đó => không học
    assert lessons.record_staff(store, conv, "Dạ xe bên em có chỗ để xe máy ạ") is None
    lessons.record_customer(store, conv, "cho em gửi xe máy theo xe khách được không, sdt 0901234567")
    assert lessons.record_staff(store, conv, "ok ạ") is None  # quá ngắn
    lid = lessons.record_staff(store, conv, "Dạ được ạ, phí gửi xe máy 300.000đ, anh mang xe ra văn phòng trước 19h nha")
    lessons.record_staff(store, conv, "Anh nhớ đem theo giấy tờ xe giúp em ạ")  # gộp vào cùng bài
    items = lessons.list_lessons(store, "pending")
    assert len(items) == 1 and items[0]["id"] == lid
    assert "0901234567" not in items[0]["question"] and "[số]" in items[0]["question"]
    assert "300.000" in items[0]["answer"] and "giấy tờ xe" in items[0]["answer"]
    # chưa duyệt => bot không dùng
    assert lessons.note(store, "gửi xe máy được không ạ") == ""
    lessons.update(store, lid, question="Cho gửi xe máy theo xe khách không?", status="approved")
    n = lessons.note(store, "bên mình có nhận gửi xe máy không ạ")
    assert "300.000" in n and "THEO tài liệu/công cụ" in n
    assert lessons.note(store, "mấy giờ xe chạy") == ""  # câu không liên quan
    lessons.update(store, lid, status="rejected")
    assert lessons.note(store, "bên mình có nhận gửi xe máy không ạ") == ""


def test_staff_echo_on_facebook_carries_text():
    payload = {"object": "page", "entry": [{"id": "P1", "messaging": [
        {"sender": {"id": "P1"}, "recipient": {"id": "U9"}, "message": {"is_echo": True, "text": "Dạ chào anh ạ", "mid": "m1"}}]}]}
    ev = facebook.parse_events(payload)[0]
    assert ev["type"] == "staff_reply" and ev["text"] == "Dạ chào anh ạ"


def test_sg_ve_means_saigon_to_nha_trang():
    from app import vexere
    assert vexere.direction("SG về") == "Sài Gòn - Nha Trang"
    assert vexere.direction("Sài Gòn ra") == "Sài Gòn - Nha Trang"
    assert vexere.direction("q7 về") == "Sài Gòn - Nha Trang"
    assert vexere.direction("về SG") == "Nha Trang - Sài Gòn"
    assert vexere.direction("vũng tàu đi") == "Vũng Tàu - Nha Trang"
    assert vexere.direction("sg") == ""
    from app.prompt import SYSTEM_PROMPT
    assert "KHÔNG có tuyến Sài Gòn ⇄ Vũng Tàu" in SYSTEM_PROMPT


def test_every_customer_image_visible_to_staff(tmp_path, monkeypatch):
    from app import customer_images, receipt
    monkeypatch.setattr(customer_images, "DIR", tmp_path / "imgs")
    monkeypatch.setattr(customer_images.time, "sleep", lambda s: None)
    store = Store(str(tmp_path / "i.db"))
    calls = []

    def dl(url):
        calls.append(url)
        return None if "bad" in url else (b"\xff\xd8img" + url.encode(), "image/jpeg")

    monkeypatch.setattr(receipt, "download", dl)
    names = customer_images.remember(store, "zalo:I1", ["https://x/a.jpg", "https://x/b.jpg"])
    customer_images.remember(store, "zalo:I1", ["https://x/a.jpg"])  # cùng ảnh không lưu 2 lần
    customer_images.remember(store, "zalo:I1", ["https://x/bad.jpg"])
    got, links = customer_images.recent(store, "zalo:I1")
    assert got == names and len(got) == 2
    assert links == ["https://x/bad.jpg"] and calls.count("https://x/bad.jpg") == 2  # thử lại 1 lần
    assert customer_images.recent(store, "zalo:I1", since=time.time() + 10) == ([], [])


def test_multi_image_events_keep_all_urls():
    p = {"event_name": "user_send_image", "sender": {"id": "U1"}, "message": {"msg_id": "m", "attachments": [
        {"payload": {"url": "https://z/1.jpg"}}, {"payload": {"url": "https://z/2.jpg"}}]}}
    ev = zalo.parse_events(p)[0]
    assert ev["image_urls"] == ["https://z/1.jpg", "https://z/2.jpg"]


def test_erase_customer_data(tmp_path, monkeypatch):
    from app import customer_images, privacy, lessons
    monkeypatch.setattr(customer_images, "DIR", tmp_path / "imgs")
    store = Store(str(tmp_path / "e.db"))
    conv, other = "zalo:777", "zalo:7770"
    store.save_messages(conv, [{"role": "user", "content": "đặt vé"}])
    store.save_messages(other, [{"role": "user", "content": "khách khác"}])
    img = customer_images.save(b"x", "image/jpeg")
    store.add_handoff(conv, "ZALO_OA", {"reason_code": "BOOKING_REQUEST", "priority": "NORMAL", "summary": "s",
                                        "customer_phone": "0901234567"}, {"images": [img]})
    for k in ("lastpax", "said_date", "booking", "imgs"):
        store.set_kv(f"{k}:{conv}", "x")
    store.set_kv(f"lastpax:{other}", "keep")
    store.set_kv("khach:0901234567", '{"trips": 2}')
    lessons.record_customer(store, conv, "cho hỏi gửi xe máy được không")
    lessons.record_staff(store, conv, "Dạ được ạ, phí 300.000đ nha anh")
    pre = privacy.preview(store, "0901234567")
    assert pre["conv_key"] == conv and pre["handoffs"] == 1 and pre["images"] == 1 and pre["lessons"] == 1
    assert store.load_messages(conv)  # xem trước không xóa
    privacy.erase(store, conv)
    assert store.load_messages(conv) == [] and store.list_handoffs(include_resolved=True) == []
    assert customer_images.path_of(img) is None and store.get_kv(f"lastpax:{conv}") is None
    assert store.get_kv("khach:0901234567") is None and lessons.list_lessons(store, "pending") == []
    assert store.get_kv(f"lastpax:{other}") == "keep" and store.load_messages(other)  # khách khác giữ nguyên
    with pytest.raises(ValueError):
        privacy.preview(store, "abc")


def test_vexere_session_cookies_survive_restart_on_vps():
    import nhap_dang_nhap_vexere as N
    out = N.fix_cookies([{"name": "s", "expires": -1}, {"name": "p", "expires": 2_000_000_000}], now=1_000)
    assert out[0]["expires"] == 1_000 + N.KEEP_DAYS * 86400 and out[1]["expires"] == 2_000_000_000


def test_linux_installer_scripts_present():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    sh = (root / "cai_linux.sh").read_text(encoding="utf-8")
    assert "phucan-bot.service" in sh and "nhap_dang_nhap_vexere.py" in sh and "\r" not in sh
    assert "--url=" in (root / "chay_ngrok.sh").read_text(encoding="utf-8")
    assert b"\r\n" in (root / "gui_len_vps.bat").read_bytes()
