"""한 학기 동안 활동을 고르고, 참여하고, 포인트가 반영될 때까지. 학생과 활동은 모두 가상이다."""

from datetime import datetime, timedelta

import pytest

from agent.contracts import Eligibility, EventEntry, Extracted, JumpSnapshot, Offering, RequiredDocument, Session
from agent.extract import extract
from agent.jump_excel import build_snapshot
from agent.match import say_deadline, say_when
from agent.next_action import compare, link_records
from agent.pipeline import overview
from agent.requirements import next_belt
from agent.runner import check_deadlines, on_change, on_notice, on_select, on_sync
from agent.tools import MemoryServices

from .helpers import belt_xlsx, blue_xlsx, notices, points_xlsx, student_a, student_b, white_xlsx

D = datetime
NAME = "데이터 직무역량 심화교육"
HOUR = timedelta(hours=1)


def stated(value):
    return Extracted(value=value, quote="원문", state="stated") if value is not None else Extracted()


def activity(number, name, close, start, hours=3, **changes):
    """취업진로지원과가 포인트를 넣는 30점 활동. start는 시작 시각 하나 또는 여러 개."""
    starts = start if isinstance(start, list) else [start]
    base = dict(
        offering_id=f"{number}-1", notice_id=str(number), program_key=f"k{number}", name=name, activity_code="JOB_SKILL", code_basis="rule",
        claimed_points=stated(30.0), apply_close_at=stated(close), sessions_state="stated", attendance_rule="all", organizer="취업진로지원과",
        sessions=[Session(date=s.date(), start=s.time(), end=(s + timedelta(hours=hours)).time()) for s in starts],
        eligibility=Eligibility(found=True, enrollment="enrolled"), point_entry="org", posted_at=close.date() - timedelta(days=14), source_url=f"n/{number}",
    )
    return Offering(**{**base, **changes})


def row(day, status, decided="", name=NAME, points=30):
    return ("교육이수", "직무역량 심화교육", name, day, points, status, decided)


def excel(now, *rows, reasons=(), **belt):
    """이수현황과 승인내역을 함께 올린 자료."""
    snapshot = build_snapshot([blue_xlsx(**belt), points_xlsx(list(rows))], now, "YELLOW")
    for record, reason in zip(snapshot.points, reasons):
        record.reject_reason = reason
    return snapshot


def belt_only(now):
    return build_snapshot([blue_xlsx()], now, "YELLOW")


class Semester:
    """학생 한 명의 한 학기."""

    def __init__(self, *offerings, student=None, snapshot=None):
        self.offerings, self.services = list(offerings), MemoryServices()
        self.student, self.snapshot = student or student_b(), snapshot or excel(D(2026, 3, 1))

    def pick(self, offering, now, applied=True):
        run = on_select(self.student, self.snapshot, offering, self.services, now, known=self.offerings)
        if applied:
            self.mark("apply", offering)
        return run

    def mark(self, kind, offering=None, status="done"):
        for task in self.services.tasks.values():
            if task.type == kind and offering in (None, offering) and (offering is None or task.program_key == offering.program_key):
                task.status = status

    def todo(self, *kinds):
        return [t for t in self.services.tasks.values() if t.status == "todo" and t.type in kinds]

    def sync(self, snapshot, **options):
        """새 자료를 올리고 (결과, 새 알림)을 돌려준다."""
        result, run = on_sync(self.student, snapshot, self.snapshot, self.offerings, self.services, snapshot.synced_at, **options)
        self.snapshot = snapshot
        return result, [self.services.sent[k] for k in run.notified]

    def check(self, start, until=None, **options):
        """start부터 until까지 한 시간마다 확인해 보낸 알림."""
        sent, now = [], start
        while now <= (until or start):
            run = check_deadlines([(self.student, self.snapshot)], self.offerings, self.services, now, **options)
            sent += [self.services.sent[k] for k in run.notified]
            now += HOUR
        return sent


def course(**changes):
    """10월 10일 하루 교육."""
    return activity(1, NAME, D(2026, 10, 1, 18), D(2026, 10, 10, 10), 6, **changes)


