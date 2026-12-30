"""JUMP 승인내역에서 전에 들은 활동을 찾는다."""

import pytest

from agent.extract import extract
from agent.match import match, taken

from .helpers import NOW, notices, record, rounds_notice, snapshot_a, snapshot_b, student_b


def test_unmet_required_activity_stays_required_after_taking_it_once():
    snapshot = snapshot_b()
    snapshot.points = [record("2026년 하계 면접 심화교육(2차)")]
    result = match(student_b(current_belt="BLUE", target_belt="RED"), snapshot, extract(rounds_notice()).offerings, NOW)[0]
    assert result.role == "required" and result.taken and result.verdict == "RECOMMEND"


@pytest.mark.parametrize(
    "name, submitted, before, counted",
    [
        ("면접 심화교육(1차)", "2027-01-08", 0, True),  # 이 활동의 포인트를 이미 신청했다
        ("면접 심화교육(2차)", "2027-01-08", 1, False),  # 다른 차수를 들었다
        ("2026년 하계 면접 심화교육(1차)", "2026-07-14", 1, False),
        ("면접 기초교육(1차)", "2026-07-14", 0, False),
        ("심화", "2026-07-14", 0, False),
    ],
)
def test_finds_the_same_activity_in_jump_records(name, submitted, before, counted):
    snapshot = snapshot_a()
    snapshot.points = [record(name, submitted)]
    first = extract(rounds_notice()).offerings[0]
    found, now_counted = taken(snapshot, first)
    assert (len(found), now_counted) == (before, counted)


def test_numbered_courses_and_yearly_surveys_are_different():
    offerings = extract(notices()["221621"]).offerings
    snapshot = snapshot_b()
    snapshot.points = [record("취업실전3(면접)")]
    assert [bool(taken(snapshot, o)[0]) for o in offerings] == [False, False, True]
    survey = offerings[0].model_copy(update={"kind": "survey", "name": "2026학년도 교육과정 만족도 조사"})
    snapshot.points = [record("2025학년도 교육과정 만족도 조사", "2025-12-08")]
    assert taken(snapshot, survey) == ([], False)
