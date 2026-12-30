import json
import os
from datetime import datetime
from types import SimpleNamespace as NS

import pytest

from agent.contracts import AgentRun, Notice
from agent.llm import ClaudeModel, ModelError, ToolCall, ToolResult, load_env
from agent.runner import MAX_CALLS, SYSTEM, on_notice, on_select
from agent.tools import SPECS, MemoryServices

from .helpers import NOW, notices, snapshot_a, snapshot_b, student_a, student_b

NOTICES = notices()
CAREER = Notice(
    notice_id="career-1", source="career", url="https://example.com/1", department="취업진로지원과",
    title="2026학년도 동기 계절수업 취업교과목(취업실전1/2/3) 수강생 모집", posted_at="2026-12-30", body_status="login_required",
)


def people():
    return [(student_a(), snapshot_a()), (student_b(), snapshot_b())]


def tools(run):
    return [(s.tool, s.chosen_by) for s in run.steps]


class Script:
    """정해 둔 순서대로 도구를 고르는 가짜 모델. 공지 추출은 규칙으로 하게 둔다."""

    def __init__(self, *turns):
        self.turns, self.sent = list(turns), []

    def chat(self, system, specs):
        return self

    def send(self, message):
        self.sent.append(message)
        turn = self.turns.pop(0) if self.turns else []
        if isinstance(turn, Exception):
            raise turn
        return [ToolCall(f"c{len(self.sent)}-{i}", name, {"why": "까닭", **values}) for i, (name, values) in enumerate(turn)]

    def extract(self, *args):
        raise ModelError("추출은 규칙으로 합니다.")

    def results(self):
        return [r for m in self.sent if isinstance(m, list) for r in m]


def call(name, **values):
    return name, values


# --- 규칙으로 고르기 ---------------------------------------------------------


def test_title_only_post_is_found_on_the_school_board():
    services = MemoryServices(list(NOTICES.values()))
    run = on_notice(CAREER, people(), services, NOW)
    assert [t for t, _ in tools(run)] == ["search_notices", "open_notice", "extract_notice", "check_students", "finish", "send_notification"]
    assert run.outcome == "ready" and [o.notice_id for o in run.offerings] == ["221621"] * 3
    (note,) = services.sent.values()
    assert note.student_id == "na" and "외 2개" in note.title and note.url.endswith("/221621/detailView.do")
    # 내일 열리는 선착순이라 바로 알린다.
    assert note.level == "now" and "신청 시작: 12월 31일(목) 10:00" in note.body


def test_attachment_is_opened_only_when_points_are_missing():
    run = on_notice(NOTICES["221625"], people(), MemoryServices(), NOW)
    names = [t for t, _ in tools(run)]
    assert names.index("read_poster") < names.index("extract_notice") < names.index("read_attachment")
    assert next(s for s in run.steps if s.tool == "read_attachment").why == "큰사람포인트 정보를 찾지 못했습니다."
    assert run.outcome == "ready" and run.notified == [f"ga:{run.offerings[0].program_key}:recommend"]


def test_nobody_needs_it_so_the_rest_is_not_read():
    run = on_notice(NOTICES["221625"], [(student_b(), snapshot_b())], MemoryServices(), NOW)
    assert "read_attachment" not in [t for t, _ in tools(run)]
    assert run.outcome == "check_needed" and not run.notified


def test_nothing_found_ends_as_check_needed():
    run = on_notice(CAREER, people(), MemoryServices(), NOW)
    assert run.outcome == "check_needed" and "신청 마감" in run.summary and not run.notified


def test_broken_search_does_not_stop_the_run():
    class Broken(MemoryServices):
        def search_notices(self, query, since):
            raise TimeoutError

    run = on_notice(CAREER, people(), Broken(), NOW)
    assert not run.steps[0].ok and "TimeoutError" in run.steps[0].result and run.steps[-1].tool == "finish"


def test_same_notice_twice_sends_and_creates_nothing_new():
    services = MemoryServices(list(NOTICES.values()))
    first = on_notice(CAREER, people(), services, NOW)
    chosen = first.offerings[2]
    on_select(student_b(), snapshot_b(), chosen, services, NOW)
    saved = (len(services.sent), len(services.tasks), len(services.events))
    assert saved == (1, 3, 6)  # 신청 마감 1개와 수업 5회
    again = on_notice(CAREER, people(), services, NOW)
    second = on_select(student_b(), snapshot_b(), chosen, services, NOW)
    assert not again.notified and not second.task_keys
    assert (len(services.sent), len(services.tasks), len(services.events)) == saved


def test_repost_with_another_title_is_not_announced_again():
    services = MemoryServices()
    first = on_notice(NOTICES["221572"], people(), services, NOW)
    repost = NOTICES["221572"].model_copy(update={"notice_id": "221600", "title": "[행복드림] 자기성장 집단상담"})
    second = on_notice(repost, people(), services, NOW, known=first.offerings)
    assert len(first.notified) == 1 and not second.notified
    assert second.offerings[0].program_key == first.offerings[0].program_key


# --- AI 모델이 고르기 ---------------------------------------------------------


