"""버튼을 번호로 눌러 보는 명령."""

import pytest

from agent.follow import FileServices, follow, say_score
from agent.requirements import requirement_status

from .test_semester_flow import NAME, D, belt_only, course, excel, row, student_b


def play(services, *answers, now=D(2026, 9, 25, 9)):
    said, left = [], list(answers)
    follow(student_b(), belt_only(D(2026, 9, 1)), [course()], services, now, ask=lambda _: left.pop(0) if left else "", say=said.append)
    return "\n".join(said)


def test_from_choosing_to_approval(tmp_path):
    path = tmp_path / "local" / "tasks.json"
    said = play(FileServices(path), "1", "1", "2026-10-12", "1")
    assert "아직 신청된 것은 아니에요" in said and "승인 대기 +30점, 모두 승인되면 150점 남음" in said
    # 껐다 켜도 이어진다.
    again = play(FileServices(path), "1", now=D(2026, 10, 25, 9))
    assert "포인트가 들어왔나요?" in again and "들어왔다고 표시 +30점" in again


def test_dropping_offers_undo_and_wrong_input_is_asked_again():
    said = play(FileServices(None), "1", "2", "1", "99", "2026-13-40", "안녕")
    assert "할 일에서 뺀 활동이에요." in said and "되돌렸어요." in said
    assert "없는 날짜예요." in said and said.count("앞에 적힌 번호나") == 2


def test_broken_file_says_what_to_do(tmp_path):
    path = tmp_path / "tasks.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="지우고 다시"):
        FileServices(path)


def test_score_separates_confirmed_and_waiting():
    lines = say_score(requirement_status(student_b(), excel(D(2026, 10, 20), row("2026-10-12", "신청", name=NAME))))
    assert lines[1] == "  선택 120/300점 (승인 대기 +30점, 모두 승인되면 150점 남음)" and "남음" not in lines[2]
