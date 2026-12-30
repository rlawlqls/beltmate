import json
from datetime import date, datetime
from pathlib import Path

import httpx
import pytest

from agent.contracts import Notice
from agent.gemini import GeminiModel
from agent.llm import ClaudeModel, DraftNotice, ModelError, PosterModel, SavedModel, ToolResult, model_from_env
from agent.runner import on_notice, on_select
from agent.tools import SPECS, MemoryServices

from .helpers import NOW, notices, snapshot_a, snapshot_b, student_a, student_b

NOTICES = notices()
PEOPLE = [(student_a(), snapshot_a()), (student_b(), snapshot_b())]

USAGE = {"total_input_tokens": 100, "total_output_tokens": 20, "total_thought_tokens": 5}


def text(value, status="completed"):
    steps = [{"type": "thought", "signature": "s"}, {"type": "model_output", "content": [{"type": "text", "text": value}]}]
    return 200, {"status": status, "model": "gemini-3.5-flash-lite", "steps": steps, "usage": USAGE}


def call(name, id="c1", **values):
    steps = [{"type": "thought", "signature": "s"}, {"type": "function_call", "id": id, "name": name, "arguments": {"why": "까닭", **values}}]
    return 200, {"status": "requires_action", "steps": steps, "usage": USAGE}


def error(status, code, message="문제"):
    return status, {"error": {"code": code, "message": message}}


def gemini(*answers):
    """(모델, 보낸 요청, 기다린 시간)"""
    answers, sent, waited = list(answers), [], []

    def reply(request):
        sent.append((request, json.loads(request.content)))
        answer = answers.pop(0)
        if answer is None:
            raise httpx.ReadTimeout("늦음", request=request)
        status, body = answer
        return httpx.Response(status, json=body)

    client = httpx.Client(transport=httpx.MockTransport(reply))
    return GeminiModel("비밀키".encode().hex(), client=client, sleep=waited.append), sent, waited


def test_poster_request():
    model, sent, _ = gemini(text("신청기간"))
    assert model.read_images([b"jpeg", b"jpeg"]) == "신청기간"
    request, body = sent[0]
    assert model.key not in str(request.url) and request.headers["x-goog-api-key"] == model.key
    assert body["store"] is False and [c["type"] for c in body["input"][0]["content"]] == ["image", "image", "text"]
    assert (model.usage.model, model.usage.input_tokens, model.usage.output_tokens) == ("gemini-3.5-flash-lite", 100, 25)


def test_extraction_follows_the_schema():
    model, sent, _ = gemini(text('{"kind": "info", "offerings": []}'), text('{"kind": "모름"}'))
    ask = lambda: model.extract("제목", "부서", date(2026, 12, 30), "본문")
    assert ask() == DraftNotice(kind="info", offerings=[])
    assert sent[0][1]["response_format"]["mime_type"] == "application/json" and "<공지>\n본문" in sent[0][1]["input"][0]["content"][0]["text"]
    with pytest.raises(ModelError):
        ask()


@pytest.mark.parametrize("answer", [text("반쪽", "incomplete"), text(""), (200, {"status": "failed", "steps": []})])
def test_unfinished_answers_are_not_used(answer):
    with pytest.raises(ModelError):
        gemini(answer)[0].read_images([b"jpeg"])


def test_conversation_only_grows():
    model, sent, _ = gemini(call("extract_notice"), text("끝"))
    chat = model.chat("규칙", SPECS)
    (first,) = chat.send("공지")
    assert (first.id, first.name, first.input) == ("c1", "extract_notice", {"why": "까닭"})
    assert chat.send([ToolResult("c1", "결과", False)]) == []
    one, two = sent[0][1], sent[1][1]
    assert two["input"][:1] == one["input"] and two["input"][1]["signature"] == "s" and one["tools"] == two["tools"]
    assert two["input"][3] == {
        "type": "function_result", "call_id": "c1", "name": "extract_notice", "result": [{"type": "text", "text": "결과"}], "is_error": True,
    }