def joined(**changes):
    """9월에 고르고 신청해 10월 10일에 참여한 학생."""
    offering = course(**changes)
    term = Semester(offering)
    term.pick(offering, D(2026, 9, 25, 9))
    term.mark("attend")
    return term, offering


# --- 1. 승인내역을 안 올린 것과 기록이 없는 것 --------------------------------------


def test_belt_file_alone_does_not_mean_no_record():
    other = activity(2, "반도체 공정 실습교육", D(2026, 10, 2, 18), D(2026, 10, 11, 10))
    term, _ = joined()
    term.offerings.append(other)
    term.pick(other, D(2026, 9, 25, 9))
    result, _ = term.sync(belt_only(D(2026, 11, 2)))
    assert [t.title for t in result.actions.tasks] == ["포인트 승인내역 엑셀 올리기"] and "외 1개" in result.actions.tasks[0].reason
    assert not term.todo("ask_office") and not result.actions.waiting
    # 두 파일을 다 올리면 청한 일은 닫히고, 정말 없는 기록만 묻는다.
    result, _ = term.sync(excel(D(2026, 11, 3), row("2026-10-12", "승인", "2026-10-20")))
    assert [t.title for t in result.actions.tasks] == ["반도체 공정 실습교육 포인트 입력 여부 문의"]
    assert "찾지 못했습니다" in result.actions.tasks[0].reason
    assert not [t for t in term.todo("check_point") if t.program_key is None]


def test_old_approvals_are_not_new_after_a_file_without_points():
    rows = [row("2026-10-12", "승인", "2026-10-20"), row("2026-05-01", "승인", "2026-05-10", name="봄 특강 모음")]
    full, partial = excel(D(2026, 10, 21), *rows), belt_only(D(2026, 11, 10))
    assert not [c for c in compare(partial, full) if c.kind == "approved"]
    assert (full.points_loaded, partial.points_loaded, partial.has_points) == (True, False, False)
    assert build_snapshot([points_xlsx([])], D(2026, 3, 5)).has_points
    # 형식이 바뀌기 전에 저장한 자료
    assert JumpSnapshot(synced_at=D(2026, 3, 5), points=full.points).has_points


# --- 2. 활동과 기록 잇기 ---------------------------------------------------------


def test_record_goes_to_the_activity_with_the_closest_name():
    basic = activity(1, "AI 활용 특강", D(2026, 10, 1), D(2026, 10, 5, 14))
    deep = activity(2, "AI 활용 특강 심화", D(2026, 10, 8), D(2026, 10, 12, 14))
    term = Semester(basic, deep)
    for offering in (basic, deep):
        term.pick(offering, D(2026, 9, 25))
    result, _ = term.sync(excel(D(2026, 10, 30), row("2026-10-13", "승인", "2026-10-14", name="AI 활용 특강 심화")))
    assert [t.title for t in result.actions.tasks] == ["AI 활용 특강 포인트 입력 여부 문의"]
    links = link_records([basic, deep], excel(D(2026, 10, 30), row("2026-10-13", "승인", name="2026학년도 AI 활용 특강 심화 2기")).points)
    assert list(links) == ["k2"]


def test_window_covers_early_entry_and_long_activities():
    # 3월부터 11월까지 하는 멘토링은 끝난 뒤 12월에 기록이 올라온다.
    mentoring = activity(3, "재학생 상시 멘토링", D(2026, 3, 10), [D(2026, 3, 20, 14), D(2026, 11, 27, 14)], 1)
    late = excel(D(2026, 12, 20), row("2026-12-01", "승인", name="재학생 상시 멘토링")).points
    assert link_records([mentoring], late)
    # 기관이 활동 전에 미리 넣기도 한다. 공지가 올라오기 전 기록은 지난 활동이다.
    early, before = (excel(D(2026, 10, 30), row(day, "신청")).points for day in ("2026-10-01", "2026-09-01"))
    assert link_records([course()], early) and not link_records([course()], before)


def test_monthly_activity_with_the_same_name():
    months = [activity(m, "월간 직무 특강", D(2026, m, 5), D(2026, m, 15, 14)) for m in (9, 10)]
    rows = [row("2026-09-16", "승인", name="월간 직무 특강"), row("2026-10-16", "신청", name="월간 직무 특강")]
    links = link_records(months, excel(D(2026, 10, 20), *rows).points)
    assert {k: r.status for k, r in links.items()} == {"k9": "approved", "k10": "submitted"}


