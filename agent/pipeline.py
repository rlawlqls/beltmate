"""①~⑥을 잇는다. 담당 B의 서버는 이 파일의 함수만 부르면 된다."""

from __future__ import annotations

from datetime import date, datetime

from .contracts import JumpSnapshot, MatchResult, Model, Notice, Offering, RequirementStatus, Student, Task
from .extract import Extraction, extract
from .llm import NoticeModel
from .match import judge, match
from .next_action import Change, NextActions, compare, next_actions
from .requirements import requirement_status
from .rules import belt_rule
from .sources import Loader
from .tasks import TaskStore, save, tasks_for_selection


class Overview(Model):
    """학생 화면 하나에 필요한 결과."""

    status: RequirementStatus
    matches: list[MatchResult]
    actions: NextActions
    changes: list[Change] = []


def read_notices(notices: list[Notice], load: Loader | None = None, model: NoticeModel | None = None) -> list[Extraction]:
    """② 공지 하나는 모든 학생에게 한 번만 읽는다."""
    return [extract(notice, load, model) for notice in notices]


def latest(offerings: list[Offering]) -> list[Offering]:
    """같은 프로그램을 여러 번 공지했으면 가장 최근에 올라온 공지만 남긴다. 화면과 select에는 이 결과를 쓴다.

    제목을 바꿔 다시 올린 공지도 부서, 활동 시간, 점수가 같으면 같은 프로그램이다.
    먼저 올라온 공지의 program_key를 이어받아 이미 만든 할 일과 연결이 끊기지 않게 한다.
    """
    newest: dict[str, Offering] = {}
    keys: dict[tuple, str] = {}
    for offering in sorted(offerings, key=lambda o: (o.posted_at or date.min, _number(o.notice_id))):
        key = offering.program_key
        if offering.sessions and all(s.start for s in offering.sessions):
            times = tuple((s.date, s.start, s.end) for s in offering.sessions)
            same = (offering.organizer, offering.activity_code, offering.claimed_points.value, times)
            key = keys.setdefault(same, key)
        newest[key] = offering.model_copy(update={"program_key": key})
    return list(newest.values())


def _number(notice_id: str) -> tuple[int, str]:
    digits = "".join(c for c in notice_id if c.isdigit())
    return int(digits or 0), notice_id


def overview(
    student: Student,
    snapshot: JumpSnapshot,
    offerings: list[Offering],
    store: TaskStore,
    now: datetime,
    previous: JumpSnapshot | None = None,
    point_deadline: datetime | None = None,
) -> Overview:
    """①③⑥ 자료가 바뀔 때마다 다시 부른다. 여러 번 불러도 할 일이 늘지 않는다."""
    status = requirement_status(student, snapshot)
    current = latest(offerings)
    matches = match(student, snapshot, current, now)
    tasks = store.list_tasks(student.student_id)
    chosen = {t.program_key for t in tasks if t.program_key and t.status != "cancelled"}
    joined = [o for o in current if o.program_key in chosen and not o.cancelled]
    actions = next_actions(student, snapshot, status, joined, now, point_deadline)
    save(store, actions.tasks)
    _link(status, matches, current, store.list_tasks(student.student_id))
    return Overview(status=status, matches=matches, actions=actions, changes=compare(previous, snapshot) if previous else [])


def select(student: Student, snapshot: JumpSnapshot, offering: Offering, store: TaskStore, now: datetime) -> dict[str, list[str]]:
    """④⑤ 학생이 활동을 고르면 할 일을 만든다. 신청 자체는 학생이 한다."""
    result = judge(student, snapshot, requirement_status(student, snapshot), offering, now)
    return save(store, tasks_for_selection(student, offering, result, now))


def _link(status: RequirementStatus, matches: list[MatchResult], offerings: list[Offering], tasks: list[Task]) -> None:
    """남은 필수 항목마다 신청할 수 있는 활동과 진행 중인 할 일을 붙인다."""
    codes = {spec["id"]: spec["codes"] for spec in belt_rule(status.belt)["required"]}
    by_id = {o.offering_id: o for o in offerings}
    for item in status.items:
        if item.status == "done":
            continue
        item.offering_ids = [
            m.offering_id for m in matches
            if m.verdict in ("RECOMMEND", "CHECK_NEEDED") and by_id[m.offering_id].activity_code in codes[item.item_id]
        ]
        keys = {o.program_key for o in offerings if o.activity_code in codes[item.item_id]}
        item.task_keys = [
            t.task_key for t in tasks if t.status == "todo" and (t.program_key in keys or f":{item.item_id}:" in t.task_key)
        ]
