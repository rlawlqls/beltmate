import pytest

from agent.jump_excel import JumpExcelError, build_snapshot
from agent.requirements import fills_of, requirement_status

from .helpers import NOW, belt_xlsx, blue_xlsx, points_xlsx, snapshot_a, snapshot_b, student_a, student_b, white_xlsx, xlsx


def item(status, item_id):
    return next(i for i in status.items if i.item_id == item_id)


def test_reads_jump_result_as_is():
    status = requirement_status(student_b(), snapshot_b())
    assert (status.belt, status.data_origin) == ("BLUE", "excel")
    assert (status.summary.required_done, status.summary.required_total) == (8, 8)
    assert (status.elective.earned, status.elective.min, status.elective.need) == (120, 300, 180)
    assert status.total.need == 0
    assert not status.complete


def test_missing_items_come_first_with_progress():
    status = requirement_status(student_a(), snapshot_a())
    assert [i.status for i in status.items] == ["missing", "missing", "done", "done"]
    book = item(status, "WHITE.BOOK")
    assert (book.progress.have, book.progress.need, book.progress.short) == (1, 3, 2)
    assert (status.total.earned, status.total.need) == (80, 120)


def test_one_method_is_enough_for_an_item():
    language = item(requirement_status(student_b(), snapshot_b()), "BLUE.LANG")
    assert language.status == "done"
    assert [option.met for option in language.options] == [False, True]


def test_total_met_but_elective_short_is_not_complete():
    status = requirement_status(student_b(), snapshot_b(elective_short="5점"))
    assert status.total.need == 0 and status.elective.need == 5 and not status.complete


def test_elective_met_but_total_short_is_not_complete():
    snapshot = build_snapshot([blue_xlsx(elective_short="", total_short="40점")], NOW, "YELLOW")
    status = requirement_status(student_b(), snapshot)
    assert status.elective.need == 0 and status.total.need == 40 and not status.complete


def test_complete_only_when_all_three_are_met():
    snapshot = build_snapshot([blue_xlsx(elective_short="")], NOW, "YELLOW")
    assert requirement_status(student_b(), snapshot).complete


def test_red_elective_is_cumulative():
    data = belt_xlsx([], ("선택 항목 중 300점 취득(누적 600)", "600점", "120점", [("직무역량 심화교육", 480)]), ("1650점", ""))
    status = requirement_status(student_b(target_belt="RED", current_belt="BLUE"), build_snapshot([data], NOW, "BLUE"))
    assert (status.elective.earned, status.elective.min, status.elective.need) == (480, 600, 120)


def test_previous_belt_is_shown_first():
    status = requirement_status(student_b(current_belt="WHITE"), build_snapshot([blue_xlsx()], NOW))
    assert (status.belt, status.target_belt) == ("YELLOW", "BLUE")
    viewed = requirement_status(student_b(current_belt="WHITE"), build_snapshot([blue_xlsx()], NOW), "BLUE")
    assert viewed.blocked_by == ["YELLOW"]


def test_every_approved_point_counts_for_total_but_only_listed_ones_for_elective():
    points = points_xlsx(
        [
            ("교육이수", "직무역량 심화교육", "데이터 기초", "2026-09-02", 30, "승인", "2026-09-03"),
            ("단체활동", "교내외 단체활동 참가", "학부 MT 참여", "2026-06-05", 10, "승인", "2026-06-05"),
            ("교육이수", "직무역량 심화교육", "클라우드 기초", "2026-12-20", 30, "반려", ""),
            ("교육이수", "직무역량 심화교육", "데이터 분석", "2026-12-29", 30, "신청", ""),
        ]
    )
    status = requirement_status(student_b(), build_snapshot([points], NOW), "BLUE")
    assert status.data_origin == "calculated"
    assert status.elective.earned == 30
    assert status.total.earned == 40


def test_calculated_items_wait_for_jump():
    points = points_xlsx([("취업지원프로그램", "취업스킬 집중교육", "면접 집중교육(기초1차)", "2026-09-14", 30, "승인", "2026-09-14")])
    status = requirement_status(student_b(), build_snapshot([points], NOW), "BLUE")
    # 취업진로지원과 면접 교육은 한 번 들으면 채워지지만, JUMP 반영을 보기 전에는 done이 아니다.
    assert item(status, "BLUE.INTERVIEW").status == "waiting"
    assert status.summary.required_done == 0 and not status.complete


def test_approved_but_not_reflected():
    points = points_xlsx([("기업탐방", "기업탐방", "우수기업탐방", "2026-12-20", 15, "승인", "2026-12-22")])
    status = requirement_status(student_b(), build_snapshot([blue_xlsx(field_done=False), points], NOW, "YELLOW"))
    field = item(status, "BLUE.FIELD")
    assert field.status == "waiting" and "반영되지 않았습니다" in field.note


