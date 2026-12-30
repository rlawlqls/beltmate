"""차수가 나뉜 공지, 다음 달 모집, 이름이 바뀐 재공지. 학생과 활동은 모두 가상이다."""

from datetime import date, datetime, timedelta

import pytest

from agent import pipeline
from agent.contracts import Notice
from agent.extract import parse_eligibility
from agent.match import judge
from agent.next_action import link_records
from agent.pipeline import find, latest, overview, read
from agent.requirements import requirement_status
from agent.runner import check_deadlines, on_change, on_notice, on_select
from agent.tools import MemoryServices

from .helpers import snapshot_b, student_b
from .test_semester_flow import Semester, activity, excel, row

D = datetime
NAME = "NCS 직무역량 심화교육"
FIRST = D(2026, 11, 2, 9)


def rows(*numbers, later=0):
    """1차는 11/6 마감 11/10 교육이고, 차수마다 사흘씩 늦다."""
    lines = ["큰사람포인트 직무역량 심화교육 30점", "모집대상 : 재학생", "차수 | 신청기간 | 교육일시"]
    for n in numbers:
        shift = timedelta(days=3 * (n - 1))
        opens, closes, held = date(2026, 11, 2) + shift, date(2026, 11, 6) + shift + timedelta(days=later), date(2026, 11, 10) + shift
        lines.append(f"{n}차 | {opens.month}. {opens.day}. ~ {closes.month}. {closes.day}. | {held.month}. {held.day}. 14:00~17:00")
    return "\n".join(lines)


def notice(number, title, body, posted=date(2026, 11, 2)):
    return Notice(notice_id=str(number), url=f"n/{number}", title=title, department="취업진로지원과", posted_at=posted, body_text=body)


class Rounds:
    """학생 한 명이 차수를 고른 뒤의 흐름."""

    def __init__(self, *numbers, pick=(), title=f"{NAME} 참여자 모집 안내"):
        self.services, self.person = MemoryServices(), (student_b(timetable=[]), snapshot_b())
        self.title = title
        self.known = on_notice(notice(900, title, rows(*numbers)), [self.person], self.services, FIRST).offerings
        for n in pick:
            on_select(*self.person, self.of(n), self.services, FIRST, known=self.known)
        self.told = set(self.services.sent)

    def of(self, n):
        return next(o for o in self.known if o.name.endswith(f" {n}차"))

    def new(self):
        """전에 확인한 뒤로 보낸 알림."""
        notes = [n for k, n in self.services.sent.items() if k not in self.told]
        self.told = set(self.services.sent)
        return notes

    def hear(self, title, body="", number=950, now=D(2026, 11, 6, 9)):
        run = on_notice(notice(number, title, body, now.date()), [self.person], self.services, now, known=self.known)
        self.known = [o for o in self.known if o.notice_id != str(number)] + run.offerings
        return run

    def edit(self, body, title=None, now=D(2026, 11, 3, 9), **options):
        before = [o for o in self.known if o.notice_id == "900"]
        run = on_change(notice(900, title or self.title, body), before, [self.person], self.services, now, **options)
        self.known = [o for o in self.known if o.notice_id != "900"] + run.offerings
        return run

    def check(self, start, days, step=6):
        for hour in range(0, 24 * days, step):
            check_deadlines([self.person], self.known, self.services, start + timedelta(hours=hour))
        return self.new()

    def left(self, n):
        return {t.status for t in self.services.tasks.values() if t.program_key == self.of(n).program_key}


# --- 1. 어느 차수를 취소했는지 ------------------------------------------------------


@pytest.mark.parametrize("title, body", [
    (f"{NAME} 2차 취소 안내", ""),
    (f"{NAME} 취소 안내", "강사 사정으로 2차 교육이 취소되었습니다. 1차는 그대로 합니다."),
])
def test_only_the_named_round_is_cancelled(title, body):
    term = Rounds(1, 2, 3, 4, pick=(2, 3))
    run = term.hear(title, body)
    assert [(o.name, o.cancelled) for o in run.offerings] == [(f"{NAME} 2차", True)] and run.outcome == "ready"
    assert [(n.level, n.title) for n in term.new()] == [("now", f"활동 취소: {NAME} 2차")]
    assert (term.left(2), term.left(3)) == ({"cancelled"}, {"todo"})
    assert [o.name for o in latest(term.known) if o.cancelled] == [f"{NAME} 2차"]
    # 같은 공지를 다시 넣어도 조용하다.
    term.hear(title, body)
    assert not term.new()


def test_all_rounds_are_cancelled():
    term = Rounds(1, 2, 3, pick=(2, 3))
    assert len(term.hear(f"{NAME} 전 차수 취소 안내").offerings) == 3
    assert (term.left(2), term.left(3)) == ({"cancelled"}, {"cancelled"}) and not term.services.events


