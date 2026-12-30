"""처음 시작할 때 묻는 것."""

import pytest

from agent.start import read_profile, start

from .helpers import blue_xlsx

ANSWERS = ["없음", "2", "1", "2학기", "재학", "공과대학", "컴퓨터인공지능학부, 경영학과", "아니요", "아니요", "아니요"]


def run(path, answers):
    left, said = iter(answers), []
    return start(ask=lambda text: said.append(text) or next(left), say=said.append, path=path), "\n".join(said)


def test_first_answers_are_saved_and_kept(tmp_path):
    path, excel = tmp_path / "local" / "profile.json", tmp_path / "이수 현황.xlsx"
    excel.write_bytes(blue_xlsx())
    saved, said = run(path, [*ANSWERS, f'& "{excel}"', "없는파일.xlsx", ""])
    me = saved.student
    assert (me.current_belt, me.target_belt, me.grade, me.registered_semesters, me.enrollment) == ("NONE", "YELLOW", 1, 2, "enrolled")
    assert me.majors == ["컴퓨터인공지능학부", "경영학과"] and me.extra_semester is False and me.international is False
    assert saved.files == [str(excel.resolve())] and "찾지 못했어요" in said and "이 컴퓨터에만" in said
    assert read_profile(path) == saved
    again, _ = run(path, ["", "", "2", *[""] * 8])  # 학년만 바꾼다
    assert again.student == me.model_copy(update={"grade": 2}) and again.files == saved.files


def test_required_answers_are_asked_again_and_others_can_be_skipped(tmp_path):
    saved, said = run(tmp_path / "p.json", ["", "BLUE", "WHITE", "RED", "5", "3", "", "재학", *[""] * 5, ""])
    me = saved.student
    assert (me.current_belt, me.target_belt, me.grade) == ("BLUE", "RED", 3)  # 이미 가진 벨트와 없는 학년은 받지 않는다
    assert me.registered_semesters is None and me.college == "" and me.international is None
    assert "꼭 필요한 정보예요" in said and "다시 적어 주세요" in said


def test_broken_profile_says_what_to_do(tmp_path):
    path = tmp_path / "p.json"
    assert read_profile(path) is None
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="다시 시작해 주세요"):
        read_profile(path)
