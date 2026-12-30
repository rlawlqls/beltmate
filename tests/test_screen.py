"""화면 자료, 버튼, 질문, 기억. 학생과 활동은 모두 가상이다."""

from datetime import datetime
from pathlib import Path

import pytest

from agent.ask import answer
from agent.contracts import EventEntry, JumpSnapshot, Preference
from agent.jump_excel import Excel, build_snapshot
from agent.remember import known, remember
from agent.screen import josa
from agent.session import Session, save_excel
from agent.tools import MemoryServices

from .helpers import blue_xlsx, points_xlsx, student_b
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


def test_points_i_marked_as_received_are_not_called_waiting():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(offering)
    s.act("select", offering.offering_id)
    s.now = D(2026, 9, 12, 20)
    score = lambda view: next((m.left, m.waiting, m.marked) for m in view.meters if m.key == "elective")
    left, waiting, marked = score(s.act("attended", offering.offering_id).screen)
    assert left == 180 and waiting > 0 and not marked
    view = s.act("approved", offering.offering_id).screen
    assert score(view) == (180, 0, waiting)  # 엑셀로 확인하기 전이라 남은 점수는 그대로다.
    for question in ("뭐가 남았어?", "승인 대기 중인 점수"):
        said = " ".join(answer(question, view).lines)
        assert "들어왔다고 표시하신 점수" in said and "기다리는 점수가" not in said


def test_finished_things_are_not_upcoming():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(offering, events=[EventEntry(start=D(2026, 9, 12, 19), end=D(2026, 9, 12, 21), label="저녁 약속")])
    s.act("select", offering.offering_id)
    s.now = D(2026, 9, 12, 20)
    assert {e.title: e.past for e in s.screen().entries if e.day.day == 12} == {"데이터 교육": True, "저녁 약속": False}
    assert [i.title for i in s.ask("다가오는 일정").answer.items] == ["저녁 약속"]


def test_count_of_other_notices_matches_the_list():
    late = activity(2, "회계 교육", D(2026, 8, 25, 18), D(2026, 8, 30, 10))
    s = session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)), late)
    s.checked = 5  # 활동이 없는 안내 공지 3개까지 확인했다.
    view = s.screen()
    assert view.others_count == len(view.cards[1:]) + len(view.others) == 1 and view.plain_count == 3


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
    save_excel(tmp_path, [Excel(b"a", NOW), Excel(b"b", NOW)])
    assert len(save_excel(tmp_path, [Excel(b"c", NOW)])) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["jump-1.xlsx", "내 파일.xlsx"]


def test_excels_can_come_one_by_one(tmp_path):
    """이수현황을 올린 뒤 승인내역만 올려도 앞의 것이 지워지지 않는다."""
    kept = []
    s = session(keep=lambda student, files: kept.append(files))
    first = s.load_excel([blue_xlsx(elective_short="50점")])
    assert "포인트 승인내역 엑셀도" in first.lines[-1]
    s.now = D(2026, 9, 3, 9)
    second = s.load_excel([points_xlsx([("교육이수", "직무역량 심화교육", "데이터 교육", "2026-08-01", 30, "승인", "2026-08-10")])])
    meters = {m.key: m for m in second.screen.meters}
    assert meters["required"].left == 0 and meters["elective"].left == 50 and second.screen.points_loaded
    assert len(kept[-1]) == 2 and "엑셀도 올려" not in " ".join(second.lines)
    assert s.snapshot.synced_at == s.now  # 점수는 승인내역이 언제 자료인지를 따른다.
    s.load_excel([blue_xlsx(elective_short="20점")])  # 같은 종류는 새것으로 바꾼다.
    assert len(kept[-1]) == 2 and next(m for m in s.screen().meters if m.key == "elective").left == 20
    paths = save_excel(tmp_path, kept[-1])
    assert len({Path(p).stat().st_mtime for p in paths}) == 1


def test_saved_excel_remembers_when_it_was_uploaded(tmp_path):
    paths = save_excel(tmp_path, [Excel(b"a", NOW), Excel(b"b", D(2026, 9, 20))])
    assert [D.fromtimestamp(Path(p).stat().st_mtime) for p in paths] == [NOW, D(2026, 9, 20)]


# --- 고른 뒤 --------------------------------------------------------------------