def test_resubmission_replaces_the_rejection():
    term, _ = joined(point_entry="student")
    rejected = row("2026-10-12", "반려", "2026-10-20")
    term.sync(excel(D(2026, 10, 21), rejected, reasons=["증빙자료 미첨부"]))
    assert len(term.todo("fix_reject")) == 1
    result, _ = term.sync(excel(D(2026, 10, 23), rejected, row("2026-10-22", "신청"), reasons=["증빙자료 미첨부"]))
    assert not result.actions.tasks and len(result.actions.waiting) == 1 and not term.todo("fix_reject", "request_point")
    # 고른 활동이 아니어도 다시 신청해 승인된 반려는 묻지 않는다.
    old = excel(D(2026, 11, 1), row("2026-04-01", "반려", name="봄 특강 모음"), row("2026-04-12", "승인", name="봄 특강 모음"))
    assert not Semester(snapshot=old).sync(old)[0].actions.tasks


# --- 3. 되풀이되는 반려와 문의 ------------------------------------------------------


def test_second_different_rejection_is_told_again():
    term, _ = joined(point_entry="student")
    state = lambda day, status, why=None: excel(D(2026, 10, day), row("2026-10-12", status), reasons=[why])
    term.sync(state(14, "신청"))
    first = state(20, "반려", "증빙자료 미첨부")
    assert len(term.sync(first)[1]) == 1
    assert not term.sync(first)[1] and len(term.todo("fix_reject")) == 1
    term.mark("fix_reject")
    # 다시 신청한 사이에 올리지 않아 반려에서 반려로 보인다.
    result, (note,) = term.sync(state(28, "반려", "확인서 직인 누락"))
    assert "직인" in note.body and note.level == "now"
    assert [t.title for t in result.actions.tasks] == [f"{NAME}: 주관 부서 확인을 받아 다시 신청"]


def test_each_kind_of_enquiry_is_its_own_task():
    term, _ = joined()
    kinds = []
    for snapshot in (
        excel(D(2026, 10, 26)),
        excel(D(2026, 11, 20), row("2026-10-27", "신청")),
        excel(D(2026, 11, 22), row("2026-10-27", "반려")),
        excel(D(2026, 11, 24), row("2026-10-27", "보류")),
    ):
        (task,) = term.sync(snapshot)[0].actions.tasks
        kinds.append(task.task_key.split(":")[3])
        term.mark("ask_office")
    assert kinds == ["missing", "slow", "reject", "unknown"]


def test_second_approval_with_the_same_name_is_told():
    first, second = (row(day, "승인", day, name="월간 직무 특강") for day in ("2026-09-20", "2026-10-20"))
    term = Semester()
    assert len(term.sync(excel(D(2026, 10, 1), first))[1]) == 1
    both = excel(D(2026, 11, 1), first, second)
    assert len(term.sync(both)[1]) == 1 and not term.sync(both)[1]


# --- 4. 실제로 신청한 활동만 따라가기 -------------------------------------------------


def test_unconfirmed_application_is_asked_not_followed():
    offering = course()
    term = Semester(offering)
    term.pick(offering, D(2026, 9, 25), applied=False)
    notes = term.check(D(2026, 10, 2), D(2026, 11, 15))
    assert [(n.level, n.title) for n in notes] == [("digest", f"신청했는지 확인: {NAME}")]
    result, _ = term.sync(excel(D(2026, 11, 20)))
    assert not result.actions.tasks and result.actions.to_confirm == [f"{NAME}: 신청했다면 신청 완료로 표시해 주세요."]
    # 표시하지 않았어도 JUMP에 기록이 있으면 참여한 것이다.
    result, _ = term.sync(excel(D(2026, 11, 21), row("2026-10-12", "신청")))
    assert not result.actions.to_confirm and "문의" in result.actions.tasks[0].title


def test_dropped_activity_is_not_followed():
    term, offering = joined()
    term.mark("attend", offering, "cancelled")
    result, _ = term.sync(excel(D(2026, 11, 20)))
    assert not result.actions.tasks and not result.actions.to_confirm and not term.check(D(2026, 11, 20))