LITE, FLASH = "gemini-3.5-flash-lite", "gemini-3.6-flash"
asked = lambda sent: [body["model"] for _, body in sent]


def test_minute_limit_uses_the_backup_then_waits():
    model, sent, waited = gemini(error(429, "rate_limit_exceeded"), text("글"))
    assert model.read_images([b"jpeg"]) == "글" and asked(sent) == [LITE, FLASH] and not waited
    model, sent, waited = gemini(*[error(503, "service_unavailable")] * 5)
    with pytest.raises(ModelError):
        model.read_images([b"jpeg"])
    assert asked(sent) == [LITE] + [FLASH] * 4 and waited == [5, 20, 40]


def test_silent_model_is_skipped_for_a_while():
    model, sent, waited = gemini(None, text("하나"), text("둘"), None)
    assert [model.read_images([b"a"]), model.read_images([b"b"])] == ["하나", "둘"]
    assert asked(sent) == [LITE, FLASH, FLASH] and not waited
    for _ in range(2):
        with pytest.raises(ModelError, match="제때 답하지"):
            model.read_images([b"c"])
    assert len(sent) == 4


def test_day_limit_is_counted_for_each_model():
    model, sent, _ = gemini(error(429, "quota_exceeded"), text("글"), error(429, "quota_exceeded"))
    assert model.read_images([b"a"]) == "글"
    for _ in range(2):
        with pytest.raises(ModelError, match="사용량을 다 썼습니다"):
            model.read_images([b"b"])
    assert asked(sent) == [LITE, FLASH, FLASH]


