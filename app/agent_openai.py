"""Trợ lý chạy bằng OpenAI API (ChatGPT), dùng Chat Completions + function calling.

Dùng chung toàn bộ quy tắc, kho kiến thức, chuyển điều hành với bản Claude; chỉ khác phần gọi model.
"""

import json
import logging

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


def _style_kwargs(model: str) -> dict:
    """Model gpt-5 trở lên: trả lời ngắn (verbosity low), suy nghĩ ít cho nhanh."""
    if model.startswith("gpt-5"):
        return {"verbosity": "low", "reasoning_effort": "low"}
    return {}


class OpenAIAgent(Agent):
    API_ERRORS = (openai.APIError,)
    HISTORY_PREFIX = "openai|"

    def __init__(self, store: Store, client=None):
        super().__init__(store, client=client or openai.OpenAI(max_retries=4))

    def _shorten(self, answer: str) -> str:
        try:
            r = self.client.chat.completions.create(
                model=config.OPENAI_MODEL,
                messages=[{"role": "system", "content": SHORTEN_PROMPT}, {"role": "user", "content": answer}],
                **_style_kwargs(config.OPENAI_MODEL),
            )
            out = (r.choices[0].message.content or "").strip()
        except Exception:
            log.exception("Không rút gọn được câu trả lời")
            return ""
        return out if out and len(out) < len(answer) else ""

    def _create(self, messages: list):
        return self.client.chat.completions.create(
            model=config.OPENAI_MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, *messages],
            tools=OPENAI_TOOLS,
            **_style_kwargs(config.OPENAI_MODEL),
        )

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
