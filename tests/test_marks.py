"""버튼으로 점수를 이어가고, 엑셀을 올렸을 때 두 번 세지 않는지. 학생과 활동은 모두 가상이다."""

import pytest

from agent.assistant import tell
from agent.contracts import Extracted
from agent.marks import carry, check_ins, press
from agent.pipeline import overview
from agent.requirements import requirement_status
from agent.runner import on_mark
from agent.tasks import MemoryStore

from .helpers import blue_xlsx, build_snapshot, student_b
from .test_semester_flow import NAME, D, Semester, activity, belt_only, course, excel, row, stated

START, AFTER, LATER = D(2026, 9, 25, 9), D(2026, 10, 10, 18), D(2026, 10, 25, 9)


class Person(Semester):
    """버튼만 누르는 학생. 엑셀은 9월 1일에 한 번 올렸다."""

    def __init__(self, *offerings, snapshot=None, **options):
        super().__init__(*offerings, snapshot=snapshot or excel(D(2026, 9, 1)), **options)
        for offering in offerings:
            self.pick(offering, START, applied=False)

    def push(self, offering, action, now):
        result, _ = on_mark(self.student, self.snapshot, offering, action, self.services, now, known=self.offerings)
        return result

    def see(self, now=LATER, snapshot=None, **options):
        return overview(self.student, snapshot or self.snapshot, self.offerings, self.services, now, **options)


def points(status):
    p = status.pending
    return (p.waiting_elective, p.approved_elective, p.elective_left) if p else (0, 0, status.elective.need)


# --- 버튼과 점수 -----------------------------------------------------------------


def test_points_continue_without_a_new_excel():
    offering = course()
    me = Person(offering)
    said = me.push(offering, "applied", START)
    assert points(said.status) == (0, 0, 180) and "10/10(토) 10:00에 참여" in said.lines[0]
    said = me.push(offering, "attended", AFTER)
    assert points(said.status) == (30, 0, 150) and "30점을 승인 대기에 넣었어요" in said.lines[0]
    assert "BLUE 선택 점수는 이제 150점 남아요." in said.lines and said.check_in.stage == "attended"
    said = me.push(offering, "approved", LATER)
    assert points(said.status) == (0, 30, 150) and "엑셀은 지금 올리지 않으셔도" in said.lines[0]
    # JUMP에서 확인된 점수는 그대로다.
    assert (said.status.elective.earned, said.status.elective.need, said.status.complete) == (120, 180, False)


def test_student_entry_counts_only_after_requesting_points():
    offering = course(point_entry="student")
    me = Person(offering)
    me.push(offering, "applied", START)
    said = me.push(offering, "attended", AFTER)
    assert points(said.status)[0] == 0 and "직접 신청" in said.lines[0]
    assert [b.label for b in said.check_in.buttons] == ["포인트 신청했어요", "되돌리기"]
    assert points(me.push(offering, "claimed", AFTER).status) == (30, 0, 150)
    assert points(me.push(offering, "approved", LATER).status) == (0, 30, 150)


def test_a_skipped_step_is_filled_in():
    offering = course()
    me = Person(offering)
    assert points(me.push(offering, "approved", LATER).status) == (0, 30, 150)
    assert not me.todo("apply", "attend", "check_point")


def test_pressing_twice_changes_nothing():
    offering = course()
    me = Person(offering)
    first = me.push(offering, "attended", AFTER)
    assert me.push(offering, "attended", AFTER).status == first.status
    assert me.see().status == me.see().status


def test_undo_goes_back_one_step_at_a_time():
    offering = course(point_entry="student")
    me = Person(offering)
    for action, now in (("applied", START), ("attended", AFTER), ("claimed", AFTER), ("approved", LATER)):
        me.push(offering, action, now)
    stages = [me.push(offering, "undo", LATER).check_in.stage for _ in range(4)]
    assert stages == ["claimed", "attended", "applied", "chosen"]
    assert me.see().status.pending is None


def test_missed_removes_the_plan_and_can_be_undone():
    offering = course()
    me = Person(offering)
    me.push(offering, "applied", START)
    assert me.services.events
    said = me.push(offering, "missed", AFTER)
    assert [b.action for b in said.check_in.buttons] == ["undo"] and said.status.pending is None and not me.services.events
    assert not me.check(AFTER, LATER)
    assert me.push(offering, "undo", LATER).check_in.stage == "applied" and me.services.events


