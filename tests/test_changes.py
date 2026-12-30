from datetime import date, datetime, time, timedelta

import pytest

from agent.changes import compare_offerings, say_sessions
from agent.contracts import Eligibility, EventEntry, Extracted, Notice, PointRecord, RequiredDocument, Session
from agent.extract import cancellation, extract
from agent.runner import check_deadlines, on_change, on_notice, on_select, on_sync
from agent.tools import MemoryServices

from .helpers import NOW, notices, snapshot_a, snapshot_b, student_a, student_b

NOTICES = notices()
COURSES = extract(NOTICES["221621"]).offerings
THIRD = COURSES[2]
B = (student_b(), snapshot_b())


def at(*when, state="stated", note=""):
    return Extracted[datetime](value=datetime(*when), state=state, note=note)


def kinds(before, **changes):
    return [f.kind for f in compare_offerings(before, before.model_copy(update=changes)).fields]


def chosen(offering=THIRD, person=B, applied=False):
    """활동을 고른 학생이 있는 상태."""
    services = MemoryServices()
    on_select(*person, offering, services, NOW)
    if applied:
        task(services, "apply").status = "done"
    return services


def task(services, kind):
    return next(t for t in services.tasks.values() if t.type == kind)


def edit(old, new, notice="221621"):
    source = NOTICES[notice]
    assert old in source.body_text
    return source.model_copy(update={"body_text": source.body_text.replace(old, new)})


def change(notice, services, person=B, before=COURSES, now=NOW):
    run = on_change(notice, before, [person], services, now)
    return run, [services.sent[k] for k in run.notified]


# --- 무엇이 바뀌었나 -----------------------------------------------------------


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({}, []),
        ({"warnings": ["다른 문구"], "apply_method": "전화", "source_url": "x"}, []),
        ({"apply_close_at": at(2027, 1, 3, 15)}, ["deadline_earlier"]),
        ({"apply_close_at": at(2027, 1, 5, 15)}, ["deadline_later"]),
        ({"apply_close_at": at(2027, 1, 8, 15, state="check", note="마감일이 여러 개입니다.")}, ["deadline_unsure"]),
        ({"apply_close_at": Extracted[datetime]()}, []),  # 못 찾은 것은 바뀐 것이 아니다.
        ({"apply_open_at": at(2027, 1, 2, 10)}, ["opens"]),
        ({"sessions": THIRD.sessions[:4]}, ["sessions"]),
        ({"sessions": [Session(date=s.date) for s in THIRD.sessions]}, []),  # 시각을 못 읽었을 뿐이다.
        ({"sessions_state": "check"}, ["sessions_unsure"]),
        ({"sessions": [], "sessions_state": "missing"}, []),
        ({"documents": [RequiredDocument(name="신청서")]}, ["documents_added"]),
        ({"claimed_points": Extracted[float](value=10, state="stated")}, ["points"]),
        ({"eligibility": Eligibility(found=True, grades=[4], quote="4학년")}, ["eligibility"]),
        ({"closed": True}, ["closed"]),
        ({"cancelled": True, "apply_close_at": at(2027, 1, 3, 15)}, ["cancelled"]),
    ],
)
def test_only_real_changes_are_found(changes, expected):
    assert kinds(THIRD, **changes) == expected


def test_same_document_under_another_name_is_not_new():
    before = THIRD.model_copy(update={"documents": [RequiredDocument(name="신청서")]})
    assert kinds(before, documents=[RequiredDocument(name="참가 신청서")]) == []


def test_sessions_are_said_briefly():
    day = lambda d, h: Session(date=date(2027, 1, d), start=time(h), end=time(h + 2))
    assert say_sessions([day(7, 13), day(6, 13), day(8, 9)]) == "1/6, 1/7 13:00~15:00 / 1/8 09:00~11:00"


