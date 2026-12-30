"""설계 문서 7장 표의 모든 행."""

from datetime import date, datetime, timedelta

import pytest

from agent.contracts import PointRecord
from agent.extract import extract
from agent.jump_excel import build_snapshot
from agent.next_action import compare, link_records, next_actions
from agent.pipeline import overview, select
from agent.requirements import requirement_status
from agent.tasks import MemoryStore

from .helpers import NOW, blue_xlsx, notices, points_xlsx, snapshot_b, student_b

COURSE = extract(notices()["221621"]).offerings[2]
AFTER = datetime(2027, 1, 20, 9)  # 활동은 1월 12일 18시에 끝난다


def record(status="submitted", **changes):
    base = dict(point_id="p1", category="취업지원프로그램", subcategory="취업교과목", program_name="취업실전3(면접)", points=20, status=status, submitted_at=date(2027, 1, 13), offering_id=COURSE.offering_id)
    return PointRecord(**{**base, **changes})


def act(records=(), joined=(COURSE,), now=AFTER, snapshot=None, **options):
    snapshot = snapshot or snapshot_b()
    snapshot.points, snapshot.points_loaded, snapshot.synced_at = list(records), True, now
    student = student_b()
    return next_actions(student, snapshot, requirement_status(student, snapshot), list(joined), now, **options)


def test_nothing_before_the_activity_ends():
    result = act(now=datetime(2027, 1, 12, 17))
    assert result.tasks == [] and result.waiting == []


def test_office_enters_points_wait_then_ask():
    waiting = act()
    assert waiting.tasks == [] and len(waiting.waiting) == 1
    late = act(now=datetime(2027, 1, 27))
    assert [t.type for t in late.tasks] == ["ask_office"] and "취업진로지원과" in late.tasks[0].reason


def test_student_enters_points():
    result = act(joined=[COURSE.model_copy(update={"point_entry": "student"})])
    assert [t.type for t in result.tasks] == ["request_point"] and "PDF" in result.tasks[0].reason


@pytest.mark.parametrize("days, types", [(14, []), (15, ["ask_office"])])
def test_submitted(days, types):
    result = act([record(submitted_at=AFTER.date() - timedelta(days=days))])
    assert [t.type for t in result.tasks] == types
    assert any(k.endswith("request_point") for k in result.finished_task_keys)


def test_approved_and_reflected():
    result = act([record("approved")])
    assert result.tasks == [] and any(k.endswith("check_point") for k in result.finished_task_keys)


def test_approved_but_not_reflected():
    snapshot = build_snapshot([blue_xlsx(field_done=False)], NOW, "YELLOW")
    visit = record("approved", category="기업탐방", subcategory="기업탐방", program_name="기업탐방", offering_id=None)
    result = act([visit], joined=[], snapshot=snapshot)
    assert [t.type for t in result.tasks] == ["check_point"] and "반영되지 않았습니다" in result.tasks[0].reason


def test_approved_but_belt_file_is_missing():
    points = points_xlsx([("기업탐방", "기업탐방", "우수기업탐방", "2026-12-20", 15, "승인", "2026-12-22")])
    snapshot = build_snapshot([points], NOW, "YELLOW")
    result = act(snapshot.points, joined=[], snapshot=snapshot)
    assert [t.title for t in result.tasks] == ["BLUE 벨트이수현황 엑셀 올리기"]


@pytest.mark.parametrize(
    "reason, title",
    [
        ("증빙자료 미첨부", "증빙을 보완"),
        ("이미 인정된 활동(중복)", "중복 신청인지"),
        ("항목 선택 오류", "알맞은 항목"),
        ("확인서 직인 누락", "주관 부서 확인"),
        ("신청 점수가 맞지 않음", "점수와 활동 시간"),
    ],
)
def test_rejected_with_reason(reason, title):
    task = act([record("rejected", reject_reason=reason)]).tasks[0]
    assert task.type == "fix_reject" and title in task.title and reason in task.reason


