"""3·5·7·11월 실제 공지에서 자주 틀리던 모양. 공지가 무엇인지, 점수, 대상, 서류, 이름, 재공지와 새 회차."""

from datetime import date, datetime

import pytest

from agent.contracts import Notice
from agent.extract import clean_title, extract, parse_eligibility, program_key
from agent.match import judge
from agent.pipeline import latest
from agent.requirements import requirement_status
from agent.runner import check_deadlines, on_notice, on_select
from agent.tools import MemoryServices

from .helpers import snapshot_a, snapshot_b, student_a, student_b

PERIOD = "신청기간: 2026. 11. 2. ~ 2026. 11. 12.\n"


def make(body="", title="데이터 활용 역량 프로그램 참여자 모집 안내", number="1", posted="2026-11-02", office="교육혁신본부", **values):
    return Notice(notice_id=number, url=f"u{number}", title=title, department=office, posted_at=posted, body_text=body, **values)


def one(body, **values):
    return extract(make(body, **values)).offerings[0]


def poster(text=""):
    return [{"url": "p", "text": text}]


# --- 점수 ------------------------------------------------------------------


@pytest.mark.parametrize("line, value", [
    ("참여혜택: 큰사람포인트(특강-10) 부여", 10),
    ("참여혜택: 큰사람프로젝트 포인트 지급(기업탐방15P)", 15),
    ("혜택: 큰사람프로젝트 포인트 10P 부여(교육이수-기타)", 10),
    ("혜택: 도서관 마일리지 10P, 큰사람포인트 20P", 20),
])
def test_points_written_in_other_ways(line, value):
    points = one(PERIOD + line).claimed_points
    assert points.confirmed and points.value == value


def test_promised_points_without_amount_must_be_asked():
    offering = one(PERIOD + "활동혜택: 매 학기 큰사람포인트 제공")
    points = offering.claimed_points
    assert points.value is None and points.state == "check" and points.note and "큰사람포인트" in points.quote
    student, snapshot = student_a(), snapshot_a()
    result = judge(student, snapshot, requirement_status(student, snapshot), offering, datetime(2026, 11, 3, 9))
    assert result.verdict == "CHECK_NEEDED" and result.checks.requirement == "unknown"


@pytest.mark.parametrize("line", ["도서관 마일리지 10점 적립", "파워포인트 10점 만점으로 평가", "커피 쿠폰 5점"])
def test_other_rewards_are_not_points(line):
    assert one(PERIOD + line).claimed_points.value is None


def test_reward_for_the_best_is_not_what_everyone_gets():
    points = one(PERIOD + "혜택: 큰사람포인트 지급, 우수 이수자는 동계 해외 파견 선발 시 20점").claimed_points
    assert not points.confirmed


# --- 공지의 종류 --------------------------------------------------------------


@pytest.mark.parametrize("title, body, kind", [
    ("데이터 윈터스쿨", "신청기간: 11. 2. ~ 11. 13.\n신청방법: 구글폼", "program"),
    ("연계전공 설명회 (간식제공)", "사전 신청: 구글폼 링크", "program"),
    ("채용연계형 게임모델링 현장실습(~11.12.(목) 마감)", "접수방법: 이메일", "program"),
    ("2026학년도 2학기 타대학 교류수학 안내", "신청기간: 11. 2. ~ 11. 13.", "info"),
    ("2026학년도 2학기 성적 정정 기간 안내", "신청기간: 11. 2. ~ 11. 13.", "info"),
    ("온라인 학습 시스템 이용 안내", "로그인한 뒤 강의실에서 자료를 볼 수 있습니다. 문의는 담당 부서로 해 주세요.", "info"),
])
def test_kind_from_body(title, body, kind):
    assert extract(make(body, title=title)).kind == kind


@pytest.mark.parametrize("body", ["", ".", "학과 소식 포스터 참고", "11월 학과 소식"])
def test_thin_body_with_unread_poster_is_not_dismissed(body):
    notice = make(body, title="11월 학과 소식", images=poster())
    run = on_notice(notice, [(student_a(), snapshot_a())], MemoryServices(), datetime(2026, 11, 2, 15))
    assert run.outcome == "check_needed"


# --- 신청 대상 --------------------------------------------------------------