def test_model_chooses_and_reasons_are_recorded():
    model = Script(
        [call("read_attachment", number=1), call("read_poster", number=1)],
        [call("extract_notice")], [call("check_students")], [call("finish", result="done")],
    )
    run = on_notice(NOTICES["221625"], people(), MemoryServices(), NOW, model=model)
    assert tools(run)[:5] == [(n, "model") for n in ("read_attachment", "read_poster", "extract_notice", "check_students", "finish")]
    assert tools(run)[5] == ("send_notification", "code") and run.steps[0].why == "까닭"
    assert AgentRun.model_validate_json(run.model_dump_json()) == run


def test_model_never_sees_students():
    student = student_b(student_id="999900001", events=[{"start": "2027-01-06T15:00", "end": "2027-01-06T17:00", "label": "병원 진료"}])
    model = Script([call("extract_notice")], [call("check_students")], [call("finish", result="done")])
    on_notice(NOTICES["221621"], [(student, snapshot_b())], MemoryServices(), NOW, model=model)
    sent = SYSTEM + str(model.sent)
    assert "999900001" not in sent and "병원" not in sent and "제외" in sent


@pytest.mark.parametrize("stop", [ModelError("모델 호출에 실패했습니다."), []])
def test_rules_take_over_when_the_model_stops(stop):
    model = Script([call("read_poster", number=1)], stop)
    run = on_notice(NOTICES["221625"], people(), MemoryServices(), NOW, model=model)
    assert {by for _, by in tools(run)} == {"model", "rules", "code"}
    assert run.outcome == "ready" and len(run.notified) == 1
    assert ("모델 호출에 실패" in run.summary) == isinstance(stop, Exception)


def test_endless_searching_is_cut_off():
    model = Script(*[[call("search_notices", query="취업")]] * 50)
    run = on_notice(NOTICES["221572"], people(), MemoryServices(), NOW, model=model)
    assert sum(by == "model" for _, by in tools(run)) == MAX_CALLS
    assert run.outcome == "check_needed" and f"{MAX_CALLS}번" in run.summary
    assert run.offerings and len(run.notified) == 1  # 읽은 데까지는 처리한다.


def test_model_cannot_skip_the_checks():
    model = Script(
        [call("finish", result="done")],
        [call("send_notification", student="ga")],
        [call("open_notice", notice_id="221621")],
        [call("read_poster", number=9)],
        [call("read_poster", number="둘")],
        [call("read_poster", number=1)],
        [call("extract_notice")],
        [call("finish", result="done")],
        [call("check_students")],
        [call("finish", result="done")],
    )
    run = on_notice(NOTICES["221625"], people(), MemoryServices(), NOW, model=model)
    seen = [r.content for r in model.results() if not r.ok]
    for text, expected in zip(seen, ["extract_notice로 확인", "없는 도구", "찾은 공지만", "번호의 자료가 없", "형식이 맞지", "check_students로", "읽지 않은 자료"], strict=True):
        assert expected in text


def test_activity_with_points_cannot_be_dismissed():
    model = Script([call("extract_notice")], [call("finish", result="not_activity")])
    run = on_notice(NOTICES["221572"], people(), MemoryServices(), NOW, model=model)
    assert "건너뛸 수 없습니다" in run.steps[1].result and run.offerings


def test_model_can_dismiss_what_is_not_an_activity():
    notice = Notice(notice_id="1", url="u", title="도서관 이용 안내", posted_at="2026-12-30", body_text="방학 중 9시에 엽니다.")
    model = Script([call("extract_notice")], [call("finish", result="not_activity")])
    assert on_notice(notice, people(), MemoryServices(), NOW, model=model).outcome == "not_activity"


def test_program_described_only_in_the_attachment_is_not_missed():
    text = "신청기간: 2026. 12. 28. ~ 2027. 1. 3.\n신청대상: 재학생\n이수자 큰사람포인트 30점 부여\n활동기간: 2027. 1. 5."
    notice = Notice(
        notice_id="221544", url="u", title="2026학년도 동계 방학 데이터 분석 자기주도 프로그램 운영 안내", department="데이터센터",
        posted_at="2026-12-29", images=[{"url": "p", "text": "문의: 데이터센터"}], attachments=[{"name": "안내.hwp", "url": "a", "text": text}],
    )
    run = on_notice(notice, people(), MemoryServices(), NOW)
    assert run.offerings[0].claimed_points.value == 30 and run.outcome != "not_activity"
    model = Script([call("extract_notice")], [call("finish", result="not_activity")])
    run = on_notice(notice, people(), MemoryServices(), NOW, model=model)
    assert "아무 자료도 읽지 않아" in run.steps[1].result and run.offerings


def test_excluded_only_because_points_are_unread_keeps_reading():
    notice = Notice(
        notice_id="1", url="u", title="성과공유회 참가 신청 안내", posted_at="2026-12-29", body_text="신청기간: ~ 2027. 1. 8.\n신청대상: 재학생",
        attachments=[{"name": "안내.hwp", "url": "a", "text": "참여자 큰사람포인트 10점 부여"}],
    )
    run = on_notice(notice, people(), MemoryServices(), NOW)
    assert "정보 부족" in run.steps[1].result and run.offerings[0].claimed_points.value == 10


