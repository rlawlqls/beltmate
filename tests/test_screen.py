"""화면 자료, 버튼, 질문, 기억. 학생과 활동은 모두 가상이다."""

from datetime import datetime

import pytest

from agent.ask import answer
from agent.contracts import EventEntry, JumpSnapshot, Preference
from agent.jump_excel import build_snapshot
from agent.remember import known, remember
from agent.screen import josa
from agent.session import Session, save_excel
from agent.tools import MemoryServices

from .helpers import blue_xlsx, student_b
from .test_semester_flow import activity

D = datetime
NOW = D(2026, 9, 1, 9)  # 화요일
BUSY = [EventEntry(start=D(2026, 9, 30, 9), end=D(2026, 9, 30, 10), label="치과")]


def session(*offerings, now=NOW, keep=None, **changes):
    student = student_b(**{"events": BUSY, **changes})
    return Session("학생 나", student, build_snapshot([blue_xlsx()], now, "YELLOW"), list(offerings), MemoryServices(), now, len(offerings), keep)


def rounds():
    """같은 활동의 두 회차. 토요일과 다음 월요일에 열린다."""
    one = activity(1, "면접 교육(1차)", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    two = activity(2, "면접 교육(2차)", D(2026, 9, 5, 18), D(2026, 9, 14, 10))
    return one, two.model_copy(update={"notice_id": one.notice_id})


# --- 화면 자료 ------------------------------------------------------------------


def test_screen_shows_only_what_was_decided():
    view = session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))).screen()
    assert view.belt == "BLUE" and view.belt_headline == "BLUE까지 선택 180점 남았어요" and not view.complete
    assert [(m.key, m.left, m.waiting) for m in view.meters][1] == ("elective", 180, 0)
    assert [c.name for c in view.cards] == ["데이터 교육"] and view.cards[0].days_left == 4
    assert view.cards[0].rows[0].button == "할게요"
    assert [(e.kind, e.day.day) for e in view.entries if e.day.day != 30] == [("deadline", 5)]


def test_dates_are_drawn_against_my_schedule():
    clash = [EventEntry(start=D(2026, 9, 12, 9), end=D(2026, 9, 12, 12), label="아르바이트")]
    card = session(*rounds(), events=clash).screen().cards[0]
    first, second = card.rows
    assert first.state == "clash" and first.short == "아르바이트와 겹침" and first.busy[0].end == 12
    assert second.offering_id == card.pick and second.mine.start == 10 and card.same


def test_all_dates_taken_is_said_plainly():
    clash = [EventEntry(start=D(2026, 9, 12, 9), end=D(2026, 9, 12, 12), label="아르바이트")]
    view = session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)), events=clash).screen()
    assert not view.cards and "겹쳐요" in view.others[0].hint and "일정과 겹침 1개" in view.others_text


@pytest.mark.parametrize(("word", "particle", "said"), [
    ("아르바이트", "와", "아르바이트와"), ("수업", "와", "수업과"), ("3차", "으로", "3차로"), ("1월 9일", "으로", "1월 9일로"), ("9/12(토)", "이", "9/12(토)가"),
])
def test_particles(word, particle, said):
    assert josa(word, particle) == said


# --- 버튼과 일정 ----------------------------------------------------------------


def test_pressing_through_an_activity():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(offering)
    first = s.act("select", offering.offering_id)
    assert first.sheet and "아직" in first.lines[0] and not first.screen.cards and first.screen.going
    s.act("applied", offering.offering_id)
    s.now = D(2026, 9, 12, 20)
    done = s.act("attended", offering.offering_id)
    elective = next(m for m in done.screen.meters if m.key == "elective")
    assert elective.left == 180 and elective.waiting > 0  # 승인 전 점수는 더하지 않는다.


def test_dismissed_activity_stays_quiet_until_restored():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(offering)
    gone = s.act("dismiss", offering.offering_id).screen
    assert not gone.cards and gone.others[0].dismissed and "관심 없음 1개" in gone.others_text
    assert not [x for x in gone.plan.steps if x.when == "now"]
    assert s.act("restore", offering.offering_id).screen.cards


def test_unknown_button_and_activity_are_refused():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    for action, target in [("select", "없는 활동"), ("delete", offering.offering_id)]:
        with pytest.raises(ValueError):
            session(offering).act(action, target)


def test_schedule_can_be_added_removed_and_undone():
    s = session(events=[])
    s.add_event({"start": "2026-09-12T09:00", "end": "2026-09-12T12:00", "label": " 동아리 "})
    assert s.student.events[0].label == "동아리"
    assert not s.drop_event(number=0).screen.student.events
    assert s.forget().screen.student.events
    for bad in ({"start": "내일", "end": "모레"}, {"start": "2026-09-12T12:00", "end": "2026-09-12T09:00"}):
        with pytest.raises(ValueError):
            s.add_event(bad)
    with pytest.raises(ValueError):
        s.drop_event(number=5)


