from datetime import date, datetime, time

import pytest

from agent.assistant import briefing, tell
from agent.contracts import EventEntry, Preference, Session
from agent.extract import extract
from agent.match import match

from .helpers import NOW, notices, record, rounds_notice, snapshot_a, snapshot_b, student_a, student_b

WORK = EventEntry(start=datetime(2027, 1, 7, 13), end=datetime(2027, 1, 7, 17), label="아르바이트")


def red(**changes):
    """RED를 채우는 학생. 이수현황이 없으므로 면접 심화교육이 필수로 남아 있다."""
    return student_b(current_belt="BLUE", target_belt="RED", **changes)


def say(student, item=None, snapshot=None, now=NOW, chosen=()):
    return tell(student, snapshot or (snapshot_a() if student.student_id == "ga" else snapshot_b()), extract(item or rounds_notice()).offerings, now, chosen)[0]


# --- 회차 고르기 -----------------------------------------------------------------


def test_compares_rounds_with_my_schedule():
    said = say(red(events=[WORK]))
    assert said.label == "필수" and not said.quiet and said.name == "면접 심화교육"
    assert [(o.label, o.state) for o in said.options] == [("1차", "clash"), ("2차", "good"), ("3차", "good")]
    assert said.pick == said.options[1].offering_id and "2차 어떠세요? 시간이 되는 회차 중 가장 빨라요." in said.text
    assert "'아르바이트' 일정과 겹쳐요." in said.text and "신청은 1월 5일(화) 17:00까지예요." in said.text
    assert [b.label for b in said.buttons] == ["2차로 할게요", "3차로 할게요", "관심 없어요", "공지 보기"]


def test_never_picks_a_round_without_my_schedule():
    said = say(red())
    assert said.pick is None and "시간표를 알려 주시면" in said.text and "비어 있는" not in said.text


def test_choose_one_session_without_my_schedule_is_not_called_free():
    days = [Session(date=date(2027, 1, d), start=time(15), end=time(17)) for d in (12, 14)]
    offering = extract(rounds_notice()).offerings[0].model_copy(update={"attendance_rule": "choose_one", "sessions": days})
    unknown, known = (match(s, snapshot_b(), [offering], NOW)[0] for s in (red(), red(events=[WORK])))
    assert "겹치지 않는 회차가 있습니다." not in unknown.reasons and any("입력한 일정이 없어" in c for c in unknown.to_confirm)
    assert "겹치지 않는 회차가 있습니다." in known.reasons
    assert "시간표를 알려 주시면" in tell(red(), snapshot_b(), [offering], NOW)[0].text


@pytest.mark.parametrize("taste, label", [(dict(avoid_days=["FRI"]), "3차"), (dict(like_time="afternoon"), "3차"), (dict(like_time="morning"), "2차")])
def test_taste_only_changes_the_order(taste, label):
    said = say(red(events=[WORK], preference=Preference(**taste)))
    assert f"{label} 어떠세요?" in said.text and [o.state for o in said.options] == ["clash", "good", "good"]


def test_required_activity_is_told_even_if_every_round_clashes():
    busy = EventEntry(start=datetime(2027, 1, 7), end=datetime(2027, 1, 10), label="여행")
    said = say(red(events=[busy]))
    assert not said.quiet and said.pick is None and "일정을 바꿀 수 있는지" in said.text
    assert [b.action for b in said.buttons] == ["open_notice"]


def test_different_activities_are_not_ranked():
    said = next(m for m in tell(student_b(events=[WORK]), snapshot_b(), extract(notices()["221621"]).offerings, NOW))
    assert said.pick is None and said.name == "취업실전1(입사지원서) 외 2개" and "서로 다른 활동이라" in said.text


def test_time_written_nowhere_is_not_called_free():
    said = say(red(events=[WORK]), rounds_notice(times=["1. 7.(목)", "1. 9.(토) 14:00~16:00"]))
    assert [o.state for o in said.options] == ["check", "good"] and "2차 어떠세요?" in said.text


def test_foreign_student_notice_asks_first():
    said = say(red(), rounds_notice(title="외국인 유학생 면접 심화교육 참여자 모집 안내", target=""))
    assert "꼭 들어야 하는 활동일 수 있어요" in said.text and "외국인 유학생 대상" in said.text
    helper = extract(rounds_notice(title="외국인 유학생 멘토링 멘토 모집 안내")).offerings
    assert all("외국인 유학생 대상" not in o.eligibility.other for o in helper)


def test_my_first_answers_are_not_asked_again():
    offerings = extract(rounds_notice()).offerings
    limits = ["초과학기 제외, 휴학생 제외, 대학원생 제외", "성적 2.75 이상"]
    offerings = [o.model_copy(update={"eligibility": o.eligibility.model_copy(update={"other": limits})}) for o in offerings]
    told = red(events=[WORK], extra_semester=False, graduating=False)
    text = tell(told, snapshot_b(), offerings, NOW)[0].text
    assert "해당하시는지 먼저 봐 주세요: 성적 2.75 이상" in text and "휴학생" not in text
    away = tell(red(enrollment="leave"), snapshot_b(), offerings, NOW)[0]
    assert away.quiet and "휴학" in away.text or "재학생 대상" in away.text


# --- 나에게 어떤 뜻인지 -------------------------------------------------------------


def test_total_only_activity_is_said_to_be_for_points():
    said = say(student_a())
    assert said.label == "포인트 채우기" and "필수나 선택 항목은 아니에요" in said.text and "120점" in said.text


def test_activity_for_the_next_belt_is_quiet():
    said = say(student_b())
    assert said.quiet and said.role in ("later", "none")


def test_earlier_record_makes_it_taken():
    snapshot = snapshot_a()
    snapshot.points = [record("2026년 하계 면접 심화교육(2차)")]
    said = say(student_a(), snapshot=snapshot)
    assert said.quiet and said.label == "이미 들음" and "2026. 7. 14. 승인, 30점" in said.text


def test_activity_recognised_twice_can_be_taken_again():
    snapshot = snapshot_a()
    snapshot.points = [record("2026년 하계 면접 심화교육(2차)"), record("2025년 동계 면접 심화교육(1차)", "2026-01-14")]
    said = say(student_a(), snapshot=snapshot)
    assert not said.quiet and said.label == "포인트 채우기"
    assert any("전에도 2번 인정된" in r for m in match(student_a(), snapshot, extract(rounds_notice()).offerings, NOW) for r in m.reasons)


def test_rejected_record_is_not_taken():
    snapshot = snapshot_a()
    snapshot.points = [record("2026년 하계 면접 심화교육(2차)", status="rejected")]
    assert say(student_a(), snapshot=snapshot).label == "포인트 채우기"


# --- 하루 요약 ---------------------------------------------------------------


def test_briefing_counts_what_i_can_skip():
    offerings = [o for n in [rounds_notice(), *notices().values()] for o in extract(n).offerings]
    said = briefing(tell(red(events=[WORK]), snapshot_b(), offerings, NOW), checked=12)
    assert said.lines[0] == "새 공지 12개를 확인했어요." and "필수" in said.text and "나머지" in said.text
    assert all(m.role != "total" for m in said.important)
    assert briefing([]).text == "새로 올라온 공지가 없어요."
    assert "지금 신청할 활동은 없어요" in briefing([], checked=3).text