def test_total_follows_jump_when_the_point_list_is_short():
    """승인내역에 빠진 점수가 있어도 '40 / 1,100점, 다 채움'처럼 어긋나게 보이지 않는다."""
    points = points_xlsx([("단체활동", "교내외 단체활동 참가", "학부 MT 참여", "2026-06-05", 10, "승인", "2026-06-05")])
    said = lambda short: requirement_status(student_b(), build_snapshot([blue_xlsx(total_short=short), points], NOW, "YELLOW"))
    full, lacking = said(""), said("200점")
    assert (full.total.earned, full.total.need) == (None, 0)
    assert (lacking.total.earned, lacking.total.need) == (900, 200)
    assert any("총점은 JUMP에서 1,100점을 채웠지만" in line for line in full.to_confirm)
    assert not any("추정해 더했습니다" in line for line in [*full.to_confirm, *lacking.to_confirm])


def test_books_are_added_to_total():
    points = points_xlsx([("특강", "교내 특강", "개발 특강", "2026-11-19", 10, "승인", "2026-11-19")])
    snapshot = build_snapshot([white_xlsx(), points], NOW, "NONE")
    assert (snapshot.book_count, snapshot.total_points, snapshot.total_is_estimate) == (1, 25, True)
    assert build_snapshot([white_xlsx(), points], NOW, "NONE", book_points=20).total_points == 30


def test_orange_counts_points_from_march_2026():
    points = points_xlsx(
        [
            ("멘토링", "교내 멘토링", "재학생-졸업생 멘토링", "2026-02-27", 10, "승인", "2026-02-28"),
            ("멘토링", "교내 멘토링", "재학생-졸업생 멘토링", "2026-03-01", 10, "승인", "2026-03-01"),
        ]
    )
    status = requirement_status(student_b(grade=4, target_belt="ORANGE"), build_snapshot([points], NOW))
    assert status.elective.earned == 10 and status.total.earned == 10


@pytest.mark.parametrize(
    "rows, expected",
    [
        ([("외국어능력", "(영어) OPIc", "OPIc IM3", "2026-06-18", 80, "승인", "2026-06-18")], "waiting"),
        # 점수만 있으면 등급을 확정하지 않는다.
        ([("외국어능력", "(영어) TOEIC", "영어", "2026-06-18", 70, "승인", "2026-06-18")], "unknown"),
        # 같은 시험은 오른 만큼만 추가되므로 60점 + 10점 = 4등급 추정.
        ([("외국어능력", "(영어) TOEIC", "영어", "2025-01-01", 60, "승인", "2025-01-01"), ("외국어능력", "(영어) TOEIC", "영어", "2026-01-01", 10, "승인", "2026-01-01")], "unknown"),
        ([("외국어능력", "(영어) TOEIC", "영어", "2026-06-18", 60, "승인", "2026-06-18")], "missing"),
    ],
)
def test_language_level(rows, expected):
    status = requirement_status(student_b(), build_snapshot([points_xlsx(rows)], NOW), "BLUE")
    assert item(status, "BLUE.LANG").status == expected


def test_difference_from_jump_is_reported_and_jump_wins():
    points = points_xlsx([("교육이수", "직무역량 심화교육", "빅데이터", "2026-09-02", 30, "승인", "2026-09-03")])
    status = requirement_status(student_b(), build_snapshot([blue_xlsx(), points], NOW, "YELLOW"))
    assert status.elective.earned == 120
    assert any("JUMP를 따릅니다" in note for note in status.to_confirm)


def test_same_activity_helps_students_differently():
    short_of_total = requirement_status(student_a(), snapshot_a())
    short_of_elective = requirement_status(student_b(), snapshot_b())
    assert [f.kind for f in fills_of(short_of_total, "HAPPY_GROUP", 20)] == ["total"]
    assert fills_of(short_of_elective, "HAPPY_GROUP", 20) == []
    assert [f.kind for f in fills_of(short_of_elective, "JOB_COURSE", 20)] == ["elective"]


def test_unknown_total_is_not_guessed():
    status = requirement_status(student_b(), build_snapshot([], NOW), "BLUE")
    assert status.total.earned is None and status.total.need is None


@pytest.mark.parametrize("data", [b"not excel", xlsx([["아무", "표"]]), belt_xlsx([], None, ("777점", ""))])
def test_wrong_files_are_rejected(data):
    with pytest.raises(JumpExcelError):
        build_snapshot([data], NOW)


def test_unknown_approval_word_is_not_guessed():
    points = points_xlsx([("특강", "교내 특강", "특강", "2026-12-01", 10, "보류", "")])
    record = build_snapshot([points], NOW).points[0]
    assert (record.status, record.status_text) == ("unknown", "보류")
