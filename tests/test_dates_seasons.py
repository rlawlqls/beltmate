"""3월, 5월, 여름방학, 11월 공지에서 나온 표기. 줄 모양만 남기고 이름과 연락처는 뺐다."""

from datetime import date, datetime, time
from time import perf_counter

import pytest

from agent.contracts import Attachment, Notice
from agent.extract import extract, parse_sessions

NOV = date(2026, 11, 2)


def read(body: str, title: str = "역량강화 특강 참여자 모집", posted: date = NOV, **changes):
    # 점수가 적혀 있어야 활동 공지로 본다.
    body = f"{body}\n○ 큰사람포인트 10점 부여"
    notice = Notice(notice_id="t", url="https://www.jbnu.ac.kr/t", title=title, posted_at=posted, body_text=body, **changes)
    return extract(notice).offerings


def slots(offering):
    return [(s.date.month, s.date.day, s.start and s.start.hour, s.end and s.end.hour) for s in offering.sessions]


# --- 활동 날짜 --------------------------------------------------------------


@pytest.mark.parametrize(
    "line, expected, state",
    [
        ("2026. 11.20.(금) /11.27.(금) /12. 4.(금) 13:00-17:00 (총 3차시)", [(20, 13), (27, 13), (4, 13)], "stated"),
        ("11.20.(금) 1차(13:00-13:50), 2차(14:00-14:50), 3차(15:00-15:50)", [(20, 13), (20, 14), (20, 15)], "stated"),
        ("11. 17.(화), 18.(수), 23.(월), 24.(화) 14:00 ~ 16:00", [(17, 14), (18, 14), (23, 14), (24, 14)], "stated"),
        ("2026.11.23(월) ~ 11.26(목) (4일간) / 10:00 ~ 13:00", [(23, 10), (24, 10), (25, 10), (26, 10)], "stated"),
        ("11.20.(금) 13:00-17:00 (총 3회)", [(20, 13)], "check"),
        ("11. 27.(금) 9시 집결, 11. 28.(토) 16시 해산", [(27, 9), (28, None)], "stated"),
        ("11.10.(화) 12:30 ~", [(10, 12)], "stated"),
        ("11/12(목) 오후 12시 ~ 1시50분 (2H)", [(12, 12)], "stated"),
        ("2026. 12. 1.(화) ~ 2027. 2. 28.(일)", [], "check"),
        ("매주 금요일 10:00~12:00, 13:00~15:00 / 11. 20.(금) ~ 11. 27.(금)", [(20, 10), (20, 13), (27, 10), (27, 13)], "check"),
    ],
)
def test_every_slot_in_a_line_is_kept(line, expected, state):
    sessions, found, _ = parse_sessions([line], NOV)
    assert ([(s.date.day, s.start and s.start.hour) for s in sessions], found) == (expected, state)


def test_long_program_knows_only_its_last_day():
    offering = read("- 운영기간: 2026년 11월 ~ 2027년 2월\n- 신청기간: ~ 11. 9.(월)")[0]
    assert (offering.sessions, offering.sessions_state, offering.activity_end) == ([], "check", date(2027, 2, 28))


def test_days_to_attend_and_days_to_choose():
    every = read("○ 일시: 11.17.(화) ~ 11.25.(수) 14:00-16:00\n① 1일차(11.17.(화) 14:00-16:00): 이해\n② 2일차(11.25.(수) 14:00-16:00): 작성")[0]
    assert (slots(every), every.attendance_rule) == ([(11, 17, 14, 16), (11, 25, 14, 16)], "all")
    one = read("운영일정\n• 3차: 26.11.19.(목) 13:30-15:30\n• 4차: 26.11.20.(금) 16:00-18:00")[0]
    assert (slots(one), one.attendance_rule) == ([(11, 19, 13, 15), (11, 20, 16, 18)], "choose_one")


