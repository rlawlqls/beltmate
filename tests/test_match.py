from datetime import date, datetime, time

import pytest

from agent.contracts import EventEntry, Extracted, PointRecord, Session, TimetableEntry
from agent.extract import extract
from agent.jump_excel import build_snapshot
from agent.match import match

from .helpers import NOW, blue_xlsx, notices, snapshot_a, snapshot_b, student_a, student_b

NOTICES = notices()


def offerings(*ids):
    return [o for i in ids for o in extract(NOTICES[i]).offerings]


TODAY = offerings("221621", "221572", "221625", "221617")


def by_name(results):
    return {r.name: r for r in results}


def find(results, part):
    return next(r for r in results if part in r.name)


def one(student, snapshot, offering, now=NOW, **changes):
    return match(student, snapshot, [offering.model_copy(update=changes)], now)[0]


def test_first_year_short_of_total():
    results = match(student_a(), snapshot_a(), TODAY, NOW)
    assert find(results, "집단상담").verdict == "RECOMMEND" and find(results, "집단상담").fills.kind == "total"
    assert find(results, "리디자인").verdict == "RECOMMEND"
    assert find(results, "취업실전3").verdict == "NOT_FIT"
    assert any("학년 대상이라" in r for r in find(results, "취업실전3").reasons)
    assert find(results, "만족도 조사").verdict == "REFERENCE"


def test_third_year_short_of_elective():
    results = match(student_b(), snapshot_b(), TODAY, NOW)
    course = find(results, "취업실전3")
    assert (course.verdict, course.fills.kind, course.fills.points) == ("RECOMMEND", "elective", 20)
    assert "BLUE 선택 점수가 180점 부족하고, 이 활동은 20점입니다." in course.reasons
    # 같은 날 같은 공지라도 채울 것이 없으면 추천하지 않는다.
    assert {find(results, n).verdict for n in ("집단상담", "리디자인", "만족도 조사")} == {"NOT_FIT"}


def test_schedule_clash_excludes_only_that_course():
    student = student_b(events=[EventEntry(start=datetime(2027, 1, 12, 15), end=datetime(2027, 1, 12, 17), label="병원")])
    results = match(student, snapshot_b(), TODAY, NOW)
    assert find(results, "취업실전3").verdict == "NOT_FIT"
    assert any("1/12(화) 병원" in r for r in find(results, "취업실전3").reasons)
    assert find(results, "취업실전1").verdict == "RECOMMEND"


def test_touching_times_do_not_clash():
    student = student_b(events=[EventEntry(start=datetime(2027, 1, 12, 18), end=datetime(2027, 1, 12, 20))])
    assert find(match(student, snapshot_b(), TODAY, NOW), "취업실전3").verdict == "RECOMMEND"


def test_timetable_applies_only_during_its_period():
    lesson = dict(day="WED", start=time(15), end=time(17), label="알고리즘")
    ended = TimetableEntry(**lesson, valid_from=date(2026, 9, 1), valid_to=date(2026, 12, 18))
    winter = TimetableEntry(**lesson, valid_from=date(2027, 1, 4), valid_to=date(2027, 1, 29))
    assert find(match(student_b(timetable=[ended]), snapshot_b(), TODAY, NOW), "취업실전3").verdict == "RECOMMEND"
    assert find(match(student_b(timetable=[winter]), snapshot_b(), TODAY, NOW), "취업실전3").verdict == "NOT_FIT"


@pytest.mark.parametrize(
    "now, verdict",
    [(datetime(2027, 1, 4, 15, 0), "RECOMMEND"), (datetime(2027, 1, 4, 15, 1), "CLOSED")],
)
def test_deadline_boundary(now, verdict):
    assert one(student_b(), snapshot_b(), TODAY[2], now).verdict == verdict


def test_unclear_deadline_is_never_recommended():
    offering = offerings("221135")[0]
    result = one(student_a(), snapshot_a(), offering, datetime(2026, 12, 17, 12))
    assert result.verdict == "CHECK_NEEDED" and result.apply_close_at is None


def test_finished_activity_with_unknown_deadline_is_closed():
    assert one(student_a(), snapshot_a(), offerings("221135")[0], NOW).verdict == "CLOSED"


def test_unknown_student_information_asks_instead_of_excluding():
    result = one(student_b(grade=None, registered_semesters=None), snapshot_b(), TODAY[2])
    assert result.verdict == "CHECK_NEEDED"
    assert any("내 학년" in c for c in result.to_confirm)


def test_registered_semesters():
    assert one(student_b(registered_semesters=4), snapshot_b(), TODAY[2]).verdict == "NOT_FIT"


