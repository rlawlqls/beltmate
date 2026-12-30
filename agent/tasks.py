"""④⑤ 학생이 고른 활동을 할 일로 바꾼다. 저장과 완료 처리는 담당 B의 저장소가 맡는다."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, time, timedelta
from typing import Protocol

from .contracts import MatchResult, Offering, Session, Student, Task
from .match import blockers, session_end

REVIEW_DAYS = 14  # 매뉴얼: 포인트는 신청 후 2주 안에 승인
# 다시 계산해도 바꾸면 안 되는 값
_KEEP = {"status", "done_at"}


class TaskStore(Protocol):
    """담당 B가 구현한다."""

    def list_tasks(self, student_id: str, offering_id: str | None = None) -> list[Task]: ...

    def upsert_task(self, task: Task) -> Task: ...


class MemoryStore:
    """테스트와 시연에 쓰는 저장소."""

    def __init__(self) -> None:
        self.tasks: dict[str, Task] = {}

    def list_tasks(self, student_id: str, offering_id: str | None = None) -> list[Task]:
        return [
            t.model_copy() for t in self.tasks.values()
            if t.student_id == student_id and offering_id in (None, t.offering_id)
        ]

    def upsert_task(self, task: Task) -> Task:
        self.tasks[task.task_key] = task.model_copy()
        return task


def task_key(student_id: str, program_key: str, kind: str, part: str = "") -> str:
    """재공지로 공지 번호가 바뀌어도 같은 프로그램이면 같은 값이 된다."""
    return ":".join(filter(None, [student_id, program_key, kind, part]))


def activity_end(offering: Offering) -> datetime | None:
    """활동이 끝나는 때. 날짜가 확실하지 않으면 None."""
    if offering.attendance_rule == "none":
        return offering.apply_close_at.value if offering.apply_close_at.confirmed else None
    last = max(offering.sessions, key=lambda s: (s.date, s.end or time(23, 59)), default=None)
    if last and offering.sessions_state != "check":
        return datetime.combine(last.date, last.end or time(23, 59))
    # 몇 달 동안 하는 활동은 끝나는 날만 적혀 있기도 하다.
    if offering.activity_end and (last is None or offering.activity_end >= last.date):
        return datetime.combine(offering.activity_end, time(23, 59))
    return None


def begins(session: Session) -> datetime:
    return datetime.combine(session.date, session.start or time(0))


def on_day(offering: Offering, picked: datetime | None) -> Offering:
    """여러 날 중 하루만 가는 활동을 고른 날만 남긴 활동으로 바꾼다. 어느 날인지 모르면 그대로 돌려준다."""
    if picked is None or offering.attendance_rule != "choose_one":
        return offering
    same_day = [s for s in offering.sessions if s.date == picked.date()]
    mine = [s for s in same_day if begins(s) == picked] or same_day  # 고른 뒤에 시각만 바뀌기도 한다.
    if len(mine) != 1:
        return offering
    return offering.model_copy(update={"sessions": mine, "attendance_rule": "all"})


def my_days(offerings: Iterable[Offering], tasks: list[Task]) -> list[Offering]:
    """고른 활동은 고른 날만 남긴다. 일정, 겹침, 끝나는 때를 모두 그날로 계산하게 한다."""
    picked = {key: next((t.picked_at for t in mine if t.picked_at), None) for key, mine in by_program(tasks).items()}
    return [on_day(o, picked.get(o.program_key)) for o in offerings]


def pick_day(offering: Offering, start: datetime | None, now: datetime) -> datetime | None:
    """고른 날이 공지에 있는지 확인한다. 남은 날이 하루뿐이면 그날이다. 없는 날이면 ValueError를 낸다."""
    if offering.attendance_rule != "choose_one":
        return None
    left = [begins(s) for s in offering.sessions if session_end(s) >= now]
    if start is None:
        return left[0] if len(left) == 1 else None
    if start not in left:
        raise ValueError("고르신 날짜를 공지에서 찾지 못했어요. 화면을 새로 고쳐 주세요.")
    return start


def by_program(tasks: list[Task]) -> dict[str, list[Task]]:
    """고른 활동마다 할 일을 모은다. 모두 취소했거나 참여를 취소한 활동은 뺀다."""
    groups: dict[str, list[Task]] = {}
    for task in tasks:
        if task.program_key:
            groups.setdefault(task.program_key, []).append(task)
    return {
        key: mine for key, mine in groups.items()
        if any(t.status != "cancelled" for t in mine) and not any(t.type == "attend" and t.status == "cancelled" for t in mine)
    }


def applied(mine: list[Task]) -> bool:
    """신청을 마쳤거나 신청이 따로 없는 활동인지."""
    return all(t.status == "done" for t in mine if t.type == "apply")


def checked(mine: list[Task]) -> bool:
    """포인트 확인을 끝냈거나 그만둔 활동인지. 기록이 안 보여도 다시 묻지 않는다."""
    return any(t.type == "check_point" and t.status != "todo" for t in mine)


def tasks_for_selection(student: Student, offering: Offering, result: MatchResult, now: datetime, picked: datetime | None = None) -> list[Task]:
    """활동 하나를 고르면 신청 → 서류 → 참여 → 포인트 확인까지의 할 일을 만든다. picked는 하루만 가는 활동에서 고른 날."""
    if result.verdict == "CLOSED":
        raise ValueError("취소된 활동입니다." if offering.cancelled else "신청이 끝난 활동입니다.")
    offering = on_day(offering, picked)
    apply, *rest = path_tasks(student, offering, result, now)
    for task in rest:
        if task.type == "attend":
            task.picked_at = picked
    # 고를 때 이미 있던 문제를 적어 두면 check_deadlines가 새로 생긴 문제만 알릴 수 있다.
    apply.reason = " ".join([apply.reason, *blockers(student, offering, now).values()])
    return [apply, *rest]


def path_tasks(student: Student, offering: Offering, result: MatchResult, now: datetime) -> list[Task]:
    """이미 고른 활동을 다시 계산할 때는 신청이 끝났어도 쓴다."""
    due = offering.apply_close_at.value if offering.apply_close_at.confirmed else None
    opens = offering.apply_open_at.value if offering.apply_open_at.confirmed else None
    unsure = "" if due else " 마감일을 공지에서 확인해 주세요."
    why = f"{result.fills.belt} {_KIND[result.fills.kind]} '{result.fills.label}'" if result.fills else "직접 고른 활동"

    def make(kind: str, title: str, part: str = "", **values) -> Task:
        return Task(
            task_key=task_key(student.student_id, offering.program_key, kind, part),
            student_id=student.student_id, offering_id=offering.offering_id, program_key=offering.program_key,
            type=kind, title=title, source_url=offering.source_url, **values,
        )

    verb = {"SURVEY": "참여", "CONTEST_JOIN": "작품 제출"}.get(offering.activity_code, "신청")
    tasks = [make("apply", f"{offering.name} {verb}", open_at=opens, due_at=due, reason=why + unsure, priority=2)]
    for document in offering.documents:
        first = document.phase == "at_apply"
        tasks.append(
            make(
                "prepare_doc" if first else "submit_doc",
                f"{document.name} {'준비' if first else '제출'}", part=document.name,
                due_at=document.due_at or (due if first else None),
                reason=f"{offering.name} {'신청' if first else '활동 후'} 서류입니다.{unsure if first else ''}",
                priority=3,
            )
        )
    if offering.attendance_rule != "none":
        end = activity_end(offering)
        sure = offering.sessions if offering.sessions_state != "check" else []
        first_session = min(sure, key=lambda s: (s.date, s.start or time(0)), default=None)
        choose = offering.attendance_rule == "choose_one"
        count = f" ({len(sure)}개 중 하나)" if choose else f" ({len(sure)}회)"
        count = count if len(sure) > 1 else ""
        tasks.append(
            make(
                "attend", f"{offering.name} 참여{count}",
                open_at=datetime.combine(first_session.date, first_session.start or time(0)) if first_session else None,
                due_at=end, priority=4,
                reason="모든 회차에 참여해야 포인트를 받습니다." if offering.attendance_rule == "all" and count
                else "" if sure else "활동 날짜를 공지에서 확인해 주세요.",
            )
        )
    tasks.append(point_task(student, offering, now))
    return tasks


_KIND = {"required": "필수", "elective": "선택", "total": "총점"}


def point_task(student: Student, offering: Offering, now: datetime) -> Task:
    """활동 뒤 포인트를 누가 입력하는지에 따라 신청 또는 확인을 안내한다."""
    end = activity_end(offering)
    student_applies = offering.point_entry == "student"
    if student_applies:
        kind, title = "request_point", f"{offering.name} 포인트 신청"
        reason = "수료증 같은 증빙을 PDF로 첨부해 JUMP에서 직접 신청합니다."
    else:
        kind, title = "check_point", f"{offering.name} 포인트 확인"
        reason = "주관 부서가 입력합니다. JUMP 승인내역에 올라왔는지 확인합니다."
        if offering.point_entry == "unknown":
            reason = "주관 부서가 입력하는지, 직접 신청해야 하는지 확인해 주세요."
    if offering.point_timing:
        reason += f" 공지에 적힌 시기: {offering.point_timing}."
    return Task(
        task_key=task_key(student.student_id, offering.program_key, kind),
        student_id=student.student_id, offering_id=offering.offering_id, program_key=offering.program_key,
        type=kind, title=title, open_at=end,
        due_at=end + timedelta(days=REVIEW_DAYS) if end else None,
        reason=reason, priority=5, source_url=offering.source_url,
    )


def revive(store: TaskStore, student_id: str, program_key: str) -> list[str]:
    """그만둔 활동을 다시 고르면 처음부터 다시 한다. 되살린 할 일의 키를 돌려준다."""
    mine = [t for t in store.list_tasks(student_id) if t.program_key == program_key]
    if by_program(mine):
        return []
    for task in mine:
        store.upsert_task(task.model_copy(update={"status": "todo", "done_at": None}))
    return [t.task_key for t in mine]


def cancel_tasks(store: TaskStore, tasks: list[Task], reason: str) -> list[str]:
    """남은 할 일만 닫는다. 이미 끝낸 일은 기록으로 남긴다."""
    todo = [t for t in tasks if t.status == "todo"]
    for task in todo:
        store.upsert_task(task.model_copy(update={"status": "cancelled", "reason": reason}))
    return [t.task_key for t in todo]


def finish_tasks(store: TaskStore, tasks: list[Task]) -> None:
    for task in tasks:
        store.upsert_task(task.model_copy(update={"status": "done"}))


def save(store: TaskStore, tasks: list[Task]) -> dict[str, list[str]]:
    """새로 만들거나 바뀐 것만 저장한다. 학생이 완료하거나 취소한 할 일은 건드리지 않는다."""
    changed: dict[str, list[str]] = {"created": [], "updated": [], "kept": []}
    known = {t.task_key: t for t in store.list_tasks(tasks[0].student_id)} if tasks else {}
    for task in tasks:
        old = known.get(task.task_key)
        if old is None:
            store.upsert_task(task)
            changed["created"].append(task.task_key)
            known[task.task_key] = task
            continue
        # 새 공지의 마감이 불확실하면 이미 확인된 날짜를 지우지 않는다.
        values = task.model_dump(exclude=_KEEP | {f for f in ("open_at", "due_at", "picked_at") if getattr(task, f) is None})
        merged = old.model_copy(update=values)
        if old.status != "todo" or merged == old:
            changed["kept"].append(task.task_key)
            continue
        store.upsert_task(merged)
        changed["updated"].append(task.task_key)
    return changed
