"""Google Gemini 연결. 무료 등급으로도 쓸 수 있다.

무료 등급은 1분과 하루에 부를 수 있는 횟수가 정해져 있고, 붐비는 모델은 몇 분씩 답하지 않기도 한다.
답이 없거나 한도에 걸리면 예비 모델로 넘어간다. 예비 모델도 안 되면 ModelError를 내고, 부른 쪽은 규칙으로 이어서 처리한다.
"""

from __future__ import annotations

import base64
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date

import httpx
from pydantic import ValidationError

from .llm import EXTRACT_PROMPT, READ_PROMPT, Chat, DraftNotice, ModelError, ToolCall, ToolResult, ToolSpec, Usage, notice_text

DEFAULT_MODEL = "gemini-3.5-flash-lite"  # 포스터의 숫자를 모두 읽으면서 가장 빨랐다.
BACKUP_MODEL = "gemini-3.6-flash"
URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
WAITS = (5, 20, 40)  # 초. 1분 한도가 풀릴 때까지 기다린다.
PATIENCE = 60.0  # 초. 이 안에 답이 없으면 예비 모델로 넘어간다.
REST = 3600  # 초. 하루 한도나 키 문제로 막히면 이만큼 부르지 않는다.
SLOW_REST = 600  # 초. 답이 없던 모델은 이만큼 건너뛴다.
_USED_UP = "오늘 쓸 수 있는 AI 사용량을 다 썼습니다."
_BLOCKED = {
    "payment_required": "AI 사용 금액이 모두 떨어졌습니다.",
    "authentication": "AI 모델의 키가 맞지 않습니다.",
    "permission_denied": "AI 모델을 쓸 권한이 없습니다.",
    "model_not_found": "AI 모델 이름이 맞지 않습니다.",
}


class _TryNext(ModelError):
    """이 모델은 안 되지만 다른 모델은 될 수 있다."""


class GeminiModel:
    """usage에는 이 객체로 보낸 모든 호출의 토큰이 쌓인다."""

    def __init__(self, key: str | None = None, model: str | None = None, client: httpx.Client | None = None, sleep=time.sleep):
        self.key = key or os.environ.get("GEMINI_API_KEY", "")
        self.model = model or DEFAULT_MODEL
        self.client = client or httpx.Client(timeout=PATIENCE)
        self.sleep = sleep
        self.usage = Usage()
        self.models = list(dict.fromkeys([self.model, BACKUP_MODEL]))
        self._blocked: dict[str, tuple[str, float]] = {}  # 모델 → (까닭, 다시 불러도 되는 때)

    def chat(self, system: str, tools: list[ToolSpec]) -> Chat:
        """도구를 고르며 여러 번 주고받는 대화를 시작한다."""
        return GeminiChat(self, system, tools)

    def read_images(self, images: list[bytes]) -> str:
        content = [
            {"type": "image", "mime_type": "image/jpeg", "resolution": "high", "data": base64.b64encode(image).decode()}
            for image in images
        ]
        return self._text([*content, {"type": "text", "text": READ_PROMPT}])

    def extract(self, title: str, department: str, posted_at: date, text: str) -> DraftNotice:
        answer = self._text(
            [{"type": "text", "text": notice_text(title, department, posted_at, text)}],
            system_instruction=EXTRACT_PROMPT,
            response_format={"type": "text", "mime_type": "application/json", "schema": DraftNotice.model_json_schema()},
        )
        try:
            return DraftNotice.model_validate_json(answer)
        except ValidationError as error:
            raise ModelError("모델이 형식에 맞는 답을 주지 않았습니다.") from error

    def _text(self, content: list[dict], **extra) -> str:
        answer = self.call([{"type": "user_input", "content": content}], **extra)
        if answer.get("status") != "completed":
            raise ModelError(f"모델 응답이 끝까지 오지 않았습니다({answer.get('status')}).")
        parts = [c for s in answer.get("steps", []) if s.get("type") == "model_output" for c in s.get("content", [])]
        text = "\n".join(c["text"] for c in parts if c.get("type") == "text").strip()
        if not text:
            raise ModelError("모델이 빈 답을 주었습니다.")
        return text

    def call(self, steps: list[dict], generation: dict | None = None, **extra) -> dict:
        body = {
            "input": steps,
            "store": False,  # 보낸 내용을 Google 서버에 대화 기록으로 남기지 않는다.
            "generation_config": {"thinking_level": "medium", "max_output_tokens": 32000, **(generation or {})},
            **extra,
        }
        answer = self._send(body)
        used = answer.get("usage") or {}
        self.usage.model = answer.get("model") or self.model
        self.usage.input_tokens += used.get("total_input_tokens") or 0
        self.usage.output_tokens += (used.get("total_output_tokens") or 0) + (used.get("total_thought_tokens") or 0)
        return answer

    def _send(self, body: dict) -> dict:
        ready = [m for m in self.models if time.monotonic() >= self._blocked.get(m, ("", 0.0))[1]]
        if not ready:
            raise ModelError(self._blocked[self.models[-1]][0])
        for name in ready[:-1]:
            try:
                return self._ask(name, body, (None,))
            except _TryNext:
                pass
        return self._ask(ready[-1], body, (*WAITS, None))

    def _ask(self, name: str, body: dict, waits: tuple) -> dict:
        for wait in waits:
            try:
                response = self.client.post(URL, json={"model": name, **body}, headers={"x-goog-api-key": self.key})
                answer = response.json()
            except httpx.TimeoutException as error:
                self._block([name], "AI 모델이 제때 답하지 않았습니다.", SLOW_REST, error)
            except (httpx.HTTPError, ValueError) as error:
                raise ModelError(f"모델 호출에 실패했습니다({type(error).__name__}).") from error
            if response.status_code == 200 and isinstance(answer, dict):
                return answer
            code = _code(answer)
            if code == "quota_exceeded":  # 한도는 모델마다 따로 센다.
                self._block([name], _USED_UP, REST)
            if code in _BLOCKED:
                self._block(self.models, _BLOCKED[code], REST)
            if response.status_code not in (429, 500, 503):
                raise ModelError(f"모델 호출에 실패했습니다({code or response.status_code}).")
            if wait is not None:
                self.sleep(wait)
        raise _TryNext(f"모델 호출에 실패했습니다({code or response.status_code}).")

    def _block(self, names: list[str], why: str, seconds: float, cause: Exception | None = None) -> None:
        for name in names:
            self._blocked[name] = (why, time.monotonic() + seconds)
        raise (_TryNext if len(names) == 1 else ModelError)(why) from cause