def test_excluded_people_are_not_read_as_allowed():
    rule = parse_eligibility("전 학년 재학생 (편입생 포함) | 제외 대상 | 휴학생, 4학년 2학기 재학생, 졸업예정자, 초과학기자")
    assert rule.grades == [] and rule.enrollment == "enrolled" and rule.exclude_extra_semester and rule.exclude_graduating


@pytest.mark.parametrize("text, low, high", [
    ("4~8학기 재학생", 4, 8), ("재학생 중 졸업까지 2학기 이상 남은 자", None, None),
])
def test_semester_range(text, low, high):
    rule = parse_eligibility(text)
    assert (rule.min_registered_semesters, rule.max_registered_semesters) == (low, high)


def test_grades_left_out_only_when_there_are_enough():
    offering = one(PERIOD + "모집대상: 3, 4학년 재학생(모집인원 미달 시 전학년 참여가능)\n큰사람포인트 30점")
    assert offering.eligibility.grades == [3, 4] and "전학년" in offering.eligibility.if_short
    student, snapshot = student_a(), snapshot_a()
    student = student.model_copy(update={"grade": 1})
    result = judge(student, snapshot, requirement_status(student, snapshot), offering, datetime(2026, 11, 3, 9))
    assert result.checks.eligibility == "unknown" and result.verdict != "NOT_FIT"


def test_conditions_for_different_grades_are_shown_together():
    rule = parse_eligibility("1) 소프트웨어학부 2학년 이상 재학생\n2) 융합전공 이수 중인 학생\n3) 참여학과 1학년 재학생")
    assert rule.grades == [] and any("1학년" in o and "2학년" in o for o in rule.other)


def test_new_students_and_departments():
    assert parse_eligibility("26학번 신입생 누구나").grades == [1]
    assert any("공과대학" in o for o in parse_eligibility("공과대학 재학생").other)
    assert any("의대" in o for o in parse_eligibility("재학생 (단, 의대, 치대 학생 제외)").other)
    assert parse_eligibility("학부 및 대학원 재학생").other == []


# --- 활동 유형과 서류 -----------------------------------------------------------


@pytest.mark.parametrize("title, code", [
    ("2026학년도 동계 직무체험 참여자 모집 안내", "INTERNSHIP"),
    ("공공기관 연계 산학협력과정 참여학생 모집 안내", "PUBLIC_CREDIT"),
    ("이미지 생성 콘테스트 참가자 모집 안내", "CONTEST_JOIN"),
])
def test_activity_type_from_title(title, code):
    assert one(PERIOD, title=title).activity_code == code


def test_internship_briefing_is_not_an_internship():
    assert one(PERIOD, title="동계 현장실습 모집설명회 참여자 모집 안내").activity_code != "INTERNSHIP"


def test_document_list_under_a_label():
    offering = one(PERIOD + "제출서류\n① 참가신청서 1부(서식 1)\n② 개인정보 수집·이용 및 제3자 제공 동의서\n③ 성적증명서 사본\n문의: 교육혁신본부")
    assert [(d.name, d.phase) for d in offering.documents] == [
        ("참가신청서", "at_apply"), ("개인정보 수집·이용 및 제3자 제공 동의서", "at_apply"), ("성적증명서 사본", "at_apply"),
    ]


def test_documents_due_after_the_activity():
    offering = one(PERIOD + "제출서류: 참가신청서\n활동 종료 후 결과보고서 제출\n포인트 신청 시 성적표를 첨부하여 제출")
    assert {d.name: d.phase for d in offering.documents} == {
        "참가신청서": "at_apply", "결과보고서": "after_apply", "성적표": "after_apply",
    }


# --- 이름과 program_key --------------------------------------------------------


@pytest.mark.parametrize("first, again", [
    ("[학생신문] 48기 수습기자 모집 D-6", "[학생신문] 48기 수습기자 모집 D-Day"),
    ("[BLUE BELT] 2026년 상반기 면접 집중교육 일정 및 신청 안내", "[BLUE BELT] 2026년 상반기 면접 집중교육 신청 안내_졸업생 참여 가능"),
    ("온라인 강좌 수강료 지원사업 참여자 모집안내", "★기간연장 [러닝메이트] 온라인 강좌 수강료 지원사업 참여자 모집안내"),
    ("서포터즈 모집 안내 (~03.22)", "[D-3] 서포터즈 모집 안내(재안내)"),
    ("승리전략 인문학 특강 안내", "승리전략 인문학 특강 재안내 // 큰사람포인트 10점"),
    ("해외 파견 프로그램 안내", "해외 파견 프로그램 안내(전액 무료, 기간 연장)"),
    ("겨울 진로 캠프 참여자 모집", "**10명 추가모집**[필수] 겨울 진로 캠프 참여자 모집"),
])
def test_repost_titles_share_a_key(first, again):
    assert program_key(make(title=first), "") == program_key(make(title=again), "")