# --- 5. 고른 활동끼리 겹침 ---------------------------------------------------------


def test_overlap_with_a_chosen_activity_needs_a_check():
    first = activity(1, "A교육", D(2026, 10, 1, 18), D(2026, 10, 10, 10), 6)
    second = activity(2, "B교육", D(2026, 10, 3, 18), D(2026, 10, 10, 13), 4)
    line = "고른 활동 'A교육'과 시간이 겹칩니다: 10/10(토)."
    term = Semester(first, second)
    term.pick(first, D(2026, 9, 20))
    found = {m.name: m for m in overview(term.student, term.snapshot, term.offerings, term.services, D(2026, 9, 20)).matches}
    assert found["B교육"].verdict == "CHECK_NEEDED" and line in found["B교육"].to_confirm
    assert found["A교육"].verdict == "RECOMMEND"  # 자기 자신과는 겹치지 않는다.
    assert not [n for n in term.check(D(2026, 10, 2)) if "추천" in n.title]
    run = term.pick(second, D(2026, 10, 2))
    assert run.outcome == "check_needed" and line in run.summary
    # 참여를 취소하면 더는 겹치지 않는다.
    term.mark("attend", first, "cancelled")
    matches = overview(term.student, term.snapshot, term.offerings, term.services, D(2026, 10, 2)).matches
    assert {m.name: m.verdict for m in matches} == {"A교육": "CLOSED", "B교육": "RECOMMEND"}


def test_choosing_one_of_many_sessions_avoids_the_overlap():
    first = activity(1, "A교육", D(2026, 10, 1, 18), D(2026, 10, 10, 10), 6)
    second = activity(2, "B교육", D(2026, 10, 3, 18), [D(2026, 10, 10, 13), D(2026, 10, 17, 13)], attendance_rule="choose_one")
    term = Semester(first, second)
    term.pick(first, D(2026, 9, 20))
    assert {m.verdict for m in overview(term.student, term.snapshot, term.offerings, term.services, D(2026, 9, 20)).matches} == {"RECOMMEND"}


def test_new_notice_that_overlaps_is_not_recommended():
    notice, now = notices()["221621"], D(2026, 12, 30, 15)
    busy = activity(9, "겨울 데이터 캠프", D(2027, 1, 2), D(2027, 1, 8, 9), 12)
    term = Semester(busy)
    person = (term.student, term.snapshot)
    assert on_notice(notice, [person], MemoryServices(), now, known=[busy]).notified
    term.pick(busy, now)
    assert not on_notice(notice, [person], term.services, now, known=[busy]).notified


# --- 6. 선착순 신청 시작 -----------------------------------------------------------


def test_first_come_opening_is_told_once():
    offering = activity(
        3, "선착순 면접교육", D(2026, 10, 16, 18), D(2026, 10, 24, 10), first_come=True, apply_open_at=stated(D(2026, 10, 12, 10)))
    chosen, other = Semester(offering), Semester(offering)
    chosen.pick(offering, D(2026, 10, 1), applied=False)
    until = D(2026, 10, 12, 9)
    (note,) = chosen.check(D(2026, 10, 9), until)
    assert note.level == "now" and note.title == "신청 시작: 선착순 면접교육 신청" and "10월 12일(월) 10:00부터" in note.body
    (note,) = other.check(D(2026, 10, 9), until)
    assert note.level == "now" and note.title.startswith("추천 활동") and "신청은 10월 12일(월) 10:00부터" in note.body
    # 알림을 보고 고른 학생에게 같은 시작 시각을 또 알리지 않는다.
    other.pick(offering, D(2026, 10, 12, 8), applied=False)
    assert not other.check(D(2026, 10, 12, 8), until)
    plain = Semester(offering.model_copy(update={"first_come": False}))
    assert not plain.check(D(2026, 10, 9), until)


# --- 7. 활동이 끝난 뒤 -------------------------------------------------------------