@pytest.mark.parametrize(
    "line",
    [
        "- 면접 일정: 11월 23일(월) 혹은 11월 24일(화)",
        "- 쿠폰 수령기간: 11. 9.(월) ~ 11. 13.(금)",
        "▷ 등록일정: 2027. 1. 20.(수)~1. 22.(금)",
        "□ 입상자 발표회\n- 일시: 2027. 1. 20.(수) 13:00~16:00",
        "□ 신청 안내\n- 기간: 11. 9.(월) ~ 11. 13.(금)",
        "예시) 상환기간 | ’18. 1. 2. ’18. 1. 27.",
    ],
)
def test_other_dates_are_not_activity_days(line):
    assert read(line)[0].sessions == []


def test_interview_training_is_an_activity():
    assert slots(read("면접 집중교육 일시: 11. 7.(토) 14:00~17:00")[0]) == [(11, 7, 14, 17)]


# --- 신청 마감 --------------------------------------------------------------


@pytest.mark.parametrize(
    "body, closes",
    [
        ("□ 지원 기간 : ~ 2026. 11. 26.(목) 18:00까지", datetime(2026, 11, 26, 18)),
        ("신청기한: 2026. 11. 25.(수) PM 12:00", datetime(2026, 11, 25, 12)),
        ("- 접수: 11월 13일(금) 15:00까지", datetime(2026, 11, 13, 15)),
        ("참석을 희망하시는 분들은 11.25.(수)까지 사전신청을 해주시기 바랍니다.", datetime(2026, 11, 25, 23, 59)),
        ("신청방법: 구글폼 (11.24.(화) 15:00 신청마감)", datetime(2026, 11, 24, 15)),
        ("신청\n기간: 2026. 11. 4.(수) ~ 11. 18.(수)", datetime(2026, 11, 18, 23, 59)),
        ("신청·승인기한: `26.11.5.(목) ~ `26.11.12.(목)까지", datetime(2026, 11, 12, 23, 59)),
        ("■ 신청 안내 : https://example.com\n- 기간 : 2026. 11. 8.(일) 10:00 ~ 11. 17.(화) 18:00", datetime(2026, 11, 17, 18)),
        ("일 시: 2026년 11월 18일(수) 17:00 장 소: 진수당 신청 기간: 2026년 11월 17일(화)까지 신청 방법: 이메일", datetime(2026, 11, 17, 23, 59)),
    ],
)
def test_deadline_wordings(body, closes):
    offering = read(body)[0]
    assert offering.apply_close_at.confirmed and offering.apply_close_at.value == closes


def test_deadline_in_the_title():
    assert read("", "직무체험 참여자 모집 안내(~11/17)")[0].apply_close_at.value == datetime(2026, 11, 17, 23, 59)
    title = "11월 28일(토) 모의토익 신청 안내(수강 신청 11.13.(금) 18:00까지 가능)"
    assert read("", title)[0].apply_close_at.value == datetime(2026, 11, 13, 18)
    # 본문과 다르면 확정하지 않는다.
    assert read("신청기간: ~ 11. 14.(토)", title)[0].apply_close_at.state == "check"


def test_activity_days_are_never_the_deadline():
    offering = read("* 신청 일정 : 2026.11.03(화) 10:00 ~ 선착순 마감 (선착순 25명)\n* 수업 일정 : 2026.11.23(월) ~ 11.26(목) (4일간) / 10:00 ~ 13:00")[0]
    assert offering.apply_open_at.value == datetime(2026, 11, 3, 10) and offering.apply_close_at.value is None
    assert len(offering.sessions) == 4


def test_two_rounds_or_an_unread_extension_need_a_check():
    assert read("모집 기간 | 1차: 11.16.(월) 14:00 ~ 11.18.(수) 18:00\n2차: 11.25.(수) 14:00 ~ 11.27.(금) 18:00")[0].apply_close_at.state == "check"
    poster = [Attachment(name="포스터.jpg", url="https://example.com/a.jpg")]
    assert read("신청기간: ~ 11. 9.(월)", "참여자 모집 기간 연장 안내", attachments=poster)[0].apply_close_at.state == "check"
    assert read("신청기간: ~ 11. 9.(월)", "참여자 모집(~11.9, 기한연장)", attachments=poster)[0].apply_close_at.confirmed