@pytest.mark.parametrize("title, level", [(f"{NAME} 취소 안내", "now"), (f"{NAME} 조기 마감 안내", "digest")])
def test_unnamed_round_is_asked_not_cancelled(title, level):
    term = Rounds(1, 2, 3, pick=(2, 3))
    run = term.hear(title, "양해 바랍니다.")
    assert run.outcome == "check_needed" and not run.offerings and "확인해야 합니다" in run.summary
    (note,) = term.new()
    assert note.level == level and note.title.endswith(f"됐는지 확인 필요: {NAME} 2차 외 1개")
    assert term.left(2) == term.left(3) == {"todo"} and term.services.events
    term.hear(title, "양해 바랍니다.")
    assert not term.new()


def test_unclear_notice_is_quiet_for_those_who_did_not_choose():
    term = Rounds(1, 2, 3)
    assert term.hear(f"{NAME} 취소 안내").outcome == "check_needed" and not term.new()


def test_early_end_of_one_round():
    term = Rounds(1, 2, 3, pick=(3,))
    run = term.hear(f"{NAME} 2차 조기 마감 안내", "정원이 차서 2차는 조기 마감되었습니다.")
    assert [(o.name[-2:], o.closed, o.cancelled) for o in run.offerings] == [("2차", True, False)] and not term.new()


@pytest.mark.parametrize("names, title, sure, unsure", [
    (["면접교육 기초과정 4차", "면접교육 심화과정 4차"], "면접교육 4차 취소 안내", [], [0, 1]),
    (["면접교육 기초과정 4차", "면접교육 심화과정 4차"], "면접교육 심화 4차 취소 안내", [1], []),
    (["면접교육 기초과정 4차", "면접교육 심화과정 5차"], "면접교육 5차 취소 안내", [1], []),
    (["멘토링 데이 모집(1~10차)"], "멘토링 데이 3차 취소 안내", [], [0]),
    (["멘토링 데이 모집(4~10차) 4차", "멘토링 데이 모집(4~10차) 5차"], "멘토링 데이 모집 5차 취소 안내", [1], []),
    (["4차 산업혁명 특강"], "4차 산업혁명 특강 취소 안내", [0], []),
    (["진로 캠프"], "진로 캠프 2차 취소 안내", [], [0]),
    (["진로 캠프 1차"], "창업 캠프 1차 취소 안내", [], []),
])
def test_which_activity_a_cancellation_means(names, title, sure, unsure):
    offerings = [activity(1, name, D(2026, 11, 20), D(2026, 11, 25, 14), offering_id=f"1-{i}", program_key=f"k{i}") for i, name in enumerate(names)]
    found = find(notice(9, title, "", date(2026, 11, 10)), offerings)
    assert [[o.name for o in part] for part in found] == [[names[i] for i in part] for part in (sure, unsure)]


# --- 2, 5, 8, 9. 고쳐진 공지와 다른 차수 ----------------------------------------------


def test_vanished_round_is_told_once_and_kept():
    term = Rounds(1, 2, 3, 4, pick=(4,))
    run = term.edit(rows(1, 2, 3))
    assert run.outcome == "check_needed" and {o.name[-2:] for o in run.offerings} == {"1차", "2차", "3차", "4차"}
    assert [(n.level, n.title) for n in term.new()] == [("now", f"공지에서 찾을 수 없음: {NAME} 4차")]
    assert term.left(4) == {"todo"}
    term.edit(rows(1, 2, 3))
    assert not term.new()
    # 고르지 않은 학생에게는 사라진 차수를 권하지 않는다.
    other = Rounds(1, 2)
    other.edit(rows(1))
    assert not [n for n in other.check(D(2026, 11, 7), 3) if "2차" in n.title]


def test_ids_stay_with_their_round():
    term = Rounds(1, 2, 3, pick=(3,))
    run = term.edit(rows(2, 3, 4))
    ids = {o.name[-2:]: o.offering_id for o in run.offerings}
    assert ids == {"1차": "900-1", "2차": "900-2", "3차": "900-3", "4차": "900-4"}
    assert {t.offering_id for t in term.services.tasks.values()} == {"900-3"}


def test_edited_notice_cancels_only_the_named_round():
    term = Rounds(1, 2, 3, pick=(2, 3))
    term.edit("강사 사정으로 2차 교육이 취소되었습니다.", title=f"{NAME} 2차 취소 안내")
    assert (term.left(2), term.left(3)) == ({"cancelled"}, {"todo"})