def test_after_the_activity_the_student_is_guided():
    term, _ = joined(point_entry="student", documents=[RequiredDocument(name="결과보고서", phase="after_apply")])
    notes = term.check(D(2026, 10, 10, 15), D(2026, 10, 20))
    assert [(n.level, n.title) for n in notes] == [("digest", f"활동이 끝났습니다: {NAME}")]
    assert "결과보고서 제출" in notes[0].body and "포인트 신청" in notes[0].body
    term.mark("submit_doc")
    term.mark("request_point")
    (note,) = term.check(D(2026, 10, 20), D(2026, 11, 5))
    assert note.level == "digest" and note.title == f"포인트가 들어왔는지 확인: {NAME}"  # 엑셀 대신 버튼으로 묻는다.


@pytest.mark.parametrize("status, asked", [("승인", False), ("신청", True)])
def test_points_are_asked_only_when_unsettled(status, asked):
    term, _ = joined()
    term.sync(excel(D(2026, 10, 14), row("2026-10-12", status)))
    assert bool(term.check(D(2026, 10, 20), D(2026, 11, 5))) == asked


def test_point_deadline_is_told_once():
    offering = activity(7, NAME, D(2026, 11, 20, 18), D(2026, 12, 5, 10), point_entry="student")
    term, deadline = Semester(offering), D(2026, 12, 11, 18)
    term.pick(offering, D(2026, 11, 10))
    notes = [n for n in term.check(D(2026, 12, 1), D(2026, 12, 11), point_deadline=deadline) if "포인트 신청 마감" in n.title]
    assert [(n.level, n.title) for n in notes] == [("now", "포인트 신청 마감: 12월 11일(금) 18:00")] and NAME in notes[0].body
    term.mark("request_point")
    term.services.sent.clear()
    assert not [n for n in term.check(D(2026, 12, 9), point_deadline=deadline) if "포인트 신청 마감" in n.title]


# --- 8. 해결된 할 일 닫기 -----------------------------------------------------------


def test_enquiry_is_closed_when_the_point_arrives():
    term, _ = joined()
    term.sync(excel(D(2026, 10, 26)))
    assert len(term.todo("ask_office")) == 1
    term.sync(belt_only(D(2026, 10, 27)))
    assert len(term.todo("ask_office")) == 1  # 승인내역이 없으면 해결됐는지 알 수 없다.
    term.sync(excel(D(2026, 11, 3), row("2026-10-27", "승인", "2026-11-02"), elective_short="150점"))
    assert not term.todo("ask_office", "check_point")


def test_reflection_checks_are_closed():
    visit = ("기업탐방", "기업탐방", "우수기업탐방", "2026-10-20", 15, "승인", "2026-10-22")
    term = Semester()
    result, _ = term.sync(build_snapshot([points_xlsx([visit])], D(2026, 10, 25), "YELLOW"))
    assert [t.title for t in result.actions.tasks] == ["BLUE 벨트이수현황 엑셀 올리기"]
    result, _ = term.sync(excel(D(2026, 10, 26), visit, field_done=False))
    assert "이수 반영 확인" in result.actions.tasks[0].title and len(term.todo("check_point")) == 1
    result, _ = term.sync(excel(D(2026, 11, 5), visit))
    assert not result.actions.tasks and not term.todo("check_point")


def test_finished_task_does_not_come_back():
    term, _ = joined(point_entry="student")
    snapshot = excel(D(2026, 10, 11))
    assert [t.type for t in term.sync(snapshot)[0].actions.tasks] == ["request_point"]
    term.mark("request_point")
    assert not term.sync(snapshot)[0].actions.tasks


# --- 9. 오래된 엑셀 ---------------------------------------------------------------


def test_older_excel_is_warned_and_creates_nothing():
    term, _ = joined()
    old = excel(D(2026, 10, 14), row("2026-10-12", "신청"))
    new = excel(D(2026, 10, 21), row("2026-10-12", "승인", "2026-10-20"), elective_short="150점")
    term.sync(old)
    assert not term.sync(new)[0].warnings
    count = len(term.services.tasks)
    result, notes = term.sync(old.model_copy(update={"synced_at": D(2026, 11, 5)}))
    assert "오래된 엑셀" in result.warnings[0] and not notes and not result.actions.tasks
    assert len(term.services.tasks) == count and result.status.elective.need == 180  # 자료는 버리지 않는다.
    result, notes = term.sync(new.model_copy(update={"synced_at": D(2026, 11, 6)}))
    assert not result.warnings and not notes