@pytest.mark.parametrize(
    "title, closed",
    [
        ("스튜디오 교육 추가 모집 [마감]", True),
        ("[마감] 양성과정 참가학생 모집", True),
        ("특강 참여자 모집 조기 마감 안내", True),
        ("멘토링 추가 모집 안내(오늘 마감)", False),
        ("특강 신청 안내(11.24.(화) 15:00 신청마감)", False),
        ("조기 마감에 따른 예비 참여자 추가 모집", False),
    ],
)
def test_closed_only_when_the_title_says_so(title, closed):
    assert read("신청기간: ~ 11. 30.(월)", title)[0].closed is closed


def test_first_come_is_about_applying():
    assert read("모집인원: 30명(선착순)")[0].first_come
    assert not read("※ 심사 및 선발 프로그램임(선착순 모집이 아님)")[0].first_come
    assert not read("간식제공(선착순 100명)")[0].first_come


def test_prizes_and_forms_do_not_fill_other_fields():
    offering = read("모집 분야 | 발표심사 대상 13명\n제출서류: 증빙서류(택 1)\n일시: 11. 10.(화) 14:00~15:00 / 11. 12.(목) 14:00~15:00")[0]
    assert offering.capacity is None and offering.attendance_rule != "choose_one"


# --- 표 ---------------------------------------------------------------------

ROUNDS = """과정 | 차수 | 신청기간 | 교육일시 | 인원
기초과정 | 1차 | 10. 21.(수) 10:00 ~ 10. 30.(금) 17:00 | 11. 1.(일) 14:00~17:00 | 50명
기초과정 | 2차 | 11. 2.(월) 10:00 ~ 11. 11.(수) 17:00 | 11. 16.(월) 14:00~17:00 | 50명
심화과정 | 1차 | 11. 3.(화) 10:00 ~ 11. 16.(월) 17:00 | 11. 20.(금) 14:00~17:00 | 20명
심화과정 | 1차 | 11. 3.(화) 10:00 ~ 11. 16.(월) 17:00 | 11. 21.(토) 12:00~18:00 | 20명
문의 | 취업지원 부서"""


def test_rounds_with_their_own_window_are_separate():
    first, second, deep = read(ROUNDS, "입사지원서 집중교육 참여자 모집")
    assert [o.name.split("모집")[-1][-7:] for o in (first, second, deep)] == ["기초과정 1차", "기초과정 2차", "심화과정 1차"]
    # 지난 차수도 맞는 마감일로 남아 날짜로 닫힌다.
    assert first.apply_close_at.confirmed and first.apply_close_at.value == datetime(2026, 10, 30, 17)
    assert (second.apply_close_at.value, second.capacity, slots(second)) == (datetime(2026, 11, 11, 17), 50, [(11, 16, 14, 17)])
    assert (deep.capacity, slots(deep), deep.attendance_rule) == (20, [(11, 20, 14, 17), (11, 21, 12, 18)], "all")


def test_closed_and_undecided_rounds():
    closed, later = read("차수 | 일시 | 모집기간\n1차 | 11. 4.(수) 16:00~18:00 | 모집완료\n2차 | 11. 28.(토) 13:00~15:00 | 11. 6.(금) ~ 11. 13.(금)\n")
    assert closed.closed and not later.closed
    first, second = read("차수 | 일시 | 모집기간\n1차 | 11. 24.(화) 16:00~18:00 | ~ 11. 13.(금)\n2차 | 11. 28.(토) 13:00~15:00 | 추후 공지\n")
    assert first.apply_close_at.confirmed and second.apply_close_at.state == "missing"


def test_rows_under_one_window_are_times_to_choose():
    body = "모집기간 | 11. 3.(화) 13:00 ~ 11. 9.(월) 23:00까지\n구분 | 분반 | 주제 | 모집인원 | 운영일시\n주제12 | 1 | 정보 탐색 | 2명 | 11. 11.(수) 10:00-12:00\n주제13 | 2 | 직무 탐색 | 2명 | 11. 12.(목) 13:00-15:00"
    (offering,) = read(body)
    assert offering.apply_close_at.value == datetime(2026, 11, 9, 23)
    assert (slots(offering), offering.attendance_rule) == ([(11, 11, 10, 12), (11, 12, 13, 15)], "choose_one")


