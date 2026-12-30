"""내 컴퓨터에만 있는 실제 JUMP 엑셀과 맞는지 확인한다. 자료가 없으면 건너뛴다.

BELTMATE_LOCAL_DATA에 엑셀 폴더를 지정한다. 엑셀과 기대값 파일(expected.json)은 저장소에 올리지 않는다.
"""

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from agent.contracts import Student
from agent.jump_excel import build_snapshot
from agent.requirements import requirement_status

FOLDER = os.environ.get("BELTMATE_LOCAL_DATA")
pytestmark = pytest.mark.skipif(not FOLDER, reason="BELTMATE_LOCAL_DATA가 없습니다")


def test_real_jump_files():
    folder = Path(FOLDER)
    files = [*folder.glob("벨트 취득 이수 현황*.xlsx"), *folder.glob("포인트 승인내역*.xlsx")]
    expected = json.loads((Path(__file__).parent.parent / "local" / "expected.json").read_text(encoding="utf-8"))
    snapshot = build_snapshot([f.read_bytes() for f in files], datetime(2026, 12, 30, 15))
    assert snapshot.total_points == expected["total"]
    student = Student(student_id="local", grade=4, current_belt="BLUE", target_belt="RED")
    for belt, (done, elective, need, missing) in expected["belts"].items():
        status = requirement_status(student, snapshot, belt)
        assert (status.summary.required_done, status.elective.earned, status.elective.need) == (done, elective, need), belt
        assert sorted(i.item_id for i in status.items if i.status != "done") == sorted(missing), belt
        assert not any("승인내역 계산은" in note for note in status.to_confirm), belt