@pytest.mark.parametrize("title, text, found", [
    ("[행복드림] 집단상담 취소 안내", "", True),
    ("(취소) 자기성장 집단상담", "", True),
    ("집단상담 [취소]", "", True),
    ("집단상담 안내", "강사 사정으로 이번 프로그램은 취소되었습니다.", True),
    ("집단상담 안내", "취업실전2 과목은 폐강되었습니다.", True),
    ("수강신청 취소 안내", "", False),
    ("안내", "프로그램 신청을 취소합니다", False),
    ("안내", "교육 수강 취소 불가, 신중히 신청 바람", False),
    ("안내", "과정 정원이 30명 이내일 경우 폐강됨", False),
    ("안내", "과정 합격을 취소한다.", False),
])
def test_cancellation_is_not_confused_with_warnings(title, text, found):
    assert bool(cancellation(title, text)) == found


# --- 고른 학생 ---------------------------------------------------------------


def test_deadline_change_updates_one_task_and_tells_once():
    services = chosen()
    notice = edit("1. 4.(월) 15:00", "1. 3.(일) 15:00")
    run, (note,) = change(notice, services)
    assert run.task_keys == [task(services, "apply").task_key] and len(services.tasks) == 3
    assert task(services, "apply").due_at == datetime(2027, 1, 3, 15)
    assert services.events[f"na:{THIRD.program_key}:deadline"].end == datetime(2027, 1, 3, 15)
    assert note.level == "now" and "1월 4일(월) 15:00에서 1월 3일(일) 15:00로 당겨졌습니다" in note.body
    again, sent = change(notice, services)
    assert not sent and not again.task_keys and len(services.sent) == 1


def test_wording_change_is_silent():
    services = chosen()
    run, sent = change(edit("신중히 신청 바람", "신중하게 신청 바랍니다"), services)
    assert (run.outcome, run.changes, run.task_keys, sent) == ("no_change", [], [], [])


def test_deadline_does_not_matter_after_applying():
    services = chosen(applied=True)
    _, sent = change(edit("1. 4.(월) 15:00", "1. 5.(화) 15:00"), services)
    assert not sent and task(services, "apply").status == "done"


def test_new_time_moves_the_calendar_and_warns_about_a_clash():
    busy = EventEntry(start="2027-01-08T13:00", end="2027-01-08T15:00", label="아르바이트")
    services = chosen(applied=True)
    notice = edit("7, 8, 9교시\n(15:00-18:00)", "5, 6, 7교시\n(13:00-16:00)")
    _, (note,) = change(notice, services, person=(student_b(events=[busy]), snapshot_b()))
    sessions = [e for k, e in services.events.items() if ":session:" in k]
    assert len(sessions) == 5 and {e.start.hour for e in sessions} == {13}
    assert note.level == "now" and "내 일정과 겹칩니다: 1/8(금) 아르바이트" in note.body


def test_fewer_sessions_leave_no_old_events():
    person, services = (student_a(), snapshot_a()), MemoryServices()
    # 저장된 활동은 7회였고, 공지에는 이제 6회만 있다.
    offering = extract(NOTICES["221572"]).offerings[0]
    extra = Session(date=date(2027, 2, 2), start=time(14), end=time(16))
    before = offering.model_copy(update={"sessions": [*offering.sessions, extra]})
    on_select(*person, before, services, NOW)
    assert len(services.events) == 8
    change(NOTICES["221572"], services, person, [before])
    assert sorted(k.rsplit(":", 1)[1] for k in services.events) == ["1", "2", "3", "4", "5", "6", "deadline"]


def test_added_document_becomes_a_task():
    services = chosen()
    notice = edit("● 기타사항", "● 제출서류: 개인정보 동의서\n● 기타사항")
    _, sent = change(notice, services)
    assert task(services, "prepare_doc").due_at == datetime(2027, 1, 4, 15)
    assert sent[0].level == "now" and "동의서" in sent[0].body


