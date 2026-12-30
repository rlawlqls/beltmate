import pytest

from agent.rules import _load, activities, belt_by_total, belts_before, classify_point


def test_belt_codes_exist_and_do_not_overlap():
    for rule in _load("belts.json")["belts"].values():
        required = {code for item in rule["required"] for code in item["codes"]}
        elective = set(rule["elective"])
        assert required | elective <= set(activities()) 
        # 같은 활동을 필수와 선택에 두 번 계산하지 않는다.
        assert not required & elective


def test_alias_codes_exist():
    assert {rule["code"] for rule in _load("aliases.json")["point_rules"]} <= set(activities())


@pytest.mark.parametrize(
    "current, target, expected",
    [
        ("NONE", "WHITE", []),
        ("WHITE", "BLUE", ["YELLOW"]),
        ("NONE", "RED", ["WHITE", "YELLOW", "BLUE"]),
        ("BLUE", "RED", []),
        ("NONE", "ORANGE", []),
    ],
)
def test_belts_before(current, target, expected):
    assert belts_before(current, target) == expected


def test_belt_is_found_by_total():
    assert [belt_by_total(n) for n in (200, 550, 1100, 1650, 400, 999)] == ["WHITE", "YELLOW", "BLUE", "RED", "ORANGE", None]


@pytest.mark.parametrize(
    "row, code",
    [
        (("멘토링", "교내 멘토링", "2026년 상반기 재학생-졸업생 온라인멘토링", 10), "MENTOR_GRADUATE"),
        (("멘토링", "교내 멘토링", "2학기 재학생 멘토링 박람회(11차)", 20), "MENTOR_PEER_FAIR"),
        (("교육이수", "직무역량 심화교육", "데이터 기초", 30), "JOB_SKILL"),
        (("교육이수", "NCS/기업직무적성검사교육", "동계 NCS 집중교육", 30), "NCS_EDU"),
        (("심리검사", "NCS/기업직무적성검사", "모의고사", 20), "NCS_TEST"),
        (("심리검사", "적성검사", "직업심리검사", 10), "TEST_APTITUDE"),
        (("취업지원프로그램", "취업박람회/설명회", "취업박람회(은행상담)", 5), "JOB_BRIEFING"),
        (("취업지원프로그램", "취업박람회/설명회", "취업박람회(JOB FAIR)", 10), "JOB_FAIR"),
        (("취업지원프로그램", "취업스킬 집중교육", "입사지원서 클리닉(11월)", 10), "RESUME_CLINIC"),
        (("취업지원프로그램", "취업스킬 집중교육", "면접 집중교육(기초1차)", 30), "INTERVIEW_BASIC"),
        (("특강", "교내 특강", "명사 초청 특강", 20), "LECT_GUEST"),
        (("특강", "교내 특강", "언어교육부 외국어 강좌 특강", 10), "LECT_CAMPUS"),
        (("단체활동", "교내외 단체활동 참가", "경영학부 MT 참여", 10), "DEPARTMENT_EVENT"),
        (("단체활동", "교내외 단체활동 참가", "토크콘서트 사전 수요조사", 10), "SURVEY"),
        (("공모전", "공모전 및 대회", "전국 대회", 40), "CONTEST_NATIONAL"),
        (("새 항목", "", "", 10), "OTHER"),
    ],
)
def test_point_names_are_classified(row, code):
    assert classify_point(*row) == code
