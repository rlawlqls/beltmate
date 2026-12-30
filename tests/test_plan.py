"""남은 항목을 언제, 무엇부터 할지. 학생과 활동은 모두 가상이다."""

from datetime import datetime

import pytest

from agent.assistant import tell
from agent.contracts import EventEntry, Extracted, JumpSnapshot
from agent.jump_excel import build_snapshot
from agent.pipeline import overview
from agent.plan import make_plan
from agent.rules import activities, belt_rule, seasons
from agent.runner import on_mark, on_select
from agent.tools import MemoryServices

from .helpers import belt_xlsx, blue_xlsx, student_a, student_b, white_xlsx
from .test_semester_flow import activity

D = datetime
NOW = D(2026, 9, 1, 9)
BUSY = [EventEntry(start=D(2026, 9, 30, 9), end=D(2026, 9, 30, 10), label="치과")]


def plan(*offerings, student=None, snapshot=None, services=None, now=NOW, deadline=None):
    student, snapshot = student or student_b(), snapshot or build_snapshot([blue_xlsx()], now, "YELLOW")
    view = overview(student, snapshot, list(offerings), services or MemoryServices(), now, point_deadline=deadline)
    return make_plan(student, snapshot, view, list(offerings), now, deadline)


def white(now=NOW):
    return build_snapshot([white_xlsx()], now, "NONE")


def steps(result, when):
    return [s for s in result.steps if s.when == when]


def test_order_is_by_deadline_and_gap_is_honest():
    late, soon = activity(1, "데이터 교육", D(2026, 9, 20, 18), D(2026, 9, 25, 10)), activity(2, "회계 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    result = plan(late, soon)
    assert [s.title for s in steps(result, "now")] == ["회계 교육", "데이터 교육"]
    assert result.headline == "BLUE까지 선택 180점 남았어요"
    assert result.lines == ["9월 5일(토) 18:00에 마감되는 '회계 교육'부터 신청하세요.", "계획한 활동을 모두 해도 선택 점수가 120점 모자라요."]
    assert result.forecast.elective == 180 and result.elective_gap == 120 and result.ways


def test_takes_only_what_is_needed():
    rows = [activity(n, f"교육 {name}", D(2026, 9, 5 + n, 18), D(2026, 9, 12 + n, 10)) for n, name in enumerate("가나다라", 1)]
    short = build_snapshot([blue_xlsx(elective_short="50점")], NOW, "YELLOW")
    result = plan(*rows, snapshot=short)
    assert [s.title for s in steps(result, "now")] == ["교육 가", "교육 나"]
    assert result.elective_gap == 0 and not result.ways and "다 채워져요" in result.lines[1]


def test_overlapping_activities_are_not_planned_together():
    a, b = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)), activity(2, "회계 교육", D(2026, 9, 6, 18), D(2026, 9, 12, 11))
    assert [s.title for s in steps(plan(a, b), "now")] == ["데이터 교육"]