def test_missing_books_do_not_look_like_an_old_excel():
    approved = row("2026-10-12", "승인", "2026-10-20")
    term = Semester(snapshot=excel(D(2026, 10, 21), approved))
    assert not term.sync(build_snapshot([points_xlsx([approved])], D(2026, 11, 1), "YELLOW"))[0].warnings


# --- 10. 새 학기에 달라진 학생 -------------------------------------------------------


def test_leave_of_absence_replaces_the_deadline_alert():
    offering = activity(11, "가을 재학생 교육", D(2026, 10, 30, 18), D(2026, 11, 7, 10))
    term = Semester(offering)
    term.pick(offering, D(2026, 9, 2), applied=False)
    assert not term.check(D(2026, 9, 3))
    term.student = student_b(enrollment="leave")
    (note,) = term.check(D(2026, 10, 28), D(2026, 10, 30, 17))
    assert "재학생 대상입니다" in note.body and "마감 임박" not in note.title and note.level == "now"


def test_grade_matters_only_before_applying():
    offering = activity(11, "2학년 진로교육", D(2027, 3, 5, 18), D(2027, 3, 20, 10), eligibility=Eligibility(found=True, grades=[2]))
    for applied, told in ((False, True), (True, False)):
        term = Semester(offering, student=student_b(grade=2))
        term.pick(offering, D(2027, 2, 25), applied=applied)
        term.student = student_b(grade=3)
        assert bool(term.check(D(2027, 3, 2))) == told


def test_new_timetable_clash_is_told_once():
    tuesdays = [D(2026, 9, 8, 15) + timedelta(weeks=i) for i in range(6)]
    offering = activity(10, "가을 화요 교육", D(2026, 8, 28, 18), tuesdays, 2)
    lecture = dict(day="TUE", start="15:00", end="18:00", label="자료구조", valid_from="2026-09-01", valid_to="2026-12-21")
    term = Semester(offering)
    term.pick(offering, D(2026, 8, 20))
    term.student = student_b(timetable=[lecture])
    notes = term.check(D(2026, 9, 1), D(2026, 10, 13, 12))
    assert len(notes) == 1 and "내 일정과 겹칩니다: 9/8(화) 자료구조" in notes[0].body
    # 겹치는 줄 알고 고른 활동은 마감만 알린다.
    aware = Semester(offering, student=term.student)
    aware.pick(offering, D(2026, 8, 20), applied=False)
    assert [n.title for n in aware.check(D(2026, 8, 27))] == ["마감 임박: 가을 화요 교육 신청"]


def test_clash_told_with_the_notice_change_is_not_told_again():
    notice, now = notices()["221621"], D(2026, 12, 30, 15)
    before = extract(notice).offerings
    busy = EventEntry(start="2027-01-08T13:00", end="2027-01-08T15:00", label="아르바이트")
    term = Semester(*before)
    term.pick(before[2], now)
    moved = notice.model_copy(update={"body_text": notice.body_text.replace("7, 8, 9교시\n(15:00-18:00)", "5, 6, 7교시\n(13:00-16:00)")})
    term.student = student_b(events=[busy])
    run = on_change(moved, before, [(term.student, term.snapshot)], term.services, now)
    assert "아르바이트" in term.services.sent[run.notified[0]].body
    term.offerings = run.offerings
    assert not [n for n in term.check(now + HOUR) if "참여할 수 있는지" in n.title]


# --- 11. 현재 벨트와 자정 마감 -------------------------------------------------------


@pytest.mark.parametrize("profile, jump, expected", [("BLUE", "YELLOW", "RED"), ("YELLOW", "BLUE", "RED"), ("ORANGE", "YELLOW", "BLUE"), ("NONE", None, "WHITE")])
def test_the_higher_belt_is_current(profile, jump, expected):
    student = student_b(current_belt=profile, target_belt="RED")
    assert next_belt(student, JumpSnapshot(synced_at=D(2026, 11, 5), current_belt=jump))[0] == expected