def test_other_rounds_are_not_recommended_after_choosing_one():
    term = Rounds(1, 2, 3, 4, 5, pick=(3,))
    assert not [n.title for n in term.check(D(2026, 11, 3), 20) if n.title.startswith("추천")]
    result = overview(*term.person, term.known, term.services, D(2026, 11, 3))
    said = {m.name[-2:]: " ".join(m.to_confirm) for m in result.matches}
    assert "이미 골랐습니다" in said["4차"] and "이미 골랐습니다" not in said["3차"]
    # 참여하지 않기로 하면 다른 차수를 다시 권한다.
    for task in term.services.tasks.values():
        task.status = "cancelled"
    assert [n for n in term.check(D(2026, 11, 14), 2) if n.title.startswith("추천")]


def test_basic_and_advanced_courses_are_different():
    basic, second, deep = (
        activity(1, f"면접교육 {name}", D(2026, 11, day), D(2026, 11, day + 5, 14), offering_id=f"1-{day}", program_key=f"k{day}", posted_at=date(2026, 11, 1))
        for name, day in (("기초과정 1차", 10), ("기초과정 2차", 12), ("심화과정 1차", 14))
    )
    term = Semester(basic, second, deep)
    term.pick(basic, D(2026, 11, 2))
    assert [n.title for n in term.check(D(2026, 11, 9), D(2026, 11, 13, 12))] == ["추천 활동: 면접교육 심화과정 1차"]


def test_added_round_that_overlaps_is_not_recommended():
    other = activity(1, "면접 캠프", D(2026, 11, 10), D(2026, 11, 16, 13), hours=5)
    for known, told in (((), 1), ((other,), 0)):
        term = Rounds(1, 2)
        on_select(*term.person, other, term.services, FIRST)
        term.new()
        term.edit(rows(1, 2, 3), known=[*term.known, *known])
        assert len(term.new()) == told


# --- 3. 다음 달 모집 --------------------------------------------------------------


def monthly(number, month, posted, title='취업특강 "직무 이야기" 참여자 모집 안내', day=20):
    body = f"신청기간 : 2026. {month}. 2. ~ {month}. 13. 18:00\n교육일시 : 2026. {month}. {day}. 14:00~16:00\n모집대상 : 재학생\n큰사람포인트 10점"
    return notice(number, title, body, posted)


def spring(second):
    """3월 특강을 신청한 학생이 활동 이틀 전에 second 공지를 받는다."""
    services, person = MemoryServices(), (student_b(timetable=[]), snapshot_b())
    known = on_notice(monthly(1, 3, date(2026, 3, 1)), [person], services, D(2026, 3, 1, 9)).offerings
    on_select(*person, known[0], services, D(2026, 3, 2), known=known)
    for task in services.tasks.values():
        task.status = "done" if task.type == "apply" else task.status
    run = on_notice(second, [person], services, D(2026, 3, 18, 9), known=known)
    held = [e.start for k, e in services.events.items() if ":session" in k]
    return run, known + run.offerings, held, services


def test_next_month_is_a_new_round_before_this_month_is_over():
    run, known, held, services = spring(monthly(2, 4, date(2026, 3, 18)))
    assert not run.changes and held == [D(2026, 3, 20, 14)]
    assert len({o.program_key for o in latest(known)}) == 2 and latest(latest(known)) == latest(known)
    # 이번 달 공지를 다시 올리면 다음 달이 아니라 이번 달에 이어진다.
    again = read(monthly(3, 3, date(2026, 3, 19), title='[재안내] 취업특강 "직무 이야기" 참여자 모집 안내')).offerings
    assert {o.program_key: o.offering_id for o in latest(known + again)} == {known[0].program_key: "3-1", known[1].program_key: "2-1"}


@pytest.mark.parametrize("title", ['취업특강 "직무 이야기" 일정 변경 안내', '취업특강 "직무 이야기" 참여자 모집 기간 연장 안내'])
def test_titles_that_continue_the_same_activity(title):
    run, known, held, _ = spring(monthly(2, 4, date(2026, 3, 18), title=title))
    assert held == [D(2026, 4, 20, 14)] and len(latest(known)) == 1 and run.notified


def test_same_day_reposted_with_a_new_window_is_the_same_activity():
    later = notice(2, '취업특강 "직무 이야기" 참여자 모집 안내',
                   "신청기간 : 2026. 3. 18. ~ 3. 19. 18:00\n교육일시 : 2026. 3. 20. 14:00~16:00\n모집대상 : 재학생\n큰사람포인트 10점", date(2026, 3, 18))
    assert len(latest(spring(later)[1])) == 1


def test_unclear_new_date_does_not_move_the_calendar():
    unclear = notice(2, '취업특강 "직무 이야기" 안내', "교육일시 : 2026. 4. 20. 14:00~16:00\n모집대상 : 재학생\n큰사람포인트 10점", date(2026, 3, 18))
    run, known, held, services = spring(unclear)
    assert held == [D(2026, 3, 20, 14)] and run.outcome == "check_needed"
    (note,) = [services.sent[k] for k in run.notified]
    assert note.level == "now" and "3/20" in note.body and "4/20" in note.body
    assert {t.due_at for t in services.tasks.values() if t.type == "attend"} == {D(2026, 3, 20, 16)}