@pytest.mark.parametrize("reason", [None, "", "기타"])
def test_rejected_without_a_clear_reason_is_not_guessed(reason):
    task = act([record("rejected", reject_reason=reason)]).tasks[0]
    assert task.type == "ask_office" and "취업진로지원과" in task.reason


def test_unknown_status_word():
    task = act([record("unknown", status_text="보류")]).tasks[0]
    assert task.type == "ask_office" and "보류" in task.reason


def test_point_deadline_moves_the_task_to_the_top():
    joined = [COURSE.model_copy(update={"point_entry": "student"})]
    deadline = datetime(2027, 1, 22, 15)
    task = act(joined=joined, point_deadline=deadline).tasks[0]
    assert (task.priority, task.due_at) == (0, deadline)
    assert act(joined=joined, point_deadline=datetime(2027, 1, 10)).tasks[0].priority == 5


def test_records_are_linked_only_when_certain():
    base = dict(offering_id=None, program_name="2026학년도 동기 취업실전3(면접)")
    link = lambda *records: link_records([COURSE], list(records)).get(COURSE.program_key)
    assert link(record(**base)).point_id == "p1"
    assert link(record(**base), record(**{**base, "program_name": "취업실전3(면접) 보강"}, point_id="p2")) is None
    assert link(record(**{**base, "submitted_at": date(2026, 7, 1)})) is None
    assert link(record(offering_id=None, program_name="취업실전1(입사지원서)")) is None


def test_compare_finds_new_results():
    row = ("취업지원프로그램", "취업교과목", "취업실전3(면접)", "2027-01-13", 20)
    old = build_snapshot([blue_xlsx("180점", field_done=False), points_xlsx([(*row, "신청", "")])], NOW)
    new = build_snapshot([blue_xlsx("160점"), points_xlsx([(*row, "승인", "2027-01-15")])], NOW)
    assert {c.kind for c in compare(old, new)} == {"approved", "reflected", "total"}
    assert compare(new, new) == []


def test_from_choice_to_reflection():
    """활동을 고르고, 포인트가 승인되고, 선택 점수가 줄어드는 데까지."""
    store, student = MemoryStore(), student_b()
    before = build_snapshot([blue_xlsx("180점"), points_xlsx([])], NOW, "YELLOW")
    offerings = extract(notices()["221621"]).offerings
    select(student, before, offerings[2], store, NOW)
    first = overview(student, before, offerings, store, NOW)
    assert first.status.elective.need == 180 and first.actions.tasks == []

    apply = next(t for t in store.list_tasks("na") if t.type == "apply")
    store.upsert_task(apply.model_copy(update={"status": "done"}))
    before = before.model_copy(update={"synced_at": datetime(2027, 1, 27)})
    late = overview(student, before, offerings, store, datetime(2027, 1, 27))
    again = overview(student, before, offerings, store, datetime(2027, 1, 27))
    assert [t.type for t in late.actions.tasks] == ["ask_office"] and len(store.tasks) == 4
    assert [t.task_key for t in again.actions.tasks] == [t.task_key for t in late.actions.tasks]

    approved = points_xlsx([("취업지원프로그램", "취업교과목", "취업실전3(면접)", "2027-01-27", 20, "승인", "2027-01-28")])
    after = build_snapshot([blue_xlsx("160점"), approved], datetime(2027, 1, 28), "YELLOW")
    done = overview(student, after, offerings, store, datetime(2027, 1, 28), previous=before)
    assert done.status.elective.need == 160 and done.actions.tasks == []
    assert {c.kind for c in done.changes} >= {"approved"}


def test_remaining_items_show_available_activities():
    snapshot = build_snapshot([blue_xlsx(field_done=False)], NOW, "YELLOW")
    visit = COURSE.model_copy(update={"activity_code": "COMPANY_VISIT", "code_basis": "rule"})
    store = MemoryStore()
    select(student_b(), snapshot, visit, store, NOW)
    field = next(i for i in overview(student_b(), snapshot, [visit], store, NOW).status.items if i.item_id == "BLUE.FIELD")
    assert field.offering_ids == [visit.offering_id] and len(field.task_keys) == 3
