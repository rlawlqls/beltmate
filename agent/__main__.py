"""명령줄에서 확인하기.

python -m agent demo
python -m agent status 벨트이수현황.xlsx 포인트승인내역.xlsx --current BLUE --target RED
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .contracts import JumpSnapshot, Notice, RequirementStatus, Student
from .jump_excel import JumpExcelError, build_snapshot
from .llm import model_from_env
from .pipeline import Overview, overview, read_notices, select
from .requirements import requirement_status
from .tasks import MemoryStore

EXAMPLES = Path(__file__).parent.parent / "examples"
BELTS = ["WHITE", "YELLOW", "BLUE", "RED", "ORANGE"]
MARKS = {"done": "완료", "waiting": "대기", "missing": "남음", "unknown": "확인"}
VERDICTS = {"RECOMMEND": "추천", "CHECK_NEEDED": "확인 필요", "REFERENCE": "참고", "NOT_FIT": "제외", "CLOSED": "마감"}


def show_status(status: RequirementStatus) -> None:
    total = f"{status.total.earned:g}" if status.total.earned is not None else "충족" if status.total.need == 0 else "모름"
    print(f"\n[{status.belt}] 필수 {status.summary.required_done}/{status.summary.required_total}"
          f" · 선택 {status.elective.earned:g}/{status.elective.min:g} · 총점 {total}/{status.total.min:g}"
          + (" · 모두 채움" if status.complete else ""))
    for item in status.items:
        if item.status != "done":
            p = item.progress
            print(f"  {MARKS[item.status]}  {item.name} ({p.have:g}/{p.need:g}{p.unit}) - {item.note or item.how}")
    if status.elective.need:
        print(f"  남음  선택 점수 {status.elective.need:g}점")
    if status.total.need:
        print(f"  남음  총점 {status.total.need:g}점")
    for note in status.to_confirm:
        print(f"  참고  {note}")


def show_overview(result: Overview) -> None:
    show_status(result.status)
    print("\n활동")
    for match in result.matches:
        if match.verdict in ("NOT_FIT", "CLOSED"):
            continue
        print(f"  {VERDICTS[match.verdict]}  {match.name}")
        for line in match.reasons:
            print(f"        {line}")
        for line in match.warnings:
            print(f"        주의: {line}")
        for line in match.to_confirm:
            print(f"        확인: {line}")
    hidden = [m for m in result.matches if m.verdict in ("NOT_FIT", "CLOSED")]
    for match in hidden:
        print(f"  {VERDICTS[match.verdict]}  {match.name} - {match.reasons[0] if match.reasons else ''}")


def demo(now: datetime) -> None:
    rows = json.loads((EXAMPLES / "notices" / "notices.json").read_text(encoding="utf-8"))
    offerings = [o for e in read_notices([Notice(**r) for r in rows], model=model_from_env()) for o in e.offerings]
    print(f"기준 시각 {now:%Y-%m-%d %H:%M} · 공지 {len(rows)}건에서 활동 {len(offerings)}개를 읽었습니다.")
    for path in sorted((EXAMPLES / "students").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        student, snapshot, store = Student(**data["student"]), JumpSnapshot(**data["snapshot"]), MemoryStore()
        print(f"\n{'=' * 60}\n{data['label']}")
        result = overview(student, snapshot, offerings, store, now)
        show_overview(result)
        best = next((m for m in result.matches if m.verdict == "RECOMMEND"), None)
        if best:
            select(student, snapshot, next(o for o in offerings if o.offering_id == best.offering_id), store, now)
            print(f"\n고른 활동: {best.name}\n새로 생긴 할 일")
            for task in store.list_tasks(student.student_id):
                due = f"{task.due_at:%m/%d %H:%M}까지" if task.due_at else "기한 확인 필요"
                print(f"  {task.title} · {due} · {task.reason}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m agent")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("demo", help="예시 공지와 가상 학생으로 ①~④를 실행")
    show.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    read = commands.add_parser("status", help="JUMP 엑셀로 남은 요건 보기")
    read.add_argument("files", nargs="+", type=Path)
    read.add_argument("--current", choices=["NONE", *BELTS], default="NONE")
    read.add_argument("--target", choices=BELTS, required=True)
    read.add_argument("--grade", type=int)
    args = parser.parse_args()
    if args.command == "demo":
        demo(args.now)
        return 0
    try:
        snapshot = build_snapshot([f.read_bytes() for f in args.files], datetime.now().replace(microsecond=0), args.current)
    except (JumpExcelError, OSError) as error:
        print(f"파일을 읽지 못했습니다: {error}", file=sys.stderr)
        return 1
    student = Student(student_id="local", grade=args.grade, current_belt=args.current, target_belt=args.target)
    show_status(requirement_status(student, snapshot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