def test_picks_the_round_that_keeps_other_activities():
    """1차가 더 빠르지만 회계 교육과 겹친다. 2차로 하면 둘 다 들을 수 있다."""
    first = activity(1, "데이터 교육 1차", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    second = activity(1, "데이터 교육 2차", D(2026, 9, 5, 18), D(2026, 9, 19, 10), offering_id="1-2", program_key="k1b")
    other = activity(2, "회계 교육", D(2026, 9, 6, 18), D(2026, 9, 12, 11))
    student, offerings = student_b(events=BUSY), [first, second, other]
    result = plan(*offerings, student=student)
    data, account = steps(result, "now")
    assert data.offering_id == "1-2" and "'회계 교육'도 함께" in data.text and account.title == "회계 교육"
    # 비서도 같은 회차를 권한다.
    snapshot = build_snapshot([blue_xlsx()], NOW, "YELLOW")
    pick = lambda **more: next(m for m in tell(student, snapshot, offerings, NOW, **more) if m.notice_id == "1").pick
    assert pick() == "1-1" and pick(prefer=result.prefer) == "1-2"


def test_unknown_schedule_leaves_the_round_to_the_student():
    first = activity(1, "데이터 교육 1차", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    second = activity(1, "데이터 교육 2차", D(2026, 9, 5, 18), D(2026, 9, 19, 10), offering_id="1-2", program_key="k1b")
    step, = steps(plan(first, second), "now")
    assert step.offering_id is None and step.offering_ids == ["1-1", "1-2"] and "2개 회차 중 하나" in step.text


def test_required_without_notice_waits_and_self_service_comes_first():
    result = plan(student=student_a(), snapshot=white())
    book, = steps(result, "anytime")
    assert book.item_id == "WHITE.BOOK" and "2권이 남았어요" in book.text and "9/29(화)쯤" in book.text
    test, total = steps(result, "wait")
    assert test.item_id == "WHITE.TEST" and "아직 몰라요" in test.text and not test.months
    # 필수를 채우며 오르는 35점을 뺀 나머지
    assert total.kind == "total" and result.total_gap == 85
    assert result.headline == "WHITE까지 필수 2개, 총점 120점 남았어요"


def test_months_come_from_past_notices():
    field = build_snapshot([blue_xlsx(field_done=False)], NOW, "YELLOW")
    step = next(s for s in plan(snapshot=field).steps if s.item_id == "BLUE.FIELD")
    assert step.when == "wait" and step.months == [5, 7, 9, 11] and step.text.startswith("2026년에는 5월, 7월, 9월, 11월에 모집했어요.")


def test_books_are_paced_to_the_point_deadline():
    result = plan(student=student_a(), snapshot=white(), deadline=D(2026, 9, 15, 18))
    book = next(s for s in result.steps if s.item_id == "WHITE.BOOK")
    assert "7일에 한 권씩" in book.text and book.due == D(2026, 9, 15, 18)


def test_required_activity_fills_the_item():
    visit = activity(1, "우수기업 탐방", D(2026, 9, 10, 18), D(2026, 9, 20, 9), activity_code="COMPANY_VISIT")
    field = build_snapshot([blue_xlsx(field_done=False)], NOW, "YELLOW")
    result = plan(visit, snapshot=field)
    step, = steps(result, "now")
    assert step.kind == "required" and step.item_id == "BLUE.FIELD" and result.forecast.required_done == 8


def test_needs_two_but_only_one_is_open():
    """AI 면접 2회처럼 여러 번 해야 하는 항목은 하나를 신청해도 남는다."""
    one = lambda name, done, short="": (name, done, [(name, "2건", short, done)])
    orange = belt_xlsx([
        one("취업계획서", True), one("외국어수준 4등급 이상", True), one("입사지원서 클리닉 1회", True), one("면접심화교육/면접캠프 中 1", True),
        one("AI 면접 2회", False, "2건"), one("기업취업상담회/설명회 中 1", True)], ("선택 100점", "100점", "", [("취업박람회", 100)]), ("400점", ""))
    student, snapshot = student_b(grade=4, current_belt="NONE", target_belt="ORANGE"), build_snapshot([orange], NOW, "NONE")
    result = plan(activity(1, "AI 면접 특강", D(2026, 9, 10, 18), D(2026, 9, 20, 9), activity_code="AI_INTERVIEW"), student=student, snapshot=snapshot)
    assert [s.when for s in result.steps if s.item_id == "ORANGE.AI"] == ["now", "anytime"] and result.forecast.required_done == 5


def test_guide_notice_links_to_anytime_step():
    """이용 방법만 알리는 공지는 신청할 활동이 아니라 언제든 할 수 있는 것으로 보여준다."""
    student = student_b(current_belt="BLUE", target_belt="RED")
    guide = activity(1, "'AI 면접' 항목 이수 방법", NOW, [], activity_code="AI_INTERVIEW", apply_close_at=Extracted(), sessions_state="missing")
    step = next(s for s in plan(guide, student=student, snapshot=JumpSnapshot(synced_at=NOW, points_loaded=True, total_points=0)).steps if s.item_id == "RED.AI")
    assert step.when == "anytime" and step.source_url == "n/1"


def test_undated_activity_is_not_counted():
    undated = activity(1, "데이터 교육", NOW, [], apply_close_at=Extracted(), sessions_state="missing")
    assert plan(undated).elective_gap == 180


def test_chosen_activity_moves_to_doing_and_is_counted_once():
    offering, services, student = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)), MemoryServices(), student_b()
    snapshot = build_snapshot([blue_xlsx()], NOW, "YELLOW")
    before = plan(offering, snapshot=snapshot, services=services)
    on_select(student, snapshot, offering, services, NOW, known=[offering])
    after = plan(offering, snapshot=snapshot, services=services)
    assert [s.when for s in after.steps if s.title == "데이터 교육"] == ["doing"]
    assert before.elective_gap == after.elective_gap == 150 and before.forecast == after.forecast
    on_mark(student, snapshot, offering, "applied", services, NOW, known=[offering])
    on_mark(student, snapshot, offering, "attended", services, D(2026, 9, 13, 9), known=[offering])
    later = plan(offering, snapshot=snapshot, services=services, now=D(2026, 9, 13, 9))
    assert later.elective_gap == 150 and later.forecast.elective == 150


def test_complete_belt_has_nothing_to_do():
    full = build_snapshot([blue_xlsx(elective_short="")], NOW, "YELLOW")
    result = plan(snapshot=full)
    assert result.headline == "BLUE에 필요한 것을 모두 채웠어요" and not result.steps


def test_missing_total_asks_for_the_file():
    empty = JumpSnapshot(synced_at=NOW, origin="manual", current_belt="YELLOW")
    result = plan(snapshot=empty)
    assert result.total_gap is None and any(s.title == "총점 확인하기" for s in result.steps)


def test_later_belts_are_listed():
    result = plan(student=student_b(target_belt="RED"))
    assert [a.belt for a in result.ahead] == ["RED"]


@pytest.mark.parametrize("table", ["months", "anytime"])
def test_seasons_use_known_codes(table):
    rows = seasons()[table]
    assert set(rows) <= set(activities())
    if table == "months":
        assert all(m == sorted(set(m)) and set(m) <= set(range(1, 13)) for m in rows.values())
    else:
        solo = {c for b in ("WHITE", "YELLOW", "BLUE", "RED", "ORANGE") for s in belt_rule(b)["required"] if s.get("self_service") for c in s["codes"]}
        assert solo <= set(rows)
