"""Trợ lý chạy bằng OpenAI API (ChatGPT), dùng Chat Completions + function calling.

Dùng chung toàn bộ quy tắc, kho kiến thức, chuyển điều hành với bản Claude; chỉ khác phần gọi model.
"""

import json
import logging
import re

import openai

from . import config
from .agent import MAX_TOOL_ROUNDS, SHORTEN_PROMPT, TOOLS, Agent, _Refused
from .prompt import SYSTEM_PROMPT
from .store import Store

log = logging.getLogger("phucan.agent.openai")

OPENAI_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": t["name"],
            "description": t["description"],
            "parameters": t["input_schema"],
            "strict": True,
        },
    }
    for t in TOOLS
]


_STYLE_FIX: dict[str, dict] = {}  # model -> tham số đã chỉnh sau khi OpenAI báo không hỗ trợ


def _style_kwargs(model: str) -> dict:
    """Model gpt-5 trở lên: trả lời ngắn (verbosity low), suy nghĩ ít cho nhanh."""
    if model in _STYLE_FIX:
        return dict(_STYLE_FIX[model])
    if model.startswith("gpt-5"):
        return {"verbosity": "low", "reasoning_effort": "low"}
    return {}


def _create_fixing(client, model: str, kw: dict):
    """Gọi model; OpenAI báo tham số (reasoning_effort/verbosity) không hợp với model này => chỉnh rồi gọi lại."""
    style = _style_kwargs(model)
    for _ in range(4):
        try:
            out = client.chat.completions.create(model=model, **kw, **style)
        except openai.BadRequestError as e:
            msg = str(e).lower()
            if "reasoning_effort" in msg and "reasoning_effort" in style:
                if "'none'" in msg and style["reasoning_effort"] != "none":
                    style["reasoning_effort"] = "none"
                else:
                    style.pop("reasoning_effort")
            elif "verbosity" in msg and "verbosity" in style:
                style.pop("verbosity")
            else:
                raise
            log.warning("Model %s không hỗ trợ tham số cũ, gọi lại với %s", model, style)
            continue
        if style != _style_kwargs(model):
            _STYLE_FIX[model] = dict(style)
        return out
    return client.chat.completions.create(model=model, **kw, **style)


_SKIP = ("audio", "realtime", "image", "tts", "transcribe", "search", "embedding", "instruct", "codex", "oss",
         "deep-research", "computer", "moderation", "nano")


def pick_model(ids: list[str], old: str) -> str:
    """Chọn model thay thế khi model đang dùng bị OpenAI ngưng: cùng dòng gpt, bản mới nhất, ưu tiên bản 'mini'."""
    def ver(m: str):
        nums = re.findall(r"\d+(?:\.\d+)?", m.split("gpt-", 1)[1].split("-")[0]) if m.startswith("gpt-") else []
        return tuple(float(x) for x in nums) or (0,)
    ok = [m for m in ids if m.startswith("gpt-") and m != old and not any(k in m for k in _SKIP)
          and not re.search(r"\d{4}-\d{2}-\d{2}", m) and "preview" not in m]
    if not ok:
        return ""
    want_mini = "mini" in old
    return max(ok, key=lambda m: (("mini" in m) == want_mini, ver(m), -len(m)))


def chat(client, **kw):
    """Gọi OpenAI; model đang dùng bị ngưng (404 model) => tự chọn model mới nhất còn dùng được rồi gọi lại."""
    model = kw.pop("model", None) or config.OPENAI_MODEL
    try:
        return _create_fixing(client, model, kw)
    except openai.NotFoundError as e:
        if "model" not in str(e).lower():
            raise
        try:
            new = pick_model([m.id for m in client.models.list()], model)
        except Exception:
            log.exception("Không lấy được danh sách model OpenAI")
            raise e
        if not new:
            raise
        log.warning("Model %s đã bị OpenAI ngưng, bot tự chuyển sang %s. Hãy sửa PHUCAN_OPENAI_MODEL=%s trong .env",
                    model, new, new)
        config.OPENAI_MODEL = new
        return _create_fixing(client, new, kw)


class OpenAIAgent(Agent):
    API_ERRORS = (openai.APIError,)
    HISTORY_PREFIX = "openai|"

    def __init__(self, store: Store, client=None):
        super().__init__(store, client=client or openai.OpenAI(max_retries=4))

    def _shorten(self, answer: str) -> str:
        try:
            r = chat(self.client,
                     messages=[{"role": "system", "content": SHORTEN_PROMPT}, {"role": "user", "content": answer}])
            out = (r.choices[0].message.content or "").strip()
        except Exception:
            log.exception("Không rút gọn được câu trả lời")
            return ""
        return out if out and len(out) < len(answer) else ""

    def _create(self, messages: list):
        return chat(self.client, messages=[{"role": "system", "content": SYSTEM_PROMPT}, *messages], tools=OPENAI_TOOLS)

    def _run(self, conv_key: str, channel: str, messages: list) -> tuple[str, bool]:
        handed_off = False
        for _ in range(MAX_TOOL_ROUNDS):
            choice = self._create(messages).choices[0]
            msg = choice.message
            if choice.finish_reason == "content_filter" or getattr(msg, "refusal", None):
                raise _Refused(getattr(msg, "refusal", None) or "content_filter")

            tool_calls = msg.tool_calls or []
            entry = {"role": "assistant", "content": msg.content or ""}
            if tool_calls:
                entry["tool_calls"] = [
                    {"id": tc.id, "type": "function",
                     "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in tool_calls
                ]
            messages.append(entry)
            if not tool_calls:
                return (msg.content or "").strip(), handed_off

            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    content, is_error = "KB_ERROR: tham số công cụ không hợp lệ (JSON lỗi).", True
                else:
                    content, is_error = self._execute(conv_key, channel, tc.function.name, args)
                    if not is_error and self._should_pause(tc.function.name, args, conv_key):
                        handed_off = True
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})

        raise _Refused("quá số vòng gọi công cụ")
