import json
import os
import subprocess
import sys
from pathlib import Path

from agent.contracts import JumpSnapshot, Student

ROOT = Path(__file__).parent.parent


def test_example_students_match_the_contract():
    files = sorted((ROOT / "examples" / "students").glob("*.json"))
    assert len(files) == 2
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        Student(**data["student"]), JumpSnapshot(**data["snapshot"])


def test_agent_runs_every_scenario():
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    done = subprocess.run([sys.executable, "-m", "agent", "run"], cwd=ROOT, env=env, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "일정 6개" in text and "첨부 읽기 - 큰사람포인트 정보를 찾지 못했습니다." in text
    assert "12월 27일(일)에서 1월 3일(일)로 늦춰졌습니다." in text and "내 일정과 겹칩니다: 1/8(금) 아르바이트." in text


def test_demo_runs():
    done = subprocess.run([sys.executable, "-m", "agent", "demo"], cwd=ROOT, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "추천  취업실전3(면접)" in text and "추천  겨울방학!" in text