@pytest.mark.parametrize("first, other", [
    ("[가나산업] 교내 채용설명회 개최 안내", "[다라항공 정비직] 교내 채용설명회 개최 안내"),
    ("멘토링 멘티 모집(1차)", "멘토링 멘티 모집(2차)"),
    ("2026년 상반기 면접 집중교육", "2026년 하반기 면접 집중교육"),
])
def test_different_activities_keep_different_keys(first, other):
    assert clean_title(first) != clean_title(other)
    assert program_key(make(title=first), "") != program_key(make(title=other), "")


# --- 재공지, 새 회차, 조기 종료 ----------------------------------------------------


def camp(number, posted, day, title="면접 집중교육 참여자 모집 안내", close=None, extra="", **values):
    close = close or f"{day.month}. {day.day - 1}."
    opens = f"{day.month}. 2."
    body = f"신청기간: 2026. {opens} ~ 2026. {close}\n교육일시: 2026. {day.month}. {day.day}. 14:00~17:00\n큰사람포인트 30점 부여\n{extra}"
    return make(body, title=title, number=number, posted=posted, **values)


def test_year_and_term_may_be_left_out_in_a_repost():
    first = one_of(camp("1", date(2026, 11, 2), date(2026, 11, 20), "2026년 하반기 면접 집중교육 참여자 모집 안내"))
    again = one_of(camp("2", date(2026, 11, 9), date(2026, 11, 20)))
    other = one_of(camp("3", date(2026, 11, 9), date(2026, 11, 20), "2026년 상반기 면접 집중교육 참여자 모집 안내"))
    assert len(latest([first, again])) == 1 and len(latest([first, other])) == 2


def one_of(notice):
    return extract(notice).offerings[0]


def test_same_time_alone_does_not_merge_activities():
    chips = one_of(camp("1", date(2026, 11, 2), date(2026, 11, 20), "반도체 직무역량 심화교육 참여자 모집"))
    cells = one_of(camp("2", date(2026, 11, 4), date(2026, 11, 20), "2차전지 직무역량 심화교육 참여자 모집"))
    assert len(latest([chips, cells])) == 2
    longer = one_of(camp("3", date(2026, 11, 5), date(2026, 11, 20), "반도체 장비 직무역량 심화교육 참여자 모집"))
    assert len(latest([chips, cells, longer])) == 2


def test_two_activities_of_one_notice_never_merge():
    offering = one_of(camp("1", date(2026, 11, 2), date(2026, 11, 20)))
    twin = offering.model_copy(update={"offering_id": "1-2", "program_key": "other", "name": "면접 집중교육 심화"})
    assert len(latest([offering, twin])) == 2


def feed(notices, choose=()):
    """공지를 올라온 순서대로 넣는다. choose에 든 공지의 활동은 학생이 고른다."""
    services, known, runs, who = MemoryServices(), {}, [], (student_b(), snapshot_b())
    for notice in notices:
        now = datetime.combine(notice.posted_at, datetime.min.time()).replace(hour=15)
        run = on_notice(notice, [who], services, now, known=list(known.values()))
        known |= {o.offering_id: o for o in run.offerings}
        runs.append(run)
        if notice.notice_id in choose:
            assert on_select(*who, run.offerings[0], services, now).outcome != "closed"
    return runs, services, known


def test_new_round_after_the_first_is_over():
    spring = camp("1", date(2026, 5, 4), date(2026, 5, 20))
    autumn = camp("2", date(2026, 11, 2), date(2026, 11, 20))
    repost = camp("3", date(2026, 11, 9), date(2026, 11, 20), "[재안내] 면접 집중교육 참여자 모집 안내")
    runs, services, known = feed([spring, autumn, repost], choose=("1", "2"))
    keys = [r.offerings[0].program_key for r in runs]
    assert keys[0] != keys[1] == keys[2]
    assert not runs[1].changes and not runs[2].changes
    assert {t.program_key for t in services.list_tasks("na")} == {keys[0], keys[1]}
    # 앞 회차의 할 일은 그대로다.
    assert all(t.due_at is None or t.due_at.month < 11 for t in services.list_tasks("na") if t.program_key == keys[0])
    assert {o.program_key for o in latest(list(known.values()))} == {keys[0], keys[1]}
    # 같은 공지를 다시 넣어도 값이 같다.
    again = on_notice(autumn, [], services, datetime(2026, 11, 2, 16), known=[known["1-1"], known["2-1"]])
    assert again.offerings[0].program_key == keys[1]