# --- 6, 7, 11 ------------------------------------------------------------------


def test_activity_known_only_by_its_last_day_is_followed():
    offering = activity(1, "진로 멘토링", D(2026, 3, 13), [], sessions_state="check", activity_end=date(2026, 6, 30), point_entry="student")
    term = Semester(offering)
    term.pick(offering, D(2026, 3, 2))
    assert [n.title for n in term.check(D(2026, 6, 30), D(2026, 7, 3))] == ["활동이 끝났습니다: 진로 멘토링"]
    attend = next(t for t in term.services.tasks.values() if t.type == "attend")
    assert (attend.open_at, attend.due_at) == (None, D(2026, 6, 30, 23, 59))


def test_record_under_the_earlier_name_is_linked():
    first = activity(1, "입사지원서 작성 집중교육 기초과정 4차", D(2026, 5, 15), D(2026, 5, 21, 14))
    again = activity(2, "입사지원서 작성 집중교육 기초 4차", D(2026, 5, 18), D(2026, 5, 21, 14), posted_at=date(2026, 5, 14))
    record = excel(D(2026, 6, 5), row("2026-05-21", "승인", "2026-05-28", name=first.name)).points
    known = latest([first, again])
    assert known[0].old_names == [first.name] and known[0].old_notices == ["1"]
    assert link_records([again], record) == {} and list(link_records(known, record)) == [first.program_key]
    assert latest([first, *known]) == latest(known) == known


def test_activity_keeps_its_old_name_when_the_notice_is_edited():
    term = Rounds(1, title="진로 설계 교육 모집 안내")
    old = term.known[0]
    run = term.edit(rows(1), title="진로 설계 심화 교육 모집 안내")
    assert run.offerings[0].program_key == old.program_key and run.offerings[0].old_names == [old.name]


@pytest.mark.parametrize("grade, passed", [(1, False), (2, True), (3, True)])
def test_only_the_named_grade_may_join_when_short(grade, passed):
    offering = activity(1, "특강", D(2026, 11, 10), D(2026, 11, 20, 14), eligibility=parse_eligibility("3~4학년 재학생(미달 시 2학년 신청 가능)"))
    student, snapshot = student_b(grade=grade, timetable=[]), snapshot_b()
    result = judge(student, snapshot, requirement_status(student, snapshot), offering, D(2026, 11, 2))
    assert (result.checks.eligibility != "fail") == passed


def test_choose_one_says_so():
    offering = activity(1, "직무특강", D(2026, 11, 5), [D(2026, 11, d, 14) for d in (10, 17, 24)], attendance_rule="choose_one")
    term = Semester(offering)
    term.pick(offering, D(2026, 11, 2))
    assert "직무특강 참여 (3개 중 하나)" in {t.title for t in term.services.tasks.values()}


def test_new_excel_is_asked_once_or_twice_a_semester():
    offerings = [
        activity(n, f"직무 특강 {name}", D(2026, 3, 2) + timedelta(days=9 * n), D(2026, 3, 5, 14) + timedelta(days=9 * n), posted_at=date(2026, 3, 1))
        for n, name in enumerate(("가람", "나루", "다온", "라온", "마루", "바다", "사랑", "아라", "자람", "차오"))
    ]
    term = Semester(*offerings)
    for offering in offerings:
        term.pick(offering, D(2026, 3, 1))
    asked = []
    for day in range(200):
        now = D(2026, 3, 1, 9) + timedelta(days=day)
        asked += [now for n in term.check(now, now + timedelta(hours=1)) if n.title.startswith("JUMP 엑셀")]
    # 학기 마감을 모르면 활동이 끝나고 두 달이 지났을 때 한꺼번에 확인한다.
    assert 1 <= len(asked) <= 2 and asked[0] >= D(2026, 3, 5) + timedelta(days=60)
    assert all(b - a >= timedelta(days=60) for a, b in zip(asked, asked[1:]))


def test_only_likely_activities_are_compared(monkeypatch):
    calls, same = [], pipeline._same
    monkeypatch.setattr(pipeline, "_same", lambda *args: calls.append(1) or same(*args))
    many = [
        activity(n, f"직무 특강 {n:04d}반", D(2026, 3, 1) + timedelta(days=n % 200), D(2026, 3, 5, 14) + timedelta(days=n % 200, hours=n % 5))
        for n in range(1000)
    ]
    latest(many)
    assert len(calls) < 10 * len(many)