def test_title_round_picks_its_row():
    table = "구분 | 일시 | 장소\n1차 | 11. 11.(수) 10:00-12:00 | 강당\n2차 | 11. 25.(수) 10:00-12:00 | 강당"
    assert slots(read(table, "명사 특강 참여자 모집(2차)")[0]) == [(11, 25, 10, 12)]


def test_selection_schedule_is_not_a_list_of_activities():
    table = "구분 | 기간 및 일시 | 장소\n입학원서 접수 | 2026. 11. 6.(금) ~ 11. 13.(금) | 행정실\n합격자 발표 | 2026. 11. 27.(금) 15:00 | 홈페이지\n등록 기간 | 2026. 12. 9.(수) ~ 12. 11.(금) | 은행"
    (offering,) = read(table, "대학원 신입생 모집 안내")
    assert offering.sessions == [] and offering.apply_close_at.value == datetime(2026, 11, 13, 23, 59)


def test_courses_in_a_table():
    table = """교과목명 | 수강기간 | 수업시간 | 추가모집 인원 | 수강대상
취업실전1 (입사지원서) | 11. 9.(월) ~ 11. 13.(금), 총 5일 | 4, 5, 6교시 (12:00-15:00) | 9명 | 3, 4학년 (등록학기 5학기 이상)
취업실전3 (면접) | 11. 9.(월) ~ 11. 13.(금), 총 5일 | 7, 8, 9교시 (15:00-18:00) | 22명 | 3, 4학년 (등록학기 5학기 이상)"""
    first, third = read("수강 신청 기간: ~ 11. 5.(목) 13:00\n" + table, "취업교과목 수강생 모집")
    assert (first.name, third.name) == ("취업실전1(입사지원서)", "취업실전3(면접)")
    assert (third.capacity, third.eligibility.grades, len(third.sessions), third.sessions[0].start) == (22, [3, 4], 5, time(15))
    assert first.apply_close_at.value == third.apply_close_at.value == datetime(2026, 11, 5, 13)


def test_clock_shared_by_both_ends_of_the_period():
    offering = read("신청기간 | 2026. 11. 19.(목) ~ 11.20.(금), 09:00 ~ 18:00\n큰사람포인트 10점")[0]
    assert offering.apply_close_at.value == datetime(2026, 11, 20, 18) and offering.apply_open_at.value == datetime(2026, 11, 19, 9)


def test_table_with_a_single_round():
    offering = read("차수 | 신청기간 | 교육일시\n3차 | 11. 8.(일) ~ 11. 14.(토) | 11. 16.(월) 14:00~17:00\n큰사람포인트 30점")[0]
    assert offering.apply_close_at.value.date() == date(2026, 11, 14) and [s.date.day for s in offering.sessions] == [16]


def test_extension_of_another_course_does_not_doubt_this_one():
    rows = "과정 | 차수 | 신청기간 | 교육일시\n기초과정 | 4차 | 11. 2.(월) ~ 11. 6.(금) | 11. 16.(월) 14:00~17:00\n심화과정 | 4차 | 11. 2.(월) ~ 11. 9.(월) | 11. 18.(수) 14:00~17:00"
    found = read("※ 기초과정 4차 11월 10일까지 연장\n" + rows + "\n큰사람포인트 30점")
    assert {("심화" in o.name): o.apply_close_at.state == "check" for o in found} == {False: True, True: False}


def test_long_text_without_spaces_is_read_quickly():
    started = perf_counter()
    read("제출서류 : " + "가" * 5000 + "\n큰사람포인트 10점")
    assert perf_counter() - started < 5


@pytest.mark.parametrize("body, closes", [
    ("신청(모집) 기간 : 11. 8.(일) 10:00 - 11.16.(월) 17:00", datetime(2026, 11, 16, 17)),
    ("접수기간: 11. 9.(월) ~ 11. 17.(화)\n우편 접수는 11.17.(화) 18:00 국제협력과 도착 분까지만 인정", datetime(2026, 11, 17, 18)),
    ("접수기간: 11. 9.(월) ~ 11. 17.(화)\n※ 마감일 18:00 도착분까지 유효", datetime(2026, 11, 17, 18)),
])
def test_closing_time_written_in_other_ways(body, closes):
    assert read(body)[0].apply_close_at.value == closes