def test_guessed_category_needs_check():
    result = one(student_b(), snapshot_b(), TODAY[2], code_basis="guess")
    assert result.verdict == "CHECK_NEEDED" and any("270-4833" in c for c in result.to_confirm)


def test_already_counted_activity():
    snapshot = snapshot_b()
    snapshot.points = [PointRecord(point_id="p", category="취업지원프로그램", points=20, status="submitted", offering_id=TODAY[2].offering_id)]
    assert one(student_b(), snapshot, TODAY[2]).verdict == "NOT_FIT"


@pytest.mark.parametrize(
    "organizer, hours, verdict",
    [("학생취업진로처 취업진로지원과", 3, "RECOMMEND"), ("전자공학부", 3, "CHECK_NEEDED"), ("전자공학부", 8, "RECOMMEND"), ("전자공학부", None, "CHECK_NEEDED")],
)
def test_interview_education_from_career_office_counts_once(organizer, hours, verdict):
    snapshot = snapshot_b()
    item = next(i for i in snapshot.belt_items if "면접기초" in i.name)
    item.reflected = item.details[0].met = False
    item.details[0].short = "1건"
    result = one(student_b(), snapshot, TODAY[2], activity_code="INTERVIEW_BASIC", code_basis="rule", organizer=organizer, total_hours=hours)
    assert result.verdict == verdict and result.fills.kind == "required"


def test_choose_one_session():
    sessions = [Session(date=date(2027, 1, d), start=time(15), end=time(17)) for d in (12, 14)]
    student = student_b(events=[EventEntry(start=datetime(2027, 1, 12, 9), end=datetime(2027, 1, 12, 18))])
    assert one(student, snapshot_b(), TODAY[2], sessions=sessions, attendance_rule="choose_one").verdict == "RECOMMEND"
    assert one(student, snapshot_b(), TODAY[2], sessions=sessions, attendance_rule="all").verdict == "NOT_FIT"


def test_similar_name_without_points_is_not_shown():
    changes = dict(activity_code="JOB_SKILL", code_basis="guess", claimed_points=Extracted[float]())
    assert one(student_b(), snapshot_b(), TODAY[2], **changes).verdict == "NOT_FIT"
    # 포스터를 읽지 못했으면 없다고 단정하지 않는다.
    assert one(student_b(), snapshot_b(), TODAY[2], **changes, unread=True).verdict == "CHECK_NEEDED"


def test_old_survey_without_deadline_is_closed():
    survey = TODAY[5]
    assert survey.kind == "survey"
    unknown = Extracted[datetime]()
    assert one(student_a(), snapshot_a(), survey, apply_close_at=unknown).verdict == "REFERENCE"
    assert one(student_a(), snapshot_a(), survey, apply_close_at=unknown, posted_at=date(2026, 12, 7)).verdict == "CLOSED"


@pytest.mark.parametrize(("quote", "check"), [("3학년 이상", "pass"), ("3, 4학년", "unknown")])
def test_fifth_year_students_are_not_shut_out(quote, check):
    """5년제 학과의 5학년. '3학년 이상'이면 되고, '3, 4학년'이면 공지에서 확인하게 한다."""
    offering = next(o for o in TODAY if "취업실전3" in o.name)
    rule = offering.eligibility.model_copy(update={"grades": [3, 4], "quote": quote, "min_registered_semesters": None, "if_short": ""})
    assert one(student_a(grade=5), snapshot_a(), offering.model_copy(update={"eligibility": rule})).checks.eligibility == check


def test_graduating_students_are_asked():
    rule = TODAY[2].eligibility.model_copy(update={"exclude_graduating": True})
    assert one(student_b(), snapshot_b(), TODAY[2], eligibility=rule).verdict == "RECOMMEND"
    assert one(student_b(grade=4), snapshot_b(), TODAY[2], eligibility=rule).verdict == "CHECK_NEEDED"


def test_unknown_total_is_check_needed():
    result = one(student_a(), build_snapshot([], NOW), TODAY[3])
    assert result.verdict == "CHECK_NEEDED"


def test_order_puts_required_before_elective_and_total():
    results = match(student_b(), snapshot_b(), TODAY, NOW)
    assert [r.verdict for r in results][:3] == ["RECOMMEND"] * 3
    assert [r.verdict for r in results] == sorted((r.verdict for r in results), key=["RECOMMEND", "CHECK_NEEDED", "REFERENCE", "NOT_FIT", "CLOSED"].index)


def test_unconfirmed_points_are_not_recommended():
    points = Extracted[float](value=20, state="check", note="점수가 여러 개로 적혀 있습니다.")
    assert one(student_b(), snapshot_b(), TODAY[2], claimed_points=points).verdict == "CHECK_NEEDED"