def test_cancelled_activity_closes_tasks_and_events():
    services = chosen(applied=True)
    notice = edit("● 기타사항", "● 취업실전3 과목은 폐강되었습니다.\n● 기타사항")
    run, (note,) = change(notice, services)
    assert [o.cancelled for o in run.offerings] == [False, False, True]
    assert note.title.startswith("활동 취소") and note.level == "now"
    assert {t.type: t.status for t in services.tasks.values()} == {"apply": "done", "attend": "cancelled", "check_point": "cancelled"}
    assert not services.events
    # 취소된 활동의 포인트를 나중에 묻지 않는다.
    _, later = on_sync(*B, None, run.offerings, services, datetime(2027, 3, 1))
    assert not [t for t in services.tasks.values() if t.type in ("ask_office", "request_point")]


def test_notice_replaced_by_a_cancellation():
    person = (student_a(), snapshot_a())
    before = extract(NOTICES["221572"]).offerings
    notice = NOTICES["221572"].model_copy(update={"title": "[행복드림] 자기성장 집단상담 취소 안내", "body_text": "양해 바랍니다."})
    services = chosen(before[0], person)
    run, (note,) = change(notice, services, person, before)
    assert run.offerings[0].program_key == before[0].program_key and note.title.startswith("활동 취소")


def test_vanished_activity_is_not_assumed_cancelled():
    services = chosen()
    notice = NOTICES["221621"].model_copy(update={"title": "도서관 안내", "body_text": "방학 중 9시에 엽니다."})
    run, sent = change(notice, services)
    assert run.outcome == "check_needed" and "찾지 못한 활동" in run.summary
    assert [n.title.split(":")[0] for n in sent] == ["공지에서 찾을 수 없음"]
    assert {t.status for t in services.tasks.values()} == {"todo"}


def test_two_deadlines_ask_the_student_to_check():
    services = chosen()
    _, (note,) = change(edit("● 성적평가", "● 수강 신청 기간 : ~ 2027. 1. 8.(금)\n● 성적평가"), services)
    assert note.level == "now" and "원문을 확인해 주세요" in note.body
    assert task(services, "apply").due_at == datetime(2027, 1, 4, 15)


# --- 고르지 않은 학생 -----------------------------------------------------------


def test_recommended_student_hears_only_what_needs_action():
    earlier, later = edit("1. 4.(월) 15:00", "1. 3.(일) 15:00"), edit("1. 4.(월) 15:00", "1. 5.(화) 15:00")
    assert change(earlier, MemoryServices())[1][0].level == "now"
    assert not change(later, MemoryServices())[1]
    _, (note,) = change(edit("3, 4학년 학부생", "4학년 학부생"), MemoryServices())
    assert "신청 대상이 아닙니다" in note.body
    assert not change(earlier, MemoryServices(), person=(student_a(), snapshot_a()))[1]


def test_dismissed_activity_stays_quiet():
    services = chosen()
    for t in services.tasks.values():
        t.status = "cancelled"
    _, sent = change(edit("1. 4.(월) 15:00", "1. 3.(일) 15:00"), services)
    assert not [n for n in sent if "취업실전3" in n.body]


def test_extension_posted_as_a_new_notice():
    text = "신청기간: ~ 2026. 12. {}\n신청대상: 재학생\n활동일시: 2027. 1. 12.(화) 14:00~16:00\n참여자 큰사람포인트 20점"
    make = lambda i, day, posted: Notice(notice_id=i, url=i, title="[행복드림] 마음건강 집단상담 신청 안내", department="행복드림센터", posted_at=posted, body_text=text.format(day))
    first, second = make("100", "24.(목)", "2026-12-20"), make("200", "31.(목)", "2026-12-29")
    picked, unpicked = (student_a(), snapshot_a()), (student_a(student_id="gb"), snapshot_a())
    services = MemoryServices()
    early = datetime(2026, 12, 21, 9)
    known = on_notice(first, [picked, unpicked], services, early).offerings
    assert len(services.sent) == 2
    on_select(*picked, known[0], services, early)
    run = on_notice(second, [picked, unpicked], services, NOW, known=known)
    sent = {services.sent[k].student_id: services.sent[k] for k in run.notified}
    assert "늦춰졌습니다" in sent["ga"].body and sent["ga"].level == "now"
    assert sent["gb"].title.startswith("추천 활동")  # 놓쳤던 활동이 다시 열렸다.
    assert task(services, "apply").due_at == datetime(2026, 12, 31, 23, 59) and len(services.tasks) == 3
    assert not on_notice(second, [picked, unpicked], services, NOW, known=[*known, *run.offerings]).notified