def test_guides_are_read_before_forms_and_unread_posters_are_remembered():
    files = [{"name": n, "url": n, "text": t} for n, t in (("참가신청서_양식.hwp", "성명"), ("세부 안내문.hwp", "문의: 취업진로지원과"))]
    notice = Notice(
        notice_id="1", url="u", title="취업실패 원인 진단 컨설팅 참여자 추가모집", posted_at="2026-12-29",
        images=[{"url": "p"}], attachments=files,
    )
    run = on_notice(notice, people(), MemoryServices(), NOW)
    assert [s.input["number"] for s in run.steps if s.tool == "read_attachment"] == [2, 1]
    assert run.outcome == "check_needed" and run.offerings and "포스터" in run.problems[0]


def test_unreadable_files_are_loaded_once_and_reported():
    loaded = []
    notice = NOTICES["221625"].model_copy(update={
        "images": [], "attachments": [a.model_copy(update={"text": None}) for a in NOTICES["221625"].attachments],
    })
    broken = lambda url: loaded.append(url) or b"broken"
    run = on_notice(notice, people(), MemoryServices(), NOW, load=broken)
    assert len(loaded) == 1 and "지원하지 않는 형식" in run.problems[0]
    assert run.outcome == "check_needed" and run.offerings
    # 제목으로도 활동인지 알 수 없으면 활동이 아니라고 단정하지 않는다.
    run = on_notice(notice.model_copy(update={"title": "겨울방학 데이터 분석 안내"}), people(), MemoryServices(), NOW, load=broken)
    assert run.outcome == "check_needed" and "확인하지 못했습니다" in run.summary


# --- 활동을 골랐을 때 ---------------------------------------------------------


def test_closed_activity_is_not_saved():
    services = MemoryServices()
    offering = on_notice(NOTICES["221572"], people(), services, NOW).offerings[0]
    run = on_select(student_a(), snapshot_a(), offering, services, datetime(2027, 1, 2))
    assert run.outcome == "closed" and not services.tasks and not services.events


def test_unsure_dates_do_not_reach_the_calendar():
    services = MemoryServices()
    offering = on_notice(NOTICES["221572"], people(), services, NOW).offerings[0]
    on_select(student_a(), snapshot_a(), offering.model_copy(update={"sessions_state": "check"}), services, NOW)
    assert services.tasks and [e.title for e in services.events.values()] == [f"[신청 마감] {offering.name}"]


# --- Claude 연결 -------------------------------------------------------------


class Client:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []
        self.beta = NS(messages=self)

    def create(self, **request):
        self.requests.append(json.loads(json.dumps(request, default=vars)))
        reason, blocks = self.answers.pop(0)
        usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return NS(stop_reason=reason, content=blocks, model="claude-opus-5-6", usage=usage)


def use(id, name="extract_notice"):
    return NS(type="tool_use", id=id, name=name, input={"why": "까닭"})


def test_claude_conversation_only_grows():
    client = Client(("tool_use", [NS(type="thinking", thinking="", signature="s"), use("t1")]), ("end_turn", []))
    model = ClaudeModel(client)
    chat = model.chat("규칙", SPECS)
    (first,) = chat.send("공지")
    assert (first.id, first.name) == ("t1", "extract_notice")
    assert chat.send([ToolResult("t1", "결과", False)]) == []
    one, two = client.requests
    assert two["messages"][:1] == one["messages"] and two["messages"][1]["content"][0]["signature"] == "s"
    assert two["messages"][2]["content"][0] == {"type": "tool_result", "tool_use_id": "t1", "content": "결과", "is_error": True}
    assert one["tools"] == two["tools"] and all(t["strict"] for t in one["tools"]) and "tool_choice" not in one
    for tool in one["tools"]:
        schema = tool["input_schema"]
        assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    assert model.usage.input_tokens == 200


def test_calls_before_a_fallback_are_dropped():
    client = Client(("tool_use", [NS(type="thinking"), use("old"), NS(type="fallback"), use("new")]))
    chat = ClaudeModel(client).chat("규칙", SPECS)
    assert [c.id for c in chat.send("공지")] == ["new"]
    assert [b.type for b in chat.messages[-1]["content"]] == ["fallback", "tool_use"]


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_calls_in_an_unfinished_answer_are_not_run(reason):
    with pytest.raises(ModelError):
        ClaudeModel(Client((reason, [use("t1")]))).chat("규칙", SPECS).send("공지")


def test_env_file_does_not_override(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("# 설명\nBM_NEW='값'\nBM_OLD=파일\nBM_EMPTY=\n", encoding="utf-8")
    monkeypatch.setenv("BM_OLD", "원래")
    monkeypatch.setattr(os, "environ", dict(os.environ))
    load_env(str(path))
    assert (os.environ["BM_NEW"], os.environ["BM_OLD"]) == ("값", "원래") and "BM_EMPTY" not in os.environ
    load_env(str(tmp_path / "없음"))
