import json
import os
import subprocess
import sys
from pathlib import Path

from agent.contracts import JumpSnapshot, Student
from agent.start import start

ROOT = Path(__file__).parent.parent
# 빈 값을 먼저 넣어 두면 .env의 키를 쓰지 않는다. 테스트가 실제 모델을 불러 한도를 쓰는 일을 막는다.
NO_KEYS = {**os.environ, "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": ""}


def test_example_students_match_the_contract():
    files = sorted((ROOT / "examples" / "students").glob("*.json"))
    assert len(files) == 3
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        Student(**data["student"]), JumpSnapshot(**data["snapshot"])


def test_agent_runs_every_scenario():
    done = subprocess.run([sys.executable, "-m", "agent", "run"], cwd=ROOT, env=NO_KEYS, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "AI 키가 없어" in text and "일정 6개" in text and "첨부 읽기 - 큰사람포인트 정보를 찾지 못했습니다." in text
    assert "12월 27일(일)에서 1월 3일(일)로 늦춰졌습니다." in text and "내 일정과 겹칩니다: 1/8(금) 아르바이트." in text


def _talk(*args, **env):
    done = subprocess.run([sys.executable, "-m", "agent", "talk", *(args or ["--example"])], cwd=ROOT, env={**NO_KEYS, **env}, capture_output=True, timeout=60)
    return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8", "replace")


def test_talk_compares_rounds_and_names_the_role():
    code, text, error = _talk()
    assert code == 0, error
    assert "필수 1개: 면접 심화교육" in text and "2차 어떠세요? 시간이 되는 회차 중 가장 빨라요." in text
    assert "이미 들음 · 2026년 동계 입사지원서 작성법 집중교육 기초과정" in text


def test_talk_uses_my_schedule_and_taste():
    code, text, error = _talk("--example", "--busy", "2027-01-08 09:00~12:00 병원")
    assert code == 0 and "3차 어떠세요? 시간이 되는 회차가 이것뿐이에요." in text, error
    code, text, error = _talk("--example", "--avoid", "FRI")
    assert code == 0 and "3차 어떠세요? 말씀하신 취향(금요일 제외)에 맞춰 골랐어요." in text, error
    assert _talk("--busy", "내일 오후")[0] == 2


def test_talk_uses_what_i_answered_at_the_start(tmp_path):
    path = tmp_path / "profile.json"
    answers = iter(["BLUE", "RED", "4", "7", "재학", "공과대학", "컴퓨터인공지능학부", "아니요", "아니요", "아니요", ""])
    start(ask=lambda _: next(answers), say=lambda _: None, path=path)
    code, text, error = _talk("--busy", "2027-01-07 13:00~17:00 아르바이트", BELTMATE_PROFILE=str(path))
    assert code == 0, error
    assert "내 정보 · 목표 RED" in text and "JUMP 엑셀이 없어" in text and "2차 어떠세요?" in text


def test_demo_runs():
    done = subprocess.run([sys.executable, "-m", "agent", "demo"], cwd=ROOT, env=NO_KEYS, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "추천  취업실전3(면접)" in text and "추천  겨울방학!" in text