def _code(answer) -> str:
    """오류 이름. 키 확인처럼 앞단에서 막힌 오류는 목록에 담겨 다른 모양으로 온다."""
    if isinstance(answer, list) and answer:
        answer = answer[0]
    error = answer.get("error") if isinstance(answer, dict) else None
    if not isinstance(error, dict):
        return ""
    code, told = error.get("code"), str(error).lower()
    if "api key" in told or "api_key" in told:
        return "authentication"
    name = code if isinstance(code, str) else str(error.get("status", "")).lower()
    if name == "resource_exhausted" and re.search(r"per\s*day|perday", told):
        return "quota_exceeded"
    return {"unauthenticated": "authentication"}.get(name, name)


@dataclass
class GeminiChat:
    """주고받은 내용은 고치거나 지우지 않고 뒤에만 붙인다. 모델이 준 생각 기록도 그대로 돌려보내야 한다."""

    model: GeminiModel
    system: str
    tools: list[ToolSpec]
    steps: list[dict] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # 도구 호출 번호 → 도구 이름

    def send(self, message: str | list[ToolResult]) -> list[ToolCall]:
        if isinstance(message, str):
            self.steps.append({"type": "user_input", "content": [{"type": "text", "text": message}]})
        else:
            self.steps += [
                {
                    "type": "function_result", "call_id": r.id, "name": self.names.get(r.id, ""),
                    "result": [{"type": "text", "text": r.content}], "is_error": not r.ok,
                }
                for r in message
            ]
        answer = self.model.call(
            self.steps,
            {"tool_choice": "validated"},
            system_instruction=self.system,
            tools=[{"type": "function", "name": t.name, "description": t.description, "parameters": t.schema} for t in self.tools],
        )
        if answer.get("status") not in ("completed", "requires_action"):
            raise ModelError(f"모델 응답이 끝까지 오지 않았습니다({answer.get('status')}).")
        steps = answer.get("steps", [])
        self.steps += steps
        calls = [ToolCall(s["id"], s["name"], s.get("arguments") or {}) for s in steps if s.get("type") == "function_call"]
        self.names.update({c.id: c.name for c in calls})
        return calls