def test_extension_right_after_the_deadline_is_the_same_round():
    first = make("신청기간: 2026. 11. 2. ~ 2026. 11. 6.\n큰사람포인트 30점", title="겨울 공모전 참가자 모집")
    later = make("신청기간: 2026. 11. 2. ~ 2026. 11. 20.\n큰사람포인트 30점", title="겨울 공모전 참가자 모집(기간 연장)", number="2", posted="2026-11-09")
    runs, _, _ = feed([first, later])
    assert [f.kind for f in runs[1].changes[0].fields] == ["deadline_later"]


def test_early_end_closes_a_known_activity():
    first = camp("1", date(2026, 11, 2), date(2026, 11, 20))
    end = make("예산 소진으로 조기 종료되었습니다.", title="면접 집중교육 조기 종료 안내", number="2", posted="2026-11-05")
    runs, services, _ = feed([first, end], choose=("1",))
    assert [f.kind for f in runs[1].changes[0].fields] == ["closed"] and not runs[1].offerings[0].cancelled
    # 신청하고 표시만 잊었을 수 있어 할 일을 지우지 않고 물어본다.
    assert {t.status for t in services.list_tasks("na")} == {"todo"}
    snapshot = snapshot_b()
    on_time = check_deadlines([(student_b(), snapshot)], runs[1].offerings, services, datetime(2026, 11, 19, 15))
    assert [services.sent[k].title.split(":")[0] for k in on_time.notified] == ["신청했는지 확인"]
    assert any("마감" in n.body for n in services.sent.values())


def test_early_end_does_not_touch_those_who_applied():
    first = camp("1", date(2026, 11, 2), date(2026, 11, 20))
    end = make("조기 마감되었습니다.", title="면접 집중교육 조기 마감 안내", number="2", posted="2026-11-05")
    services, who = MemoryServices(), (student_b(), snapshot_b())
    now = datetime(2026, 11, 2, 15)
    known = on_notice(first, [who], services, now).offerings
    on_select(*who, known[0], services, now)
    apply = next(t for t in services.list_tasks("na") if t.type == "apply")
    services.upsert_task(apply.model_copy(update={"status": "done"}))
    told = set(services.sent)
    on_notice(end, [who], services, datetime(2026, 11, 5, 15), known=known)
    assert "cancelled" not in {t.status for t in services.list_tasks("na")} and set(services.sent) == told


def test_early_end_of_an_unknown_activity_does_nothing():
    end = make("예산 소진으로 조기 종료되었습니다.", title="경품 이벤트 조기 종료 안내", number="2")
    runs, services, _ = feed([end])
    assert not runs[0].offerings and not runs[0].changes and not services.sent


def test_possible_early_end_is_not_an_end():
    offering = one(PERIOD + "모집 인원 충원 시 조기 마감될 수 있습니다.")
    assert not offering.closed


def test_old_notice_of_an_activity_still_running():
    body = "활동기간: 2026. 9. 1. ~ 2026. 12. 20.\n큰사람포인트 30점 부여"
    offering = one(body, posted="2026-08-20", title="장기 봉사 프로그램 참여자 모집")
    offering = offering.model_copy(update={"activity_end": date(2026, 12, 20)})
    student, snapshot = student_b(), snapshot_b()
    result = judge(student, snapshot, requirement_status(student, snapshot), offering, datetime(2026, 11, 30, 9))
    assert result.verdict != "CLOSED"


# --- 처음 보는 공지로 다시 채점하며 찾은 것 ------------------------------------------


def test_same_round_repeated_by_day_means_attend_all():
    table = "구분 | 주제 | 운영일시\n2차 | 기초반 | 5. 21.(목) 18:00~21:00\n2차 | 기초반 | 5. 22.(금) 18:00~21:00"
    offering = one(table + "\n큰사람포인트 30점", title="직무적성검사 집중교육 참여자 모집", posted="2026-05-11")
    assert (len(offering.sessions), offering.attendance_rule) == (2, "all")