def two_in_one():
    """한 공지에 이름이 다른 활동 두 개."""
    one = activity(1, "취업실전1(입사지원서)", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    two = activity(2, "취업실전2(NCS)", D(2026, 9, 5, 18), D(2026, 9, 14, 10))
    return one, two.model_copy(update={"notice_id": one.notice_id})


def test_other_activities_of_the_same_notice_stay():
    one, two = two_in_one()
    s = session(one, two)
    view = s.act("select", one.offering_id).screen
    assert [r.offering_id for c in view.cards for r in c.rows] == [two.offering_id] and "이미 고르셨어요" in view.cards[0].notes[-1]
    assert "지금 필요해요" in view.headline and view.others_count == 0
    gone = s.act("dismiss", two.offering_id).screen  # 남은 것만 알리지 않는다.
    assert not gone.cards and gone.others[0].dismissed and [g.name for g in gone.going] == [one.name] and one.program_key not in s.student.dismissed
    assert s.act("restore", two.offering_id).screen.cards


def test_other_rounds_of_the_same_activity_go_away():
    s = session(*rounds())
    view = s.act("select", rounds()[0].offering_id).screen
    assert not view.cards and not view.others and view.others_count == 0


def test_new_schedule_over_a_picked_activity_is_told():
    one = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(one)
    s.act("select", one.offering_id)
    assert "겹쳐요" not in " ".join(s.add_event({"start": "2026-09-13T10:00", "end": "2026-09-13T11:00", "label": "산책"}).lines)
    told = s.ask("9월 12일 11시~12시 결혼식")
    assert "고르신 '데이터 교육' 활동이 9/12(토) '결혼식'과 시간이 겹쳐요." in told.answer.lines[-1]
    assert told.screen.going[0].note and "겹쳐요" in s.ask("데이터 교육 언제야?").answer.lines[-1]
    # 이미 알린 겹침을 다른 일정을 넣을 때마다 되풀이하지 않는다.
    assert "겹쳐요" not in " ".join(s.add_event({"start": "2026-09-13T12:00", "end": "2026-09-13T13:00", "label": "점심"}).lines)
    assert "겹쳐요" in " ".join(session_with(one).add_event({"start": "2026-09-12T10:00", "end": "2026-09-12T11:00", "label": "치과"}).lines)


def session_with(offering):
    s = session(offering)
    s.act("select", offering.offering_id)
    return s


# --- 대화로 하는 일 ---------------------------------------------------------------


def test_saying_what_i_did_offers_the_button():
    one = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    before = session(one).ask("데이터 교육 신청했어").answer
    assert "아직 고르지 않으셨어요" in before.lines[0] and before.buttons[0].kind == "card"
    s = session_with(one)
    said = s.ask("데이터 교육 신청했어").answer
    assert said.buttons[0].kind == "act" and s.screen().going[0].stage == "chosen"  # 누르기 전에는 바꾸지 않는다.
    s.act(*said.buttons[0].value.split(":", 1))
    assert s.screen().going[0].stage == "applied"
    assert "뺄까요" in s.ask("데이터 교육 못 가").answer.lines[0]
    assert "표시할까요" not in " ".join(s.ask("데이터 교육 신청했어?").answer.lines)


@pytest.mark.parametrize(("text", "word", "first"), [
    ("9월 8일 회식", "몇 시부터", "9월 8일 9시~12시 회식"), ("9월 8일 오후에 알바 있어", "몇 시부터", "9월 8일 13시~18시 알바"), ("내일 시험 있어요", "몇 시부터", "9월 2일 9시~12시 시험"),
    ("9월 8일 3시 치과", "몇 시간쯤", "9월 8일 15시~16시 치과"), ("매주 목요일 스터디", "매주 목요일", "매주 목요일 9시~12시 스터디"),
])
def test_schedule_without_time_is_asked_back(text, word, first):
    s = session()
    said = s.ask(text).answer
    assert word in said.lines[0] and said.buttons[0].value == first and s.student.events == BUSY
    kept = s.ask(first).answer
    assert "기억" in kept.lines[0]


@pytest.mark.parametrize("text", ["9월 8일 비 와", "오늘 날씨 좋다", "내일 마감", "9월 8일에 뭐 있어?", "오늘 점심 뭐 먹지?", "9월 8일 데이터 교육"])
def test_other_words_with_a_date_are_not_a_schedule(text):
    assert "몇 시" not in " ".join(session().ask(text).answer.lines)


def test_schedule_is_deleted_by_words():
    s = session()
    s.ask("9월 8일 9시~12시 치과")
    s.ask("9월 8일 15시~16시 회의")
    many = s.ask("9월 8일 일정 취소해줘").answer
    assert len(many.buttons) == 2 and len(s.student.events) == 3
    assert "지웠어요" in s.ask(many.buttons[1].value).answer.lines[0] and [e.label for e in s.student.events] == ["치과", "치과"]
    s.ask("방금 거 취소")
    assert len(s.student.events) == 3
    assert "찾지 못했어요" in s.ask("9월 8일 면접 취소해줘").answer.lines[0] and len(s.student.events) == 3  # 엉뚱한 일정을 지우지 않는다.
    s.ask("매주 화요일 13시~17시 아르바이트")
    quit_ = s.ask("알바 그만뒀어").answer
    assert s.student.timetable and "지울까요" in quit_.lines[0]
    s.ask(quit_.buttons[0].value)
    assert not s.student.timetable


def test_nothing_to_take_back():
    assert session().ask("방금 거 취소").answer.lines[0] == "되돌릴 것이 없어요."


@pytest.mark.parametrize(("text", "word"), [
    ("토익 점수 있으면 인정돼?", "외국어수준 4등급"), ("독서감상문 몇 권 써야 돼?", "누적 9권"), ("엑셀 어디서 받아?", "내보내기"), ("포인트 언제 들어와?", "2주"), ("포인트가 안 들어왔어", "2주"),
    ("벨로야 안녕", "물어보세요"), ("너 누구야?", "벨로예요"), ("오늘 며칠이야?", "9월 1일 화요일"), ("반려된 거 있어?", "승인내역"), ("휴학생도 신청할 수 있어?", "활동마다"),
    ("신청 취소는 어떻게 해?", "신청하신 곳"), ("데이터 교육 몇 점이야?", "30점"), ("데이터 교육 어디서 해?", "장소"), ("9월 12일에 뭐 있어?", "일정이 없어요"), ("다음 주에 갈 수 있는 거 있어?", "참여할 수 있는"),
    ("포인트 언제 신청해?", "마친 뒤"), ("온라인으로 할 수 있는 거 있어?", "온라인"),
])
def test_more_questions_are_understood(text, word):
    s = session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)))
    said = s.ask(text).answer
    assert said.known and word in " ".join(said.lines)