@pytest.mark.parametrize("action, now, message", [
    ("attended", START, "아직 끝나지 않은 활동"), ("approved", START, "아직 끝나지 않은 활동"), ("fly", AFTER, "모르는 버튼"),
])
def test_buttons_that_do_not_fit_are_refused(action, now, message):
    offering = course()
    me = Person(offering)
    before = {k: t.status for k, t in me.services.tasks.items()}
    with pytest.raises(ValueError, match=message):
        me.push(offering, action, now)
    assert before == {k: t.status for k, t in me.services.tasks.items()}


def test_applying_before_it_opens_and_unknown_activities_are_refused():
    offering = course(apply_open_at=stated(D(2026, 9, 28, 9)))
    with pytest.raises(ValueError, match="9월 28일"):
        Person(offering).push(offering, "applied", START)
    with pytest.raises(ValueError, match="고르지 않은"):
        press(student_b(), offering, "applied", MemoryStore(), START)


def test_unknown_points_are_not_added():
    offering = course(claimed_points=Extracted(value=30.0, state="check"))
    me = Person(offering)
    said = me.push(offering, "attended", AFTER)
    assert points(said.status) == (0, 0, 180) and any("몇 점인지 몰라" in line for line in said.status.to_confirm)


def test_survey_is_done_when_submitted():
    survey = activity(5, "학생 생활 실태 조사", D(2026, 10, 1, 18), [], activity_code="SURVEY", kind="survey", attendance_rule="none",
                      sessions_state="missing", claimed_points=stated(10.0))
    me = Person(survey, snapshot=excel(D(2026, 9, 1), total_short="100점"))
    assert [b.label for b in me.see(START).check_ins[0].buttons] == ["참여했어요", "빼기"]
    status = me.push(survey, "applied", START).status
    assert (status.pending.waiting_total, status.pending.waiting_elective, status.pending.total_left) == (10, 0, 90)


# --- 필수 항목 ------------------------------------------------------------------


def visit(number=8, **changes):
    return activity(number, "반도체 기업탐방", D(2026, 10, 1, 18), D(2026, 10, 12, 10), activity_code="COMPANY_VISIT", **changes)


def field(status):
    return next(i for i in status.items if i.item_id == "BLUE.FIELD")


def test_required_item_waits_and_is_not_recommended_again():
    offering = visit()
    me = Person(offering, snapshot=excel(D(2026, 9, 1), field_done=False))
    status = me.push(offering, "applied", START).status
    assert field(status).status == "missing" and "신청해 두었습니다" in field(status).note
    other = visit(9, sessions=[], posted_at=D(2026, 10, 20).date(), apply_close_at=stated(D(2026, 11, 1))).model_copy(update={"name": "2차전지 기업탐방"})
    carried = lambda: carry(me.snapshot, me.offerings, me.services.list_tasks("na"))
    (message,) = tell(me.student, carried(), [other], LATER)
    assert message.role == "required" and "'반도체 기업탐방'로 이미 신청해" in message.lines[1]
    said = me.push(offering, "attended", D(2026, 10, 12, 18))
    assert field(said.status).status == "waiting" and "승인되면 BLUE 필수" in " ".join(said.lines)
    assert tell(me.student, carried(), [other], LATER)[0].role != "required"
    # 확인된 필수 개수는 엑셀로만 늘어난다.
    assert said.status.summary.required_done == 7


def test_a_guess_does_not_fill_a_required_item():
    offering = visit(code_basis="guess")
    me = Person(offering, snapshot=excel(D(2026, 9, 1), field_done=False))
    assert field(me.push(offering, "attended", LATER).status).status == "missing"


# --- 엑셀과 겹칠 때 ----------------------------------------------------------------


def test_new_excel_replaces_the_mark():
    offering = course()
    me = Person(offering)
    me.push(offering, "attended", AFTER)
    waiting = me.see(LATER, excel(D(2026, 10, 20), row("2026-10-12", "신청"))).status
    assert points(waiting) == (30, 0, 150)  # 신청 기록과 버튼을 합쳐 60점이 되지 않는다.
    done = me.see(LATER, excel(D(2026, 10, 24), row("2026-10-12", "승인", "2026-10-20"), elective_short="150점"))
    assert done.status.pending is None and done.status.elective.need == 150 and not done.check_ins