def test_cancellation_posted_as_a_new_notice():
    person = (student_a(), snapshot_a())
    old = NOTICES["221572"].model_copy(update={"title": "[행복드림] 자기성장 집단상담 신청 안내"})
    services = MemoryServices()
    known = on_notice(old, [person], services, NOW).offerings
    on_select(*person, known[0], services, NOW)
    notice = Notice(notice_id="221700", url="new", title="[행복드림] 자기성장 집단상담 취소 안내", department=old.department, posted_at="2026-12-30", body_text="양해 바랍니다.")
    run = on_notice(notice, [person], services, NOW, known=known)
    assert run.offerings[0].cancelled and run.offerings[0].offering_id == "221700-1"
    assert services.sent[run.notified[0]].title.startswith("활동 취소") and not services.events


def test_older_notice_read_late_changes_nothing():
    known = extract(NOTICES["221621"]).offerings
    run = on_notice(NOTICES["221366"], [B], MemoryServices(), NOW, known=known)
    assert run.outcome == "no_change" and not run.notified


# --- 마감과 JUMP ---------------------------------------------------------------


def test_deadline_reminder_is_sent_once():
    services = chosen()
    first = check_deadlines([B], COURSES, services, NOW)
    # 마감은 5일 남았지만 선착순 신청이 내일 열린다.
    assert sorted(services.sent[k].title for k in first.notified) == ["신청 시작: 취업실전3(면접) 신청", "추천 활동: 취업실전1(입사지원서) 외 1개"]
    near = datetime(2027, 1, 3, 9)
    run = check_deadlines([B], COURSES, services, near)
    titles = sorted(services.sent[k].title for k in run.notified)
    assert titles == ["마감 임박: 취업실전3(면접) 신청", "추천 활동: 취업실전1(입사지원서) 외 1개"]
    assert not check_deadlines([B], COURSES, services, near + timedelta(hours=1)).notified
    task(services, "apply").status = "done"
    assert not check_deadlines([B], [THIRD], services, near, lead=timedelta(hours=72)).notified


def test_urgent_recommendation_is_not_repeated_by_the_reminder():
    services, person = MemoryServices(), (student_a(), snapshot_a())
    offerings = on_notice(NOTICES["221572"], [person], services, NOW).offerings
    assert len(services.sent) == 1
    assert not check_deadlines([person], offerings, services, NOW + timedelta(hours=1)).notified


def test_rejection_is_told_at_once_and_approval_in_the_digest():
    record = lambda i, status, **more: PointRecord(point_id=i, category="교육이수", program_name=f"특강 {i}", points=10, status=status, **more)
    before = snapshot_b().model_copy(update={"points": [record("1", "submitted"), record("2", "submitted")]})
    after = before.model_copy(update={"points": [record("1", "approved"), record("2", "rejected", reject_reason="증빙 미첨부")]})
    services = MemoryServices()
    result, run = on_sync(student_b(), after, before, [], services, NOW)
    notes = {n.level: n for n in services.sent.values()}
    assert "특강 2" in notes["now"].title and "증빙" in notes["now"].body and "특강 1 승인" in notes["digest"].body
    assert len(result.changes) == 2 and len(run.notified) == 2
    assert not on_sync(student_b(), after, before, [], services, NOW)[1].notified