def test_overnight_programme_includes_the_weekend():
    offering = one("프로그램 일정: 2026. 07. 16.(목) ~ 07. 22.(수) (6박 7일)\n큰사람포인트 30점", title="해외 연수 참여자 모집", posted="2026-05-11")
    assert (len(offering.sessions), offering.sessions_state) == (7, "stated")


@pytest.mark.parametrize("text, grades, other, graduating", [
    ("재학생\n※ 신청자가 많은 경우 3, 4학년 대상으로 안내됩니다.", [], True, False),
    ("8월 졸업예정자 중 취업자\n※ 제외대상 : 수료생, 졸업생", [], True, False),
    ("사업자를 보유하고 있지 않은 예비창업자(대학생)", [], True, False),
])
def test_conditions_that_must_not_be_misread(text, grades, other, graduating):
    rule = parse_eligibility(text)
    assert (rule.grades, bool(rule.other), rule.exclude_graduating) == (grades, other, graduating)


def test_title_can_widen_the_grades():
    offering = one("모집대상: 3-4학년 재학생\n큰사람포인트 30점", title="1,2 학년도 신청 가능! 적성검사 교육 참여자 모집")
    assert offering.eligibility.grades == [1, 2, 3, 4]


def test_event_with_a_date_and_booking_is_an_activity():
    text = "○ 행사일시: 2026. 11. 19.(목) 10:00 ~ 12:00\n○ 참여방법: QR코드를 통한 사전예약 필수"
    assert one(text, title="공공기관 취업박람회 안내").sessions


@pytest.mark.parametrize("text", [
    "전북특별자치도 출신 대학생 (휴학생 가능)", "호남권 소재 중·고교 재학생", "국내 대학원 석사, 박사 재학생", "학부 재학생\n- 학칙 위반으로 처벌된 경력이 없는 자",
])
def test_words_we_do_not_understand_are_shown_as_conditions(text):
    assert parse_eligibility(text).other


@pytest.mark.parametrize("text", [
    "3-4학년 재학생 100명(차수별)", "전북대학교 재학생 누구나", "인공지능에 관심 있는 누구나", "프로그램 참여를 희망하는 학부생", "대한민국 국민 누구나", "교내 구성원 및 지역주민",
])
def test_plain_targets_need_no_confirmation(text):
    assert parse_eligibility(text).other == []


def test_current_students_among_the_excluded_are_still_the_target():
    rule = parse_eligibility("(학부 재학생 중 졸업예정자 및 초과학기생 제외)")
    assert (rule.enrollment, rule.exclude_graduating, rule.exclude_extra_semester) == ("enrolled", True, True)


def test_exclusions_written_apart_and_the_right_label():
    body = "대 상: 본선진출자 14개팀\n모집대상: 전북대 재학생\n\n■ 신청방법\n이메일\n\n■ 제외대상\n- 휴학생, 4학년 2학기 재학생\n\n큰사람포인트 10점"
    rule = one(body).eligibility
    assert "본선" not in rule.quote and rule.enrollment == "enrolled" and rule.max_registered_semesters == 7


def test_other_grades_can_apply_when_needed():
    rule = one("참여대상: 1,2학년 재학생\n✓ 3-4학년 중 필요한 경우 신청 가능\n큰사람포인트 10점").eligibility
    assert rule.grades == [1, 2] and "3-4학년" in rule.if_short


def test_checkboxes_of_a_form_are_not_the_target():
    assert not one("재학생 누구나!\n□ 1학년 □ 2학년 □ 3학년 □ 4학년\n큰사람포인트 5점").eligibility.grades


def test_graduation_credits_do_not_exclude_graduating_students():
    rule = parse_eligibility("2027년 2월 졸업자 예정자\n- 9학기 이상 지원 불가 (졸업학점 부족과 무관)")
    assert not rule.exclude_graduating


def test_course_schedule_and_selection_result_are_not_programs():
    assert not extract(make("신청기간: 2026. 11. 2. ~ 2026. 11. 12.", title="2026학년도 2학기 수강신청 일정 안내")).offerings
    assert not extract(make("명단은 붙임과 같습니다.", title="큰사람프로젝트 벨트 장학생 선발 발표")).offerings
