from datetime import datetime

import pytest

from agent.contracts import Extracted, RequiredDocument
from agent.extract import extract
from agent.pipeline import latest, select
from agent.tasks import MemoryStore

from .helpers import NOW, notices, snapshot_a, snapshot_b, student_a, student_b

NOTICES = notices()
COURSE = extract(NOTICES["221621"]).offerings[2]


def pick(offering, student=None, snapshot=None, store=None, now=NOW):
    store = store or MemoryStore()
    changed = select(student or student_b(), snapshot or snapshot_b(), offering, store, now)
    return store, changed


def of_type(store, kind):
    return [t for t in store.tasks.values() if t.type == kind]


def test_selection_creates_the_whole_path():
    store, _ = pick(COURSE)
    assert [t.type for t in store.tasks.values()] == ["apply", "attend", "check_point"]
    apply, attend, check = store.tasks.values()
    assert (apply.open_at, apply.due_at) == (datetime(2026, 12, 31, 10), datetime(2027, 1, 4, 15))
    assert "BLUE 선택 '취업교과목'" in apply.reason
    assert (attend.title, attend.due_at) == ("취업실전3(면접) 참여 (5회)", datetime(2027, 1, 12, 18))
    assert check.open_at == attend.due_at and check.due_at == datetime(2027, 1, 26, 18)


def test_selecting_twice_changes_nothing():
    store, first = pick(COURSE)
    _, second = pick(COURSE, store=store)
    assert len(first["created"]) == 3 and len(second["kept"]) == 3 and len(store.tasks) == 3


def test_repost_with_new_deadline_updates_one_task():
    store, _ = pick(extract(NOTICES["221366"]).offerings[2])
    later = COURSE.model_copy(update={"apply_close_at": Extracted(value=datetime(2027, 1, 5, 15), state="stated")})
    _, changed = pick(later, store=store)
    assert changed["created"] == [] and len(store.tasks) == 3
    assert of_type(store, "apply")[0].due_at == datetime(2027, 1, 5, 15)
    assert of_type(store, "apply")[0].offering_id == "221621-3"


def test_finished_and_cancelled_tasks_are_not_touched():
    store, _ = pick(COURSE)
    of_type(store, "apply")[0].status = "done"
    of_type(store, "attend")[0].status = "cancelled"
    moved = COURSE.model_copy(update={"apply_close_at": Extracted(value=datetime(2027, 1, 5, 15), state="stated")})
    pick(moved, store=store)
    assert of_type(store, "apply")[0].status == "done" and of_type(store, "apply")[0].due_at.day == 4
    assert of_type(store, "attend")[0].status == "cancelled"


def test_uncertain_deadline_is_not_put_on_a_task():
    store, _ = pick(COURSE.model_copy(update={"apply_close_at": Extracted(value=datetime(2027, 1, 4, 15), state="check")}))
    assert of_type(store, "apply")[0].due_at is None and "확인" in of_type(store, "apply")[0].reason


def test_uncertain_deadline_does_not_erase_a_known_one():
    store, _ = pick(COURSE)
    pick(COURSE.model_copy(update={"apply_close_at": Extracted()}), store=store)
    assert of_type(store, "apply")[0].due_at == datetime(2027, 1, 4, 15)


def test_documents_before_and_after():
    documents = [RequiredDocument(name="참여신청서"), RequiredDocument(name="결과보고서", phase="after_apply")]
    store, _ = pick(COURSE.model_copy(update={"documents": documents}))
    assert (of_type(store, "prepare_doc")[0].title, of_type(store, "prepare_doc")[0].due_at.day) == ("참여신청서 준비", 4)
    assert (of_type(store, "submit_doc")[0].title, of_type(store, "submit_doc")[0].due_at) == ("결과보고서 제출", None)


def test_contest_has_no_attendance_task():
    store, _ = pick(extract(NOTICES["221625"]).offerings[0], student_a(), snapshot_a())
    assert {t.type for t in store.tasks.values()} == {"apply", "check_point"}


def test_student_entered_points():
    store, _ = pick(COURSE.model_copy(update={"point_entry": "student"}))
    assert "PDF" in of_type(store, "request_point")[0].reason


def test_closed_activity_cannot_be_selected():
    with pytest.raises(ValueError):
        pick(COURSE, now=datetime(2027, 1, 5))


def test_repost_with_another_title_keeps_the_first_key():
    first = extract(NOTICES["221572"]).offerings[0]
    second = extract(NOTICES["221572"].model_copy(update={"notice_id": "221600", "title": "[행복드림] 자기성장 집단상담"})).offerings[0]
    assert first.program_key != second.program_key
    shown = latest([second, first])
    assert [(o.notice_id, o.program_key) for o in shown] == [("221600", first.program_key)]


def test_only_the_latest_repost_is_shown():
    offerings = extract(NOTICES["221621"]).offerings + extract(NOTICES["221366"]).offerings
    assert {o.notice_id for o in latest(offerings)} == {"221621"} and len(latest(offerings)) == 3
