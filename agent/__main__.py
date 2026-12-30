"""명령줄에서 확인하기.

python -m agent demo
python -m agent run
python -m agent poster
python -m agent status 벨트이수현황.xlsx 포인트승인내역.xlsx --current BLUE --target RED
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

from .contracts import AgentRun, EventEntry, JumpSnapshot, Notice, RequirementStatus, Student
from .fetch import FetchError, load
from .jump_excel import JumpExcelError, build_snapshot
from .llm import ModelError, load_env, model_from_env
from .pipeline import Overview, overview, read_notices, select
from .readers import read_file
from .requirements import requirement_status
from .runner import on_change, on_notice, on_select
from .tasks import MemoryStore
from .tools import MemoryServices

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


def _example(*parts: str):
    return json.loads(EXAMPLES.joinpath(*parts).read_text(encoding="utf-8"))


def demo(now: datetime) -> None:
    rows = _example("notices", "notices.json")
    offerings = [o for e in read_notices([Notice(**r) for r in rows], model=model_from_env()) for o in e.offerings]
    print(f"기준 시각 {now:%Y-%m-%d %H:%M} · 공지 {len(rows)}건에서 활동 {len(offerings)}개를 읽었습니다.")
    for name in ("ga.json", "na.json"):
        data = _example("students", name)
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


TOOLS = {
    "read_poster": "포스터 읽기", "read_attachment": "첨부 읽기", "search_notices": "공지 검색", "open_notice": "찾은 공지 열기",
    "extract_notice": "신청 정보 뽑기", "compare_offering": "바뀐 점 찾기", "check_students": "학생과 비교", "finish": "조사 끝내기",
    "send_notification": "알림 보내기", "upsert_task": "할 일 저장", "upsert_calendar_event": "캘린더 저장",
}
DECIDED = {"model": "AI", "rules": "규칙", "code": "코드"}


def show_run(run: AgentRun) -> None:
    for step in run.steps:
        print(f"  {step.number}. [{DECIDED[step.chosen_by]}] {TOOLS.get(step.tool, step.tool)}{'' if step.ok else ' (안 됨)'} - {step.why}")
        print(f"       → {step.result}")
    print(f"  결과: {run.summary}")
    if run.model:
        print(f"  모델 {run.model} · 입력 {run.input_tokens:,} · 출력 {run.output_tokens:,}토큰 · {run.took_ms / 1000:.0f}초")


def run_agent(now: datetime, live: bool) -> None:
    """설계 문서 9-1의 두 상황과 공지가 바뀐 두 상황을 처음부터 끝까지 실행한다."""
    model = model_from_env()
    board = [Notice(**row) for row in _example("notices", "notices.json")]
    people = [(Student(**d["student"]), JumpSnapshot(**d["snapshot"])) for d in (_example("students", n) for n in ("ga.json", "na.json"))]
    services = MemoryServices(board)
    if hasattr(model, "chat"):
        print("다음 행동은 AI 모델이 고릅니다.")
    else:
        print("AI 모델은 포스터를 읽을 때만 씁니다." if model else "AI 키가 없어 다음 행동을 정해진 규칙으로 고릅니다.")

    print("\n[상황 1] 취업진로처에 제목만 보이는 글이 올라왔습니다.")
    first = on_notice(Notice(**_example("notices", "career.json")), people, services, now, load, model)
    show_run(first)
    chosen = next((o for o in first.offerings if "면접" in o.name), None)
    if chosen:
        print(f"\n  학생 나가 '{chosen.name}'을 골랐습니다.")
        show_run(on_select(*people[1], chosen, services, now))

    print("\n[상황 2] 본문이 비어 있고 포스터와 첨부만 있는 공지가 올라왔습니다.")
    contest = next(n for n in board if n.notice_id == "221625")
    if live:
        contest = contest.model_copy(update={
            "images": [i.model_copy(update={"text": None}) for i in contest.images],
            "attachments": [a.model_copy(update={"text": None}) for a in contest.attachments],
        })
    else:
        print("  (포스터와 첨부의 글은 미리 옮겨 둔 예시입니다. --live를 붙이면 학교 서버에서 받아 직접 읽습니다.)")
    show_run(on_notice(contest, people, services, now, load, model))

    print("\n[상황 3] 신청이 끝난 활동이 접수 기간을 늘려 새 글로 올라왔습니다.")
    old, new = (Notice(**row) for row in _example("notices", "extension.json"))
    earlier = datetime(2026, 12, 22, 9)
    before = on_notice(old, people, services, earlier, load, model).offerings
    print("  (12월 22일에 학생 가가 이 활동을 골라 두었습니다.)")
    on_select(*people[0], before[0], services, earlier)
    show_run(on_notice(new, people, services, now, load, model, known=before))
    _show_sent(services)

    print("\n[상황 4] 학생 나가 고른 취업실전3의 수업 시간이 바뀌었습니다. (가상으로 고친 공지)")
    course = next(n for n in board if n.notice_id == "221621")
    edited = course.model_copy(update={"body_text": course.body_text.replace("7, 8, 9교시\n(15:00-18:00)", "5, 6, 7교시\n(13:00-16:00)")})
    student, snapshot = people[1]
    busy = EventEntry(start=datetime(2027, 1, 8, 13), end=datetime(2027, 1, 8, 15), label="아르바이트")
    show_run(on_change(edited, first.offerings, [(student.model_copy(update={"events": [busy]}), snapshot)], services, now, load, model))
    _show_sent(services)


def read_poster(path: Path | None) -> int:
    """이미지 하나만 읽어 본다. 모델을 한 번만 부르므로 키를 처음 확인할 때 좋다."""
    model = model_from_env()
    if model is None:
        print("AI 키가 없습니다. .env에 GEMINI_API_KEY나 ANTHROPIC_API_KEY를 넣어 주세요.", file=sys.stderr)
        return 1
    known = ""
    if path:
        name, data = path.name, path.read_bytes()
    else:
        notice = next(n for n in (Notice(**row) for row in _example("notices", "notices.json")) if n.notice_id == "221625")
        name, known = notice.title, notice.images[0].text or ""
        data = load(notice.images[0].url)
    images = read_file(path.name if path else "포스터.jpg", data).images
    if not images:
        print("이미지나 스캔한 PDF가 아닙니다.", file=sys.stderr)
        return 1
    try:
        text = model.read_images(images)
    except ModelError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"[{name}]\n{text}\n")
    used = model.usage
    print(f"모델 {used.model} · 입력 {used.input_tokens:,} · 출력 {used.output_tokens:,}토큰" if used.model else "전에 읽어 저장해 둔 결과입니다.")
    if known:
        numbers = lambda t: set(re.findall(r"\d+", t))
        missing = sorted(numbers(known) - numbers(text), key=int)
        print("사람이 옮긴 글에 있는 숫자를 모두 읽었습니다." if not missing else f"사람이 옮긴 글에는 있는데 읽지 못한 숫자: {', '.join(missing)}")
    return 0


def _show_sent(services: MemoryServices) -> None:
    note = list(services.sent.values())[-1]
    print(f"  보낸 알림: {note.title}\n       {note.body}")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m agent")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("demo", help="예시 공지와 가상 학생으로 ①~④를 실행")
    show.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    agent = commands.add_parser("run", help="에이전트를 네 가지 상황에서 실행")
    agent.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    agent.add_argument("--live", action="store_true", help="포스터와 첨부를 학교 서버에서 받아 읽기")
    poster = commands.add_parser("poster", help="AI 모델로 포스터 하나만 읽어 보기")
    poster.add_argument("file", nargs="?", type=Path, help="이미지나 PDF. 없으면 예시 공지의 포스터를 학교 서버에서 받는다")
    read = commands.add_parser("status", help="JUMP 엑셀로 남은 요건 보기")
    read.add_argument("files", nargs="+", type=Path)
    read.add_argument("--current", choices=["NONE", *BELTS], default="NONE")
    read.add_argument("--target", choices=BELTS, required=True)
    read.add_argument("--grade", type=int)
    args = parser.parse_args()
    load_env()
    if args.command == "demo":
        demo(args.now)
        return 0
    if args.command == "run":
        run_agent(args.now, args.live)
        return 0
    if args.command == "poster":
        try:
            return read_poster(args.file)
        except (FetchError, OSError) as error:
            print(f"파일을 읽지 못했습니다: {error}", file=sys.stderr)
            return 1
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