def test_a_record_under_another_name_is_not_added_twice():
    offering = course()
    me = Person(offering)
    me.push(offering, "approved", LATER)
    status = me.see(D(2026, 11, 2), excel(D(2026, 11, 1), row("2026-10-13", "승인", "2026-10-20", name="빅데이터 과정"), elective_short="150점")).status
    assert points(status) == (0, 0, 150) and any("'빅데이터 과정' 기록과 같은 활동" in line for line in status.to_confirm)


def test_marks_missing_from_a_newer_excel_are_not_trusted():
    offering = course()
    me = Person(offering)
    me.push(offering, "approved", LATER)
    status = me.see(D(2026, 11, 2), excel(D(2026, 11, 1))).status
    assert points(status) == (0, 0, 180) and any("새로 올린 엑셀에서 찾지 못해" in line for line in status.to_confirm)
    # 엑셀을 받은 뒤에 누른 버튼은 믿는다.
    assert points(me.see(LATER, excel(D(2026, 10, 24))).status) == (0, 30, 150)


def test_department_has_two_weeks_before_the_excel_is_trusted():
    offering = course()
    me = Person(offering)
    me.push(offering, "attended", AFTER)
    assert points(me.see(LATER, excel(D(2026, 10, 15))).status)[0] == 30
    late = me.see(D(2026, 10, 27), excel(D(2026, 10, 26)))
    assert points(late.status)[0] == 0 and [t.type for t in late.actions.tasks] == ["ask_office"]


def test_belt_file_alone_may_already_include_the_points():
    offering = course()
    me = Person(offering)
    me.push(offering, "attended", AFTER)
    status = me.see(LATER, belt_only(D(2026, 10, 24))).status
    assert points(status)[0] == 0 and any("승인내역 엑셀도" in line for line in status.to_confirm)
    assert points(me.see(LATER, belt_only(D(2026, 10, 1))).status)[0] == 30


def test_rejected_then_requested_again():
    offering = course(point_entry="student")
    me = Person(offering)
    me.push(offering, "claimed", AFTER)
    me.snapshot = excel(D(2026, 10, 20), row("2026-10-12", "반려", "2026-10-19"), reasons=["증빙자료 미첨부"])
    seen = me.see(D(2026, 10, 21))
    assert seen.status.pending is None and seen.check_ins[0].ask and seen.check_ins[0].buttons[0].label == "다시 신청했어요"
    assert me.todo("fix_reject")
    said = me.push(offering, "claimed", D(2026, 10, 22))
    assert points(said.status) == (30, 0, 150) and not me.todo("fix_reject")
    assert not [t for t in me.see(D(2026, 10, 23)).actions.tasks if t.type == "fix_reject"]


def test_two_activities_with_one_record():
    one, other = course(), activity(2, "반도체 공정 실습교육", D(2026, 10, 2, 18), D(2026, 10, 11, 10))
    me = Person(one, other)
    for offering in (one, other):
        me.push(offering, "attended", D(2026, 10, 12))
    assert points(me.see().status)[0] == 60
    # 기록 하나는 활동 하나에만 잇는다.
    assert points(me.see(LATER, excel(D(2026, 10, 20), row("2026-10-12", "신청"))).status)[0] == 60


def test_belt_file_from_before_the_activity_is_enough():
    offering = course()
    me = Person(offering, snapshot=belt_only(D(2026, 9, 1)))
    assert points(me.push(offering, "attended", AFTER).status)[0] == 30
    assert not me.see().actions.tasks  # 활동 전에 받은 이수현황이므로 승인내역까지 청하지 않는다.


@pytest.mark.parametrize("start, rule, said", [
    (D(2026, 10, 10, 10), "all", "10/10(토) 10:00에 참여"),
    ([D(2026, 10, 6, 10), D(2026, 10, 10, 10)], "all", "10/6(화)부터 10/10(토)까지"),
    ([D(2026, 10, 6, 10), D(2026, 10, 10, 10)], "choose_one", "10/6(화), 10/10(토) 중 고르신 날"),
])
def test_the_day_to_go_is_said(start, rule, said):
    offering = activity(1, NAME, D(2026, 10, 1, 18), start, attendance_rule=rule)
    me = Person(offering)
    pressed = me.push(offering, "applied", START)
    assert said in pressed.lines[0] and said in pressed.check_in.text