def test_edit_keeps_out_other_fields():
    s = session()
    s.edit({"grade": 4, "student_id": "다른 사람", "dismissed": ["x"]})
    assert s.student.grade == 4 and s.student.student_id == student_b().student_id and not s.student.dismissed
    for bad in ({"grade": 99}, {"target_belt": "YELLOW"}, {"grade": "글자"}):
        with pytest.raises(ValueError):
            s.edit(bad)


def test_avoided_day_is_not_recommended_for_another_activity():
    """피하고 싶은 요일은 다른 활동을 함께 듣는 이점보다 먼저다."""
    first, second = rounds()  # 토요일, 월요일
    other = activity(3, "회계 교육", D(2026, 9, 6, 18), D(2026, 9, 14, 11))  # 월요일 회차와 겹친다.
    assert session(first, second, other).screen().cards[0].pick == first.offering_id
    view = session(first, second, other, preference=Preference(avoid_days=["SAT"])).screen()
    picks = {c.name: c.pick for c in view.cards}
    assert second.offering_id in picks.values() and first.offering_id not in picks.values()


# --- 엑셀 ----------------------------------------------------------------------


def test_new_excel_replaces_the_old_one(tmp_path):
    kept = []
    s = session(keep=lambda student, files: kept.append(files))
    reply = s.load_excel([blue_xlsx(elective_short="50점")])
    assert next(m for m in reply.screen.meters if m.key == "elective").left == 50 and kept[-1]
    with pytest.raises(ValueError):
        s.load_excel([b"not an excel"])
    assert next(m for m in s.screen().meters if m.key == "elective").left == 50
    with pytest.raises(ValueError):
        session().load_excel([blue_xlsx()])  # 가상 학생


def test_saving_excel_touches_only_its_own_files(tmp_path):
    (tmp_path / "내 파일.xlsx").write_bytes(b"1")
    save_excel(tmp_path, [b"a", b"b"])
    assert len(save_excel(tmp_path, [b"c"])) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["jump-1.xlsx", "내 파일.xlsx"]


# --- 기억 ----------------------------------------------------------------------


@pytest.mark.parametrize(("text", "start", "end"), [
    ("9월 8일 9시~12시 치과", D(2026, 9, 8, 9), D(2026, 9, 8, 12)),
    ("내일 오후 2시부터 4시까지 회의", D(2026, 9, 2, 14), D(2026, 9, 2, 16)),
])
def test_remembers_an_appointment(text, start, end):
    event = remember(text, student_b(events=[]), NOW).student.events[0]
    assert (event.start, event.end) == (start, end)


def test_remembers_weekly_work_and_taste():
    student = remember("매주 월요일 13시~17시 알바해", student_b(timetable=[]), NOW).student
    assert (student.timetable[0].day, student.timetable[0].label) == ("MON", "알바")
    student = remember("금요일은 피하고 싶어", student, NOW).student
    student = remember("오후가 좋아", student, NOW).student
    assert student.preference.avoid_days == ["FRI"] and student.preference.like_time == "afternoon"
    assert remember("RED 벨트가 목표야", student, NOW).student.target_belt == "RED"
    assert any("금" in line for line in known(student))


@pytest.mark.parametrize("text", ["뭐가 남았어?", "이번 주 마감", "면접 교육 언제야?", "금요일에 하는 활동 있어?", "RED 필수 뭐야?"])
def test_questions_are_not_remembered(text):
    assert remember(text, student_b(), NOW) is None


def test_memory_can_be_undone():
    s = session()
    before = s.student
    reply = s.ask("금요일은 피하고 싶어")
    assert reply.answer.buttons[0].value == "memory" and s.student != before
    s.forget()
    assert s.student == before
    with pytest.raises(ValueError):
        s.forget()


# --- 질문 ----------------------------------------------------------------------


@pytest.mark.parametrize(("text", "word"), [
    ("뭐가 남았어?", "180점"), ("이번 주 마감 뭐 있어", "데이터 교육"), ("데이터 교육 언제야?", "9월 5일"), ("뭐부터 하면 돼?", "데이터 교육"),
    ("벨트 신청해도 돼?", "아직"), ("다가오는 일정", "치과"),
])
def test_answers_from_the_screen(text, word):
    said = answer(text, session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))).screen())
    assert said.known and word in " ".join([*said.lines, *(f"{i.title} {i.text}" for i in said.items)])


@pytest.mark.parametrize("text", ["오늘 학식 뭐야?", "축제 언제 해?", "주식 뭐 살까"])
def test_says_so_when_it_does_not_know(text):
    said = answer(text, session().screen())
    assert not said.known or not said.items


def test_empty_belt_is_not_called_complete():
    s = session()
    s.snapshot = JumpSnapshot(synced_at=NOW, origin="manual", current_belt="YELLOW")
    view = s.screen()
    assert "엑셀이 없어서" in " ".join(answer("뭐가 남았어?", view).lines)
    assert not view.complete and "신청하셔도" not in " ".join(answer("벨트 신청해도 돼?", view).lines)