@pytest.mark.parametrize("answer, said", [
    (error(429, "quota_exceeded"), "사용량을 다 썼습니다"),
    (error(400, "invalid_request", "API key not valid. Please pass a valid API key."), "키가 맞지 않습니다"),
    # 앞단에서 막히면 목록에 담겨 온다. 틀린 키로 실제로 불러 받은 모양이다.
    ((400, [{"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}]), "키가 맞지 않습니다"),
    ((429, [{"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded", "details": [{"quotaId": "RequestsPerDay"}]}}]), "사용량을 다 썼습니다"),
    ((403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "x"}}), "권한이 없습니다"),
])
def test_day_limit_and_wrong_key_stop_calling(answer, said):
    model, sent, waited = gemini(answer)
    model.models = [LITE]
    for _ in range(3):
        with pytest.raises(ModelError, match=said):
            model.read_images([b"jpeg"])
    assert len(sent) == 1 and not waited


def test_day_limit_in_the_middle_is_finished_by_rules():
    model, sent, _ = gemini(call("extract_notice"), *[error(429, "quota_exceeded")] * 2)
    run = on_notice(NOTICES["221572"], PEOPLE, MemoryServices(), NOW, model=PosterlessModel(model))
    assert run.offerings and run.offerings[0].apply_close_at.confirmed and "사용량을 다 썼습니다" in run.summary
    assert {s.chosen_by for s in run.steps} >= {"model", "rules"}


class PosterlessModel:
    """도구 고르기에만 모델을 쓴다."""

    def __init__(self, model):
        self.usage, self.chat = model.usage, model.chat


def test_same_poster_is_read_once(tmp_path):
    model, sent, _ = gemini(text("신청기간"), text("다른 포스터"))
    saved = SavedModel(model, tmp_path / "ai")
    assert [saved.read_images([b"a"]), saved.read_images([b"a"])] == ["신청기간"] * 2 and len(sent) == 1
    assert saved.read_images([b"b"]) == "다른 포스터" and saved.usage.input_tokens == 200


def test_failed_reading_is_not_saved(tmp_path):
    model, sent, _ = gemini(error(400, "invalid_request"), text("신청기간"))
    saved = SavedModel(model, tmp_path)
    with pytest.raises(ModelError):
        saved.read_images([b"a"])
    assert not list(tmp_path.iterdir()) and saved.read_images([b"a"]) == "신청기간"


def test_poster_only_mode_leaves_the_rest_to_rules():
    model, sent, _ = gemini()
    run = on_notice(NOTICES["221572"], PEOPLE, MemoryServices(), NOW, model=PosterModel(model))
    assert not sent and run.offerings[0].extracted_by == "rules" and "model" not in {s.chosen_by for s in run.steps}


@pytest.mark.parametrize("env, kind, name", [
    ({}, None, None),
    ({"GEMINI_API_KEY": "g"}, GeminiModel, "gemini-3.5-flash-lite"),
    ({"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a"}, GeminiModel, "gemini-3.5-flash-lite"),
    ({"GEMINI_API_KEY": "g", "ANTHROPIC_API_KEY": "a", "BELTMATE_MODEL": "claude-sonnet-5-6"}, ClaudeModel, "claude-sonnet-5-6"),
    ({"GEMINI_API_KEY": "g", "BELTMATE_MODEL": "gemini-helium"}, GeminiModel, "gemini-helium"),
    ({"GEMINI_API_KEY": "g", "BELTMATE_MODEL": "claude-opus-5-6"}, GeminiModel, "gemini-3.5-flash-lite"),
    ({"ANTHROPIC_API_KEY": "a"}, ClaudeModel, "claude-opus-5-6"),
])
def test_model_is_chosen_by_the_keys(env, kind, name, monkeypatch):
    pytest.importorskip("anthropic")
    for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY", "BELTMATE_MODEL", "BELTMATE_AI"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    model = model_from_env()
    if kind is None:
        assert model is None
        return
    assert isinstance(model, SavedModel) and isinstance(model.model, kind) and model.model.model == name
    monkeypatch.setenv("BELTMATE_AI", "poster")
    assert not hasattr(model_from_env(), "chat")


class Reader:
    """Gemini가 2026-12-30에 실제로 준 답을 되풀이한다."""

    def extract(self, title, department, posted_at, text):
        later = "2027. 1. 3." in text
        close = ("2027-01-03T23:59", "~ 2027. 1. 3.(일)") if later else ("2026-12-27T23:59", "~ 2026. 12. 27.(일)")
        day, quote = ("2027-01-05", "1. 5.(화) 14:00~15:00") if later else ("2026-12-29", "12. 29.(화) 14:00~15:00")
        return DraftNotice(kind="program", offerings=[dict(
            name="데이터 분석 자기주도 프로그램" if later else "2026학년도 동계 방학 데이터 분석 자기주도 프로그램",
            apply_open_at=dict(value=None, quote=""), apply_close_at=dict(value=close[0], quote=close[1]),
            points=dict(value="30", quote="이수자 큰사람포인트 30점"), point_label="큰사람포인트",
            sessions=[dict(date=day, start="14:00", end="15:00")], sessions_quote=quote, attendance_rule="all",
            grades=[], min_registered_semesters=None, enrolled_only=True, other_conditions=[], eligibility_quote="",
            capacity=30, first_come=False, apply_method="", apply_url=None, documents=[],
        )])


def test_extension_written_only_in_the_file_name_reaches_the_student():
    path = Path(__file__).parent.parent / "examples" / "notices" / "extension.json"
    old, new = (Notice(**row) for row in json.loads(path.read_text(encoding="utf-8")))
    services, earlier = MemoryServices(), datetime(2026, 12, 22, 9)
    before = on_notice(old, PEOPLE, services, earlier, model=Reader()).offerings
    on_select(*PEOPLE[0], before[0], services, earlier)
    run = on_notice(new, PEOPLE, services, NOW, model=Reader(), known=before)
    assert run.offerings[0].program_key == before[0].program_key
    assert {f.kind for f in run.changes[0].fields} >= {"deadline_later"} and run.notified