# --- 엑셀은 언제 청하는지 ------------------------------------------------------------


def titles(notes):
    return [n.title for n in notes]


def test_excel_is_not_asked_until_it_is_needed():
    offering = course()
    me = Person(offering)
    me.push(offering, "attended", AFTER)
    notes = me.check(D(2026, 10, 11), D(2026, 11, 20))
    assert titles(notes) == [f"포인트가 들어왔는지 확인: {NAME}"]
    assert not me.see(D(2026, 11, 20)).actions.tasks
    # 학기 포인트 신청 마감이 다가오면 한 번 확인한다.
    deadline = D(2026, 12, 11, 18)
    asked = [n for n in me.check(D(2026, 11, 21), D(2026, 12, 11), point_deadline=deadline) if "엑셀" in n.title]
    assert len(asked) == 1
    assert "엑셀 올리기" in me.see(D(2026, 12, 1), point_deadline=deadline).actions.tasks[0].title
    # 며칠 전에 올렸으면 또 청하지 않는다.
    assert not me.see(D(2026, 12, 1), excel(D(2026, 11, 28), row("2026-10-12", "신청")), point_deadline=deadline).actions.tasks[1:]


def test_full_belt_by_marks_still_needs_the_excel():
    offering = course(claimed_points=stated(180.0))
    me = Person(offering)
    said = me.push(offering, "approved", LATER)
    assert said.status.pending.ready and not said.status.complete and "벨트를 신청하기 전에 JUMP 엑셀" in said.lines[-1]
    notes = me.check(D(2026, 10, 25), D(2026, 11, 20))
    assert titles(notes) == ["JUMP 엑셀을 새로 올려 주세요"] and "BLUE에 필요한 것을 모두 채웠습니다" in notes[0].body
    full = me.see(D(2026, 11, 2), excel(D(2026, 11, 1), row("2026-10-12", "승인", "2026-10-20", points=180), elective_short=""))
    assert full.status.complete and full.status.pending is None


def test_after_the_activity_the_student_is_asked_whether_they_went():
    offering = course()
    me = Person(offering)
    me.push(offering, "applied", START)
    notes = me.check(D(2026, 10, 10, 9), D(2026, 10, 14))
    assert titles(notes) == [f"활동이 끝났습니다: {NAME}"] and notes[0].body.startswith("다녀오셨나요?")


# --- 나머지 --------------------------------------------------------------------


def test_check_ins_put_questions_first():
    past, soon = course(), activity(2, "반도체 공정 실습교육", D(2026, 10, 20, 18), D(2026, 10, 30, 14))
    me = Person(soon, past)
    asks = me.see(D(2026, 10, 12)).check_ins
    assert [(c.name, c.ask) for c in asks] == [(NAME, True), ("반도체 공정 실습교육", False)]
    assert "신청하셨나요?" in asks[0].text and [b.action for b in asks[0].buttons] == ["applied", "missed"]


def test_saved_snapshot_is_not_changed():
    offering = course()
    me = Person(offering)
    before = me.snapshot.model_dump()
    me.push(offering, "attended", AFTER)
    me.see()
    assert me.snapshot.model_dump() == before
    once = carry(me.snapshot, me.offerings, me.services.list_tasks("na"))
    assert carry(once, me.offerings, me.services.list_tasks("na")) == once


def test_reposted_notice_is_counted_once():
    offering = course()
    me = Person(offering)
    me.push(offering, "attended", AFTER)
    me.offerings.append(offering.model_copy(update={"offering_id": "9-1", "notice_id": "9", "repost": True}))
    assert points(me.see().status)[0] == 30


def test_submitted_records_without_a_mark_are_shown_as_waiting():
    snapshot = excel(D(2026, 10, 20), row("2026-10-12", "신청", name="봄 특강 모음"))
    status = requirement_status(student_b(), snapshot)
    assert points(status) == (30, 0, 150) and status.elective.need == 180


def test_check_ins_leave_out_what_was_never_chosen():
    assert check_ins(build_snapshot([blue_xlsx()], START, "YELLOW"), [course()], [], START) == []
