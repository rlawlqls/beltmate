"""처음에 입력한 내 정보로 신청 조건을 판단한다."""

import pytest

from agent.contracts import Student
from agent.profile import QUESTIONS, settle, unanswered

ME = dict(
    student_id="s", target_belt="RED", current_belt="BLUE", grade=3, registered_semesters=6, enrollment="enrolled", college="공과대학",
    majors=["컴퓨터인공지능학부", "경영학과"], extra_semester=False, graduating=False, international=False,
)


def me(**changes) -> Student:
    return Student(**{**ME, **changes})


@pytest.mark.parametrize(
    "condition, answer",
    [
        ("초과학기 제외, 휴학생 제외, 대학원생 제외", "pass"),
        ("제외 대상: 초과학기, 휴학생, 대학원생", "pass"),
        ("초과학기, 휴학생 제외", "pass"),
        ("재학생, 휴학생 제외", "pass"),
        ("재학생 및 졸업생, 대학원생", "pass"),
        ("졸업생, 수료생, 졸업유예생 신청 불가", "pass"),
        ("외국인 유학생 대상", "fail"),
        ("대학원생 대상", "fail"),
        ("공과대학, 자연과학대학 재학생", "pass"),
        ("공대 학생", "pass"),
        ("자연과학대학 재학생", "fail"),
        ("경영학과 학생", "pass"),
        ("간호학과 재학생만", "fail"),
        ("성적 2.75 이상인 학생", None),
        ("이공계 전공자이면서 항공정비 분야 취업 희망자", None),
        ("이공계전공자", None),
        ("우리 대학 재학생", None),
        ("비전공자", None),
        ("재학생, 성적 2.75 이상", None),
    ],
)
def test_settles_only_what_is_clear(condition, answer):
    assert settle(me(), condition)[0] == answer


def test_asks_only_about_the_part_i_did_not_answer():
    answer, left = settle(me(), "제외 대상: 졸업생, 수료생, 휴학생, 마지막 학기자 • 교과목 ‘현장학습1’ 기 수강자")
    assert answer is None and left == "제외 대상: 교과목 ‘현장학습1’ 기 수강자"


@pytest.mark.parametrize(
    "changes, condition, answer",
    [
        (dict(international=True), "외국인 유학생 대상", "pass"),
        (dict(international=None), "외국인 유학생 대상", None),
        (dict(enrollment="leave"), "초과학기 제외, 휴학생 제외", "fail"),
        (dict(extra_semester=True), "초과학기 학생 제외", "fail"),
        (dict(extra_semester=None, registered_semesters=9), "초과학기 제외", None),  # 5년제일 수 있다
        (dict(graduating=True), "졸업생, 수료생 제외", None),
        (dict(college=""), "자연과학대학 재학생", None),
        (dict(majors=[]), "간호학과 재학생", None),
        (dict(college="의과대학"), "수의대 재학생", "fail"),
        (dict(college="농업생명과학대학"), "농생대 학생", "pass"),
    ],
)
def test_follows_my_answers(changes, condition, answer):
    assert settle(me(**changes), condition)[0] == answer


def test_first_questions_fit_the_student_form():
    assert {q.field for q in QUESTIONS} <= set(Student.model_fields)
    assert unanswered(me()) == []
    assert {q.field for q in unanswered(Student(student_id="s", target_belt="RED"))} >= {"grade", "enrollment", "college", "majors", "international"}
