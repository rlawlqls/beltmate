"""버튼 써 보기. 활동을 고르고 단계마다 표시하면 엑셀 없이 점수가 어떻게 이어지는지 보여준다. 화면이 생기기 전까지 쓰는 명령줄 버전이다."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from .assistant import tell
from .contracts import CheckIn, JumpSnapshot, Offering, RequirementStatus, Student, Task
from .marks import carry
from .match import say_when
from .pipeline import overview
from .runner import on_mark, on_select
from .start import PROFILE
from .tools import MemoryServices

SAVED = PROFILE.with_name("tasks.json")


class FileServices(MemoryServices):
    """할 일을 파일에도 적어 두어 다음에 이어서 쓴다. path가 없으면 저장하지 않는다."""

    def __init__(self, path: Path | None) -> None:
        super().__init__()
        self.path = path
        if path and path.exists():
            try:
                self.tasks = {row["task_key"]: Task(**row) for row in json.loads(path.read_text(encoding="utf-8"))}
            except (ValueError, KeyError, TypeError) as error:
                raise ValueError(f"저장한 할 일을 읽지 못했습니다. {path}를 지우고 다시 시작해 주세요.") from error

    def upsert_task(self, task: Task) -> Task:
        super().upsert_task(task)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            rows = [t.model_dump(mode="json") for t in self.tasks.values()]
            self.path.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        return task


def say_score(status: RequirementStatus) -> list[str]:
    """확인된 점수와 표시한 점수를 나누어 보여준다."""
    p, total = status.pending, status.total
    lines = [f"{status.belt}까지: 필수 {status.summary.required_done}/{status.summary.required_total}개"]

    def row(label: str, earned: float | None, need: float | None, least: float, waiting: float, approved: float, left: float | None) -> str:
        now = f"{earned:g}/{least:g}점" if earned is not None else "충족" if need == 0 else "모름"
        more = [f"승인 대기 +{waiting:g}점" if waiting else "", f"들어왔다고 표시 +{approved:g}점" if approved else ""]
        more = [m for m in more if m]
        return f"  {label} {now}" + (f" ({', '.join(more)}, 모두 승인되면 {left:g}점 남음)" if more and need else "")

    lines.append(row("선택", status.elective.earned, status.elective.need, status.elective.min, *(
        (p.waiting_elective, p.approved_elective, p.elective_left) if p else (0, 0, 0))))
    lines.append(row("총점", total.earned, total.need, total.min, *((p.waiting_total, p.approved_total, p.total_left) if p else (0, 0, 0))))
    lines += [f"  {item.name}: {item.note}" for item in status.items if item.status != "done" and item.note]
    return lines


def follow(
    student: Student, snapshot: JumpSnapshot, offerings: Sequence[Offering], services: MemoryServices, now: datetime,
    ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
) -> None:
    """offerings에는 latest를 거친 활동을 넣는다."""
    say("번호를 적으면 버튼을 누른 것과 같아요. 날짜를 옮겨 보려면 2027-01-20처럼 적고, 끝내려면 그냥 Enter를 누르세요.")
    undo: CheckIn | None = None  # 방금 뺀 활동
    while True:
        result = overview(student, snapshot, list(offerings), services, now)
        say(f"\n{'─' * 50}\n{say_when(now)}\n" + "\n".join(say_score(result.status)))
        choices: list[tuple[str, Offering, datetime | None]] = []
        by_id = {o.offering_id: o for o in offerings}

        def button(label: str, action: str, offering_id: str, start: datetime | None = None) -> str:
            choices.append((action, by_id[offering_id], start))
            return f"{len(choices)}) {label}"

        if rows := [*result.check_ins, *([undo] if undo else [])]:
            say("\n고른 활동")
        for row in rows:
            say(f"  {'●' if row.ask else '○'} {row.name}\n      {row.text}\n      " + "  ".join(button(b.label, b.action, b.offering_id) for b in row.buttons))
        for task in result.actions.tasks:
            say(f"  ! {task.title}\n      {task.reason}")
        for line in result.status.to_confirm:
            say(f"  참고: {line}")
        tasks = services.list_tasks(student.student_id)
        chosen = {t.program_key for t in tasks}
        new = [o for o in offerings if o.program_key not in chosen]
        picked = [o for o in offerings if o.program_key in {c.program_key for c in result.check_ins}]
        messages = [m for m in tell(student, carry(snapshot, offerings, tasks), new, now, picked) if not m.quiet][:5]
        if messages:
            say("\n새로 고를 수 있는 활동")
        for message in messages:
            say(f"  [{message.label}] {message.name}\n      {message.lines[1]}\n      "
                + "  ".join(button(b.label, b.action, b.offering_id, b.start) for b in message.buttons if b.action == "select"))
        turn = _turn(student, snapshot, offerings, services, now, choices, ask, say)
        if turn is None:
            return
        now, undo = turn


def _turn(student, snapshot, offerings, services, now: datetime, choices, ask, say) -> tuple[datetime, CheckIn | None] | None:
    """한 번 묻고 (다음 시각, 방금 뺀 활동)을 돌려준다. 끝내면 None."""
    while True:
        text = ask("\n> ").strip()
        if not text:
            return None
        if re.fullmatch(r"\d{4}-\d\d?-\d\d?", text):
            try:
                return datetime.strptime(text, "%Y-%m-%d").replace(hour=18), None
            except ValueError:
                say("없는 날짜예요.")
                continue
        if not text.isdigit() or not 1 <= int(text) <= len(choices):
            say("앞에 적힌 번호나 2027-01-20 같은 날짜를 적어 주세요.")
            continue
        action, offering, start = choices[int(text) - 1]
        gone = None
        try:
            if action == "select":
                on_select(student, snapshot, offering, services, now, known=offerings, start=start)
                say(f"\n비서: '{offering.name}' 활동을 할 일에 넣어 뒀어요. 아직 신청된 것은 아니에요. 공지에서 직접 신청한 뒤 눌러 주세요.")
            else:
                said, _ = on_mark(student, snapshot, offering, action, services, now, known=offerings)
                say("\n비서: " + "\n      ".join(said.lines))
                gone = said.check_in if action == "missed" else None
        except ValueError as error:
            say(f"\n비서: {error}")
            continue
        return now, gone
