import json
import os
import subprocess
import sys
from pathlib import Path

from agent.contracts import JumpSnapshot, Student

ROOT = Path(__file__).parent.parent
# 빈 값을 먼저 넣어 두면 .env의 키를 쓰지 않는다. 테스트가 실제 모델을 불러 한도를 쓰는 일을 막는다.
NO_KEYS = {**os.environ, "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": ""}


def test_example_students_match_the_contract():
    files = sorted((ROOT / "examples" / "students").glob("*.json"))
    assert len(files) == 2
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        Student(**data["student"]), JumpSnapshot(**data["snapshot"])


def test_agent_runs_every_scenario():
    done = subprocess.run([sys.executable, "-m", "agent", "run"], cwd=ROOT, env=NO_KEYS, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "AI 키가 없어" in text and "일정 6개" in text and "첨부 읽기 - 큰사람포인트 정보를 찾지 못했습니다." in text
    assert "12월 27일(일)에서 1월 3일(일)로 늦춰졌습니다." in text and "내 일정과 겹칩니다: 1/8(금) 아르바이트." in text


def test_demo_runs():
    done = subprocess.run([sys.executable, "-m", "agent", "demo"], cwd=ROOT, env=NO_KEYS, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "추천  취업실전3(면접)" in text and "추천  겨울방학!" in text