def test_midnight_deadline_belongs_to_the_day_before():
    midnight = D(2027, 1, 1)
    assert say_deadline(midnight) == "12월 31일(목) 24:00" and say_when(midnight) == "1월 1일(금)"
    assert say_deadline(D(2026, 12, 31, 23, 59)) == "12월 31일(목)"
    camp = activity(12, "1월 캠프", midnight, D(2027, 1, 20, 10), apply_open_at=stated(D(2026, 12, 31)))
    term = Semester(camp)
    (match,) = overview(term.student, term.snapshot, [camp], term.services, D(2026, 12, 30, 15)).matches
    assert "12월 31일(목)부터 12월 31일(목) 24:00까지 신청할 수 있습니다." in match.reasons
    term.pick(camp, D(2026, 12, 30, 15), applied=False)
    assert "12월 31일(목) 24:00까지" in term.check(D(2026, 12, 30, 16))[0].body
    # 해를 넘겨 2월에 기록이 없으면 새 자료로 확인한 뒤 묻는다.
    term.mark("apply")
    assert [t.type for t in term.sync(excel(D(2027, 2, 5)))[0].actions.tasks] == ["ask_office"]


# --- 12. 알림 줄이기 --------------------------------------------------------------


def freshman(short="120점", done=False):
    if not done:
        return student_a(), build_snapshot([white_xlsx(short)], D(2026, 3, 5), "NONE")
    items = [(name, True, [(name, "1건", "", True)]) for name in ("대학생활계획서", "인성검사, 적성검사 中 택 1", "독서감상문 3권", "외국어수준 2등급 이상")]
    return student_a(), build_snapshot([belt_xlsx(items, None, ("200점", short))], D(2026, 3, 5), "NONE")


@pytest.mark.parametrize("done, level", [(False, "digest"), (True, "now")])
def test_total_only_activity_is_urgent_only_when_nothing_else_is_missing(done, level):
    lecture = activity(1, "개강 특강", D(2026, 3, 8, 18), D(2026, 3, 20, 18), 2, activity_code="LECT_CAMPUS", claimed_points=stated(10.0))
    student, snapshot = freshman(done=done)
    (note,) = Semester(lecture, student=student, snapshot=snapshot).check(D(2026, 3, 7), D(2026, 3, 8, 17))
    assert note.level == level


def test_same_deadline_is_not_repeated_after_choosing():
    offering = course(documents=[RequiredDocument(name="신청서")])
    term = Semester(offering)
    (note,) = term.check(D(2026, 9, 30, 9))
    assert note.title.startswith("추천 활동") and note.level == "now"
    term.pick(offering, D(2026, 9, 30, 9, 30), applied=False)
    assert not term.check(D(2026, 9, 30, 10), D(2026, 10, 1, 17))
    # 미리 알린 적이 없으면 알린다. 신청을 마치면 신청 서류를 재촉하지 않는다.
    quiet = Semester(offering)
    quiet.pick(offering, D(2026, 9, 30, 9, 30), applied=False)
    assert len(quiet.check(D(2026, 9, 30, 10), D(2026, 10, 1, 17))) == 1
    assert not joined(documents=offering.documents)[0].check(D(2026, 9, 30, 10))


def test_senior_in_november_repeated_checks_send_nothing_new():
    """11월 4학년: 고른 활동, 추천 활동, 지난 활동이 섞여 있어도 두 번째 실행은 조용하다."""
    past, soon = course(), activity(2, "반도체 공정 실습교육", D(2026, 11, 6, 18), D(2026, 11, 20, 14))
    fresh = activity(3, "이차전지 소재 실습교육", D(2026, 11, 6, 18), D(2026, 11, 21, 14))
    term = Semester(past, soon, fresh, student=student_b(grade=4, registered_semesters=8))
    term.pick(past, D(2026, 9, 25))
    term.pick(soon, D(2026, 11, 1), applied=False)
    now = D(2026, 11, 5, 9)
    assert sorted(n.title for n in term.check(now)) == [f"다녀왔는지 확인: {NAME}", "마감 임박: 반도체 공정 실습교육 신청", "추천 활동: 이차전지 소재 실습교육"]
    tasks = {k: t.status for k, t in term.services.tasks.items()}
    assert not term.check(now, now + 3 * HOUR) and tasks == {k: t.status for k, t in term.services.tasks.items()}