def test_rejected_points_are_listed():
    s = session(keep=lambda *_: None)
    s.load_excel([points_xlsx([("교육이수", "직무역량 심화교육", "데이터 교육", "2026-08-01", 30, "반려", "2026-08-10")])])
    assert s.ask("반려된 거 있어?").answer.items[0].title == "데이터 교육"


def test_days_to_go_are_not_deadlines():
    s = session(activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10)))
    said = s.ask("다음 주에 갈 수 있는 거 있어?").answer
    assert [i.title for i in said.items] == ["데이터 교육"] and not s.ask("이번 주에 갈 수 있는 거 있어?").answer.items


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


@pytest.mark.parametrize("text", ["오늘 점심 뭐 먹지?", "오늘 뭐 해 먹지", "내일 날씨 어때?", "이번 주 로또 번호"])
def test_a_day_alone_does_not_make_it_a_deadline_question(text):
    said = answer(text, session().screen())
    assert not said.known and "마감되는" not in " ".join(said.lines)


@pytest.mark.parametrize("text", ["이번 주 마감", "오늘 뭐 해야 해?", "이번 주 뭐 있어?", "내일 할 일", "이번 주는?", "급한 거 있어?", "다음 주 신청할 거"])
def test_deadline_questions_are_still_understood(text):
    assert "마감되는" in " ".join(answer(text, session().screen()).lines)


def test_picked_activity_is_named_with_the_right_particle():
    offering = activity(1, "면접 교육 3차", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    s = session(offering)
    s.act("select", offering.offering_id)
    assert s.ask("면접 언제야?").answer.lines[0] == "'면접 교육 3차'는 이미 고르신 활동이에요."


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
