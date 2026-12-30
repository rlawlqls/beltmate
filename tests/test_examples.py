import json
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


def test_demo_runs():
    done = subprocess.run([sys.executable, "-m", "agent", "demo"], cwd=ROOT, capture_output=True, timeout=60)
    text = done.stdout.decode("utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    assert "추천  취업실전3(면접)" in text and "추천  겨울방학!" in text
