"""명령줄에서 확인하기.

python -m agent demo
python -m agent run
python -m agent start
python -m agent talk --busy "2027-01-08 09:00~12:00 아르바이트"
python -m agent follow
python -m agent plan
python -m agent web
python -m agent watch 221621
python -m agent poster
python -m agent status 벨트이수현황.xlsx 포인트승인내역.xlsx --current BLUE --target RED
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from .assistant import LABELS, briefing, tell
from .contracts import AgentRun, EventEntry, JumpSnapshot, Notice, Offering, Preference, RequirementStatus, Student
from .fetch import FetchError, load
from .follow import SAVED, FileServices, follow, say_score
from .jump_excel import Excel, JumpExcelError, build_snapshot, snapshot_of
from .llm import ModelError, load_env, model_from_env
from .notice_page import notice_url, open_notice
from .pipeline import Overview, latest, overview, read_notices, select
from .plan import make_plan
from .readers import read_file
from .requirements import requirement_status
from .runner import on_change, on_notice, on_select
from .session import Session, save_excel
from .start import PROFILE, Saved, read_profile, start, write_profile
from .tasks import MemoryStore
from .tools import MemoryServices
from .watch import check_notices, read_watched, track, write_watched
from .web import Room, make_server

EXAMPLES = Path(__file__).parent.parent / "examples"
BELTS = ["WHITE", "YELLOW", "BLUE", "RED", "ORANGE"]
MARKS = {"done": "완료", "waiting": "대기", "missing": "남음", "unknown": "확인"}
VERDICTS = {"RECOMMEND": "추천", "CHECK_NEEDED": "확인 필요", "REFERENCE": "참고", "NOT_FIT": "제외", "CLOSED": "마감"}


def show_status(status: RequirementStatus) -> None:
    total = f"{status.total.earned:g}" if status.total.earned is not None else "충족" if status.total.need == 0 else "모름"
    print(f"\n[{status.belt}] 필수 {status.summary.required_done}/{status.summary.required_total}"
          f" · 선택 {status.elective.earned:g}/{status.elective.min:g} · 총점 {total}/{status.total.min:g}"
          + (" · 모두 채움" if status.complete else ""))
    if status.pending:
        print("\n".join(line for line in say_score(status)[1:3] if "+" in line))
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


def _example_notices() -> tuple[list[Notice], list[Offering]]:
    rows = [_example("notices", "career.json"), *_example("notices", "rounds.json"), *_example("notices", "notices.json")]
    # 취업진로처 글은 제목뿐이라 같은 내용의 교내공지에서 읽는다.
    notices = [Notice(**r) for r in rows if r.get("body_text") or r.get("images")]
    return notices, latest([o for e in read_notices(notices, model=model_from_env()) for o in e.offerings])


def talk(people: list[tuple[str, Student, JumpSnapshot]], now: datetime) -> None:
    """예시 공지가 오늘 올라왔다고 보고, 비서가 학생에게 하는 말을 보여준다."""
    notices, offerings = _example_notices()
    print(f"기준 시각 {now:%Y-%m-%d %H:%M} · 예시 공지 {len(notices)}개")
    for label, student, snapshot in people:
        messages = tell(student, snapshot, offerings, now)
        said = briefing(messages, checked=len(notices))
        print(f"\n{'=' * 60}\n{label}\n\n{said.text}")
        for message in [*said.important, *said.points]:
            print(f"\n[{message.label}]\n{message.text}")
            print("  " + " ".join(f"[{b.label}]" for b in message.buttons))
        if said.others:
            print("\n알리지 않은 공지")
            for message in said.others:
                print(f"  {LABELS[message.role]} · {message.name}\n      {' '.join(message.lines[1:])}")


def _talk(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    taste = dict(preference=Preference(avoid_days=args.avoid, like_time=args.like))
    saved = None if args.example else read_profile()
    if args.example or not args.files and not saved:
        people = []
        for data in (_example("students", n) for n in ("da.json", "ga.json", "na.json")):
            student = Student(**{**data["student"], **taste, "events": [*data["student"]["events"], *args.busy]})
            people.append((data["label"], student, JumpSnapshot(**data["snapshot"])))
        talk(people, args.now)
        return 0
    if not saved and not args.target:
        parser.error("먼저 python -m agent start로 내 정보를 입력하거나 --target을 적어 주세요.")
    mine = saved.student.model_dump() if saved else {"student_id": "local"}
    given = dict(current_belt=args.current, target_belt=args.target, grade=args.grade, events=args.busy)
    student = Student(**{**mine, **taste, **{k: v for k, v in given.items() if v is not None}})
    files = args.files or [Path(f) for f in saved.files]
    snapshot = build_snapshot([f.read_bytes() for f in files], args.now, student.current_belt) if files else JumpSnapshot(
        synced_at=args.now, origin="manual", current_belt=student.current_belt)
    if not files:
        print("JUMP 엑셀이 없어 이미 채운 항목을 모릅니다. python -m agent start에서 넣어 주세요.")
    talk([(f"내 정보 · 목표 {student.target_belt}", student, snapshot)], args.now)
    return 0


def _mine(now: datetime) -> tuple[Student, JumpSnapshot] | None:
    """start에서 저장한 내 정보와 JUMP 자료."""
    if not (saved := read_profile()):
        return None
    student, files = saved.student, [Path(f) for f in saved.files]
    if not files:
        return student, JumpSnapshot(synced_at=now, origin="manual", current_belt=student.current_belt)
    return student, snapshot_of(_excels(files, now), student.current_belt)


def _excels(files: list[Path], now: datetime) -> list[Excel]:
    """저장한 엑셀. 언제 받았는지 알아야 그 뒤에 누른 버튼만 더한다."""
    return [Excel(f.read_bytes(), min(datetime.fromtimestamp(f.stat().st_mtime).replace(microsecond=0), now)) for f in files]


def _plan(args: argparse.Namespace) -> int:
    offerings = _example_notices()[1]
    if mine := None if args.example else _mine(args.now):
        people = [("내 정보", *mine, FileServices(SAVED))]
    else:
        rows = [_example("students", n) for n in ("ga.json", "na.json", "da.json")]
        people = [(d["label"], Student(**d["student"]), JumpSnapshot(**d["snapshot"]), MemoryServices()) for d in rows]
    print(f"기준 시각 {args.now:%Y-%m-%d %H:%M} · 공지는 예시입니다.")
    for label, student, snapshot, services in people:
        view = overview(student, snapshot, offerings, services, args.now, point_deadline=args.deadline)
        print(f"\n{'=' * 60}\n{label}\n\n{make_plan(student, snapshot, view, offerings, args.now, args.deadline).text}")
    return 0


def _web(args: argparse.Namespace) -> int:
    """비서 화면을 연다. 내 정보가 있으면 내 자료로, 없으면 가상 학생으로 시작한다."""
    notices, offerings = _example_notices()
    common = dict(offerings=offerings, now=args.now, checked=len(notices))

    def keep(student: Student, files: list[Excel] | None) -> None:
        before = read_profile()
        paths = save_excel(PROFILE.with_name("excel"), files) if files else before.files if before else []
        write_profile(Saved(student=student, files=paths))

    def begin(student: Student) -> Session:
        keep(student, None)
        blank = JumpSnapshot(synced_at=args.now, origin="manual", current_belt=student.current_belt)
        return Session("내 정보", student, blank, services=FileServices(SAVED), keep=keep, **common)

    sessions = {}
    for key in ("da", "na", "ga"):
        data = _example("students", f"{key}.json")
        sessions[key] = Session(data["label"], Student(**data["student"]), JumpSnapshot(**data["snapshot"]), services=MemoryServices(), **common)
    if mine := _mine(args.now):
        sessions["me"] = Session("내 정보", *mine, services=FileServices(SAVED), keep=keep, files=_excels([Path(f) for f in read_profile().files], args.now), **common)
    server = make_server(Room(sessions, "me" if mine and not args.example else "da", begin), args.port)
    url = f"http://localhost:{server.server_address[1]}"
    print(f"비서 화면을 열었습니다: {url}\n공지는 예시입니다. 이 컴퓨터에서만 볼 수 있어요. 끝내려면 Ctrl+C를 누르세요.", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


def _follow(args: argparse.Namespace) -> int:
    if mine := None if args.example else _mine(args.now):
        student, snapshot = mine
        if args.reset:
            SAVED.unlink(missing_ok=True)
        services = FileServices(SAVED)
        print(f"내 정보 · 목표 {student.target_belt} · 공지는 예시입니다. 누른 버튼은 {SAVED}에 저장합니다.")
    else:
        data = _example("students", "na.json")
        student, snapshot, services = Student(**data["student"]), JumpSnapshot(**data["snapshot"]), FileServices(None)
        print(f"{data['label']} · 누른 버튼은 저장하지 않습니다.")
    try:
        follow(student, snapshot, _example_notices()[1], services, args.now)
    except (EOFError, KeyboardInterrupt):
        print()
    return 0


WATCHED = PROFILE.with_name("notices.json")


def _watch(args: argparse.Namespace) -> int:
    """공지를 추적 목록에 넣고, 넣어 둔 공지가 바뀌었는지 학교 홈페이지에서 확인한다."""
    items, model = read_watched(WATCHED), model_from_env()
    clock = lambda: datetime.now().replace(microsecond=0)
    if mine := _mine(clock()):
        people, services = [mine], FileServices(SAVED)
    else:
        rows = [_example("students", n) for n in ("ga.json", "na.json", "da.json")]
        people, services = [(Student(**d["student"]), JumpSnapshot(**d["snapshot"])) for d in rows], MemoryServices()
        print("내 정보가 없어 가상 학생으로 확인합니다.")
    if args.drop:
        gone = {notice_url(n) for n in args.drop}
        items = [i for i in items if i.notice.url not in gone]
        write_watched(items, WATCHED)
    for url in map(notice_url, args.notices):
        if any(i.notice.url == url for i in items):
            continue
        try:
            notice = open_notice(url, clock())
        except FetchError as error:
            print(f"\n{url}\n  {error}")
            continue
        run = on_notice(notice, people, services, clock(), load, model, known=[o for i in items for o in i.offerings])
        print(f"\n[추적 시작] {notice.title}\n  {run.summary}")
        for offering in run.offerings:
            closes = offering.apply_close_at
            print(f"  - {offering.name} · 신청 마감 {f'{closes.value:%Y-%m-%d %H:%M}' if closes.confirmed else '확인 필요'}")
        print("".join(f"  읽지 못함: {p}\n" for p in run.problems), end="")
        if item := track(notice, run.offerings, clock(), run.problems):
            items.append(item)
            write_watched(items, WATCHED)
    if not items:
        print("추적하는 공지가 없습니다. 공지 번호나 주소를 함께 적어 주세요. 예: python -m agent watch 221621")
        return 0
    first = True
    while True:
        done = check_notices(items, people, services, clock(), load, model, force=first)
        items, first = done.items, False
        write_watched(items, WATCHED)
        print(f"\n{clock():%Y-%m-%d %H:%M} · 추적하는 공지 {len(items)}개 중 {done.opened}개를 열었습니다. 고쳐진 글 {len(done.runs) - len(done.found)}개, 새 글로 다시 올라온 공지 {len(done.found)}개.", flush=True)
        for run in done.runs:
            title = next(i.notice.title for i in items if i.notice.notice_id == run.subject)
            print(f"  [{'새 글' if run.subject in done.found else '바뀜'}] {run.subject} {title}\n    {run.summary}")
            print("".join(f"    {c.name}: {f.text}\n" for c in run.changes for f in c.fields), end="")
        for number in done.waiting:
            print(f"  {number}: 읽지 못한 파일이 있어 다음에 다시 확인합니다.")
        for number, why in done.failed.items():
            print(f"  {number}: {why}")
        if not args.every:
            return 0
        time.sleep(args.every * 60)


def _busy(text: str) -> EventEntry:
    found = re.fullmatch(r"\s*(\d{4}-\d\d-\d\d)\s+(\d\d?:\d\d)\s*[~-]\s*(\d\d?:\d\d)\s*(.*)", text)
    if not found:
        raise argparse.ArgumentTypeError('"2027-01-08 09:00~12:00 아르바이트"처럼 적어 주세요.')
    try:
        start, end = (datetime.strptime(f"{found[1]} {clock}", "%Y-%m-%d %H:%M") for clock in (found[2], found[3]))
    except ValueError:
        raise argparse.ArgumentTypeError("없는 날짜나 시각입니다.") from None
    if end <= start:
        raise argparse.ArgumentTypeError("끝나는 시각이 시작보다 늦어야 합니다.")
    return EventEntry(start=start, end=end, label=found[4] or "내 일정")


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
    commands.add_parser("start", help="처음 시작하기. 내 정보를 한 번 입력한다")
    speak = commands.add_parser("talk", help="비서가 하는 말 보기. start를 했거나 JUMP 엑셀을 넣으면 내 자료로 본다")
    speak.add_argument("files", nargs="*", type=Path)
    speak.add_argument("--example", action="store_true", help="내 정보가 있어도 가상 학생으로 보기")
    speak.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    speak.add_argument("--current", choices=["NONE", *BELTS])
    speak.add_argument("--target", choices=BELTS)
    speak.add_argument("--grade", type=int)
    speak.add_argument("--busy", type=_busy, action="append", default=[], help='내 일정. "2027-01-08 09:00~12:00 아르바이트"')
    speak.add_argument("--avoid", choices=["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"], action="append", default=[], help="피하고 싶은 요일")
    speak.add_argument("--like", choices=["morning", "afternoon", "evening"], help="좋아하는 시간대")
    walk = commands.add_parser("follow", help="버튼 써 보기. 신청했어요, 다녀왔어요를 누르며 점수가 이어지는지 본다")
    walk.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    walk.add_argument("--example", action="store_true", help="내 정보가 있어도 가상 학생으로 보기")
    walk.add_argument("--reset", action="store_true", help="전에 누른 버튼을 지우고 처음부터")
    ahead = commands.add_parser("plan", help="벨트 취득 계획 보기. 남은 항목을 언제, 무엇부터 할지 정리한다")
    ahead.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    ahead.add_argument("--example", action="store_true", help="내 정보가 있어도 가상 학생으로 보기")
    ahead.add_argument("--deadline", type=datetime.fromisoformat, help="이번 학기 포인트 신청 마감. 예: 2027-02-10")
    page = commands.add_parser("web", help="비서 화면 열기. 내 정보가 없으면 가상 학생으로 보여준다")
    page.add_argument("--now", type=datetime.fromisoformat, default=datetime(2026, 12, 30, 15))
    page.add_argument("--example", action="store_true", help="내 정보가 있어도 가상 학생으로 시작하기")
    page.add_argument("--port", type=int, default=8765)
    page.add_argument("--no-open", action="store_true", help="브라우저를 자동으로 열지 않기")
    keep = commands.add_parser("watch", help="공지가 바뀌었는지 학교 홈페이지에서 다시 확인하기")
    keep.add_argument("notices", nargs="*", help="추적할 교내공지 번호나 주소. 없으면 넣어 둔 공지만 확인한다")
    keep.add_argument("--every", type=int, metavar="분", help="멈출 때까지 이 간격으로 되풀이하기. 10분보다 짧게는 할 수 없다")
    keep.add_argument("--drop", action="append", default=[], metavar="공지", help="추적을 그만둘 공지")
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
    if args.command == "start":
        try:
            start()
        except (EOFError, KeyboardInterrupt):
            print("\n저장하지 않고 멈췄습니다.", file=sys.stderr)
            return 1
        except (ValueError, OSError) as error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if args.command in ("talk", "follow", "plan", "web"):
        try:
            return {"follow": _follow, "plan": _plan, "web": _web}[args.command](args) if args.command != "talk" else _talk(args, parser)
        except (JumpExcelError, OSError, ValueError) as error:
            print(f"파일을 읽지 못했습니다: {error}", file=sys.stderr)
            return 1
    if args.command == "watch":
        if args.every is not None and args.every < 10:
            parser.error("--every는 10 이상으로 적어 주세요.")
        try:
            return _watch(args)
        except KeyboardInterrupt:
            print("\n멈췄습니다.")
            return 0
        except (JumpExcelError, OSError, ValueError) as error:
            print(error, file=sys.stderr)
            return 1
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
