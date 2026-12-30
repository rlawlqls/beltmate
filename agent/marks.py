"""학생이 버튼으로 표시한 진행 상황. 매번 엑셀을 올리지 않아도 점수가 이어지게 한다.

골랐음 → 신청했어요 → 다녀왔어요 → (포인트 신청했어요) → 포인트 들어왔어요

버튼은 할 일의 상태로 저장하므로 저장소가 따로 필요 없다. 표시한 점수는 JUMP 엑셀로 확인된 점수와 더하지 않고
`RequirementStatus.pending`에 따로 둔다. 같은 활동이 엑셀에 있으면 엑셀을 따르므로 두 번 세지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta

from .contracts import Button, CheckIn, JumpSnapshot, Mark, MarkStage, Offering, PointRecord, RequirementStatus, Student, Task
from .match import say_day, say_deadline, say_when
from .next_action import apply_over, link_records
from .rules import code_of
from .tasks import REVIEW_DAYS, TaskStore, activity_end, my_days, task_key

_STAGES: list[MarkStage] = ["chosen", "applied", "attended", "claimed", "approved"]
_APPLIED = {"SURVEY": "참여했어요", "CONTEST_JOIN": "제출했어요"}  # 나머지는 신청했어요
_UNDO = ("되돌리기", "undo")


# --- 단계 -----------------------------------------------------------------------


def stage_of(offering: Offering, tasks: Sequence[Task]) -> MarkStage | None:
    """고른 활동을 어디까지 했는지. 고르지 않았거나 그만둔 활동은 None."""
    by = {t.type: t for t in _mine(offering, tasks) if t.type in ("apply", "attend", "request_point", "check_point")}
    if not by or by.get("attend", by.get("apply")) is None or any(k in by and by[k].status == "cancelled" for k in ("apply", "attend")):
        return None
    done = {kind for kind, task in by.items() if task.status == "done"}
    if "check_point" in done:
        return "approved"
    if "request_point" in done:
        return "claimed"
    # 설문이나 공모전처럼 참여하는 날이 따로 없으면 낸 것이 곧 참여한 것이다.
    if "attend" in done or "attend" not in by and "apply" in done:
        return "attended"
    return "applied" if "apply" in done else "chosen"


def _mine(offering: Offering, tasks: Sequence[Task]) -> list[Task]:
    return [t for t in tasks if t.program_key == offering.program_key]


def press(student: Student, offering: Offering, action: str, store: TaskStore, now: datetime) -> MarkStage | None:
    """버튼을 누른 결과를 할 일에 저장하고 새 단계를 돌려준다. 앞 단계를 건너뛰었으면 함께 마친 것으로 한다.

    누를 수 없는 때면 ValueError를 낸다. 그 말을 학생에게 그대로 보여준다.
    """
    mine = _mine(offering, store.list_tasks(student.student_id))
    if not mine:
        raise ValueError("아직 고르지 않은 활동이에요.")
    if offering.cancelled:
        raise ValueError("취소된 활동이에요.")
    stage = stage_of(offering, mine)
    if action == "undo":
        _undo(mine, stage, store)
    elif stage is None:
        raise ValueError("그만둔 활동이에요. 되돌린 뒤에 표시해 주세요.")
    elif action == "missed":
        main = "attend" if any(t.type == "attend" for t in mine) else "apply"
        for task in mine:
            if task.type == main or task.status == "todo":
                store.upsert_task(task.model_copy(update={"status": "cancelled", "done_at": None}))
    elif action in _STAGES[1:]:
        _check_time(offering, action, now)
        _finish(student, offering, mine, action, store, now)
    else:
        raise ValueError("모르는 버튼이에요.")
    return stage_of(offering, store.list_tasks(student.student_id))


def _check_time(offering: Offering, action: str, now: datetime) -> None:
    opens, day = offering.apply_open_at, _first_done_day(offering)
    if action == "applied" and opens.confirmed and opens.value > now:
        raise ValueError(f"아직 신청이 열리지 않았어요. {say_when(opens.value)}에 열려요.")
    if action != "applied" and day and now.date() < day:
        raise ValueError(f"아직 끝나지 않은 활동이에요. {say_day(day)}에 참여한 뒤 눌러 주세요.")


def _finish(student: Student, offering: Offering, mine: list[Task], action: str, store: TaskStore, now: datetime) -> None:
    kinds = {"apply", "prepare_doc"}
    if action != "applied":
        kinds.add("attend")
    if action in ("claimed", "approved"):
        kinds |= {"request_point", "fix_reject"}
        if not any(t.type == "check_point" for t in mine):
            mine = [*mine, _arrival(student, offering, now)]
            store.upsert_task(mine[-1])
    if action == "approved":
        kinds.add("check_point")
    # 다시 누른 버튼은 때를 새로 적는다. 반려된 뒤 다시 신청했을 때가 그렇다.
    again = {"claimed": "request_point", "approved": "check_point"}.get(action)
    for task in mine:
        if task.type in kinds and (task.status != "done" or task.type == again):
            store.upsert_task(task.model_copy(update={"status": "done", "done_at": now}))
        elif action == "claimed" and task.type == "check_point" and task.status != "todo":
            store.upsert_task(task.model_copy(update={"status": "todo", "done_at": None}))


def _undo(mine: list[Task], stage: MarkStage | None, store: TaskStore) -> None:
    """한 단계만 되돌린다."""
    if stage is None:
        back = [t for t in mine if t.status == "cancelled"]
    else:
        last = "attend" if any(t.type == "attend" for t in mine) else "apply"
        kinds = {"approved": {"check_point"}, "claimed": {"request_point"}, "attended": {last}, "applied": {"apply", "prepare_doc"}}.get(stage, set())
        back = [t for t in mine if t.type in kinds]
    for task in back:
        store.upsert_task(task.model_copy(update={"status": "todo", "done_at": None}))


def _first_done_day(offering: Offering) -> date | None:
    """이날부터 다녀왔다고 할 수 있다. 하루만 고르는 활동은 첫날부터."""
    if offering.attendance_rule == "none":
        return None
    if offering.attendance_rule == "choose_one" and offering.sessions and offering.sessions_state != "check":
        return min(s.date for s in offering.sessions)
    end = activity_end(offering)
    return end.date() if end else None


def _arrival(student: Student, offering: Offering, now: datetime) -> Task:
    """포인트를 직접 신청한 뒤 승인됐는지 보는 할 일."""
    return Task(
        task_key=task_key(student.student_id, offering.program_key, "check_point"), student_id=student.student_id,
        offering_id=offering.offering_id, program_key=offering.program_key, type="check_point", title=f"{offering.name} 포인트 확인",
        due_at=now + timedelta(days=REVIEW_DAYS), reason="신청한 포인트가 JUMP에서 승인됐는지 확인합니다.", priority=5, source_url=offering.source_url,
    )


# --- 점수 -----------------------------------------------------------------------


def carry(snapshot: JumpSnapshot, offerings: Sequence[Offering], tasks: Sequence[Task]) -> JumpSnapshot:
    """버튼으로 표시한 활동을 JUMP 자료에 실은 사본을 돌려준다. 이것으로 계산하면 `status.pending`이 채워진다.

    offerings에는 latest를 거친 활동을 넣는다. 여러 번 불러도 같은 결과가 나온다.
    """
    current = my_days({o.program_key: o for o in offerings if not o.cancelled}.values(), list(tasks))
    touched = {t.program_key for t in tasks if t.status == "done"}
    marks, notes = [], []
    if any(o.program_key in touched for o in current):
        links = link_records(current, snapshot.points)
        used = {r.point_id for r in links.values()}
        for offering in current:
            if offering.program_key in touched and (mark := _mark(snapshot, offering, _mine(offering, tasks), links.get(offering.program_key), used, notes)):
                marks.append(mark)
    return snapshot.model_copy(update={"marks": marks, "marks_to_confirm": notes})


def _mark(snapshot: JumpSnapshot, offering: Offering, mine: list[Task], record: PointRecord | None, used: set[str], notes: list[str]) -> Mark | None:
    stage, end = stage_of(offering, mine), activity_end(offering)
    if stage in (None, "chosen"):
        return None
    pressed = max((t.done_at for t in mine if t.done_at and t.type in ("request_point", "check_point")), default=None)
    newer = pressed is not None and pressed > snapshot.synced_at  # 엑셀을 받은 뒤에 누른 버튼
    if record and record.status == "approved" or record and record.status == "rejected" and not newer:
        return None  # 승인은 이미 점수에 들어 있고, 반려는 다시 신청해야 한다.
    # 포인트를 직접 신청하는 활동은 신청한 뒤부터 센다.
    counted = stage in ("claimed", "approved") or stage == "attended" and offering.point_entry != "student"
    if record and record.status != "rejected":
        stage, counted = "approved" if stage == "approved" and newer else "claimed", True
    elif counted and record is None and not newer:
        # 엑셀이 더 새것이면 엑셀을 따른다. 이름이 다르게 들어갔을 수 있어 더하면 두 번 세게 된다.
        if same := _same(snapshot, offering, used):
            used.add(same.point_id)
            notes.append(f"{offering.name}: JUMP의 '{same.program_name}' 기록과 같은 활동으로 보여 따로 더하지 않았습니다.")
            counted = False
        elif not snapshot.has_points and snapshot.belt_items and (end is None or end <= snapshot.synced_at):
            notes.append(f"{offering.name}: 이수현황에 이미 들어 있을 수 있어 더하지 않았습니다. 포인트 승인내역 엑셀도 올려 주세요.")
            counted = False
        elif snapshot.has_points and _should_be_there(snapshot, offering, stage, pressed, end):
            if stage != "attended":
                notes.append(f"{offering.name}: 새로 올린 엑셀에서 찾지 못해 더하지 않았습니다. 다른 이름으로 들어갔는지 확인해 주세요.")
            counted = False
    elif counted and record is None and (same := _same(snapshot, offering, used)):
        # 버튼을 나중에 눌렀어도 기록은 먼저 올라와 있을 수 있다.
        used.add(same.point_id)
        notes.append(f"{offering.name}: JUMP의 '{same.program_name}' 기록과 같은 활동으로 보여 따로 더하지 않았습니다.")
        counted = False
    return Mark(
        program_key=offering.program_key, offering_id=offering.offering_id, name=offering.name, stage=stage, activity_code=offering.activity_code,
        sure=offering.code_basis not in ("guess", "none"), points=offering.claimed_points.value if offering.claimed_points.confirmed else None,
        counted=counted, point_id=record.point_id if record and record.status != "rejected" else None, day=end.date() if end else None,
    )


def _should_be_there(snapshot: JumpSnapshot, offering: Offering, stage: MarkStage, pressed: datetime | None, end: datetime | None) -> bool:
    """이 엑셀에 기록이 있어야 하는 때인지. 부서가 넣는 활동은 2주까지 기다린다."""
    if stage in ("claimed", "approved") and pressed:
        return True  # 버튼을 누른 뒤에 받은 엑셀이다.
    return end is not None and snapshot.synced_at >= end + timedelta(days=REVIEW_DAYS)


def _same(snapshot: JumpSnapshot, offering: Offering, used: set[str]) -> PointRecord | None:
    """이름은 다르지만 종류, 점수, 때가 같은 기록."""
    end = activity_end(offering)
    first = min((s.date for s in offering.sessions), default=offering.posted_at)
    if end is None or first is None or offering.claimed_points.value is None:
        return None
    return next((
        r for r in snapshot.points
        if r.point_id not in used and r.status in ("submitted", "approved") and r.points == offering.claimed_points.value
        and code_of(r) == offering.activity_code and r.submitted_at and first <= r.submitted_at <= end.date() + timedelta(days=30)
    ), None)


# --- 묻고 답하기 -------------------------------------------------------------------


def check_ins(snapshot: JumpSnapshot, offerings: Sequence[Offering], tasks: Sequence[Task], now: datetime) -> list[CheckIn]:
    """고른 활동마다 지금 단계와 누를 버튼. 지금 답이 필요한 것부터 돌려준다. 포인트까지 확인된 활동은 뺀다."""
    current = my_days((o for o in offerings if not o.cancelled), list(tasks))
    links, found = link_records(current, snapshot.points), []
    for offering in current:
        mine, record = _mine(offering, tasks), links.get(offering.program_key)
        stage = stage_of(offering, mine)
        if stage is None or record and record.status == "approved":
            continue
        if record and record.status == "rejected":
            pressed = max((t.done_at for t in mine if t.type == "request_point" and t.done_at), default=None)
            if pressed is None or pressed <= snapshot.synced_at:
                found.append(_check_in(offering, "attended", True, "포인트가 반려됐어요. 고쳐서 다시 신청하셨나요?", [("다시 신청했어요", "claimed")]))
                continue
        elif record and stage != "approved":
            stage = "claimed"
        found.append(_check_in(offering, stage, *_question(offering, stage, now)))
    return sorted(found, key=lambda c: (not c.ask, _STAGES.index(c.stage)))


def dropped(offering: Offering) -> CheckIn:
    """할 일에서 뺀 직후에 보여줄 되돌리기 버튼."""
    return _check_in(offering, "chosen", False, "할 일에서 뺀 활동이에요.", [_UNDO])


def _check_in(offering: Offering, stage: MarkStage, ask: bool, text: str, buttons: list[tuple[str, str]]) -> CheckIn:
    return CheckIn(
        program_key=offering.program_key, offering_id=offering.offering_id, name=offering.name, stage=stage, ask=ask, text=text,
        points=offering.claimed_points.value if offering.claimed_points.confirmed else None,
        buttons=[Button(label=label, action=action, offering_id=offering.offering_id) for label, action in buttons], source_url=offering.source_url,
    )


def _question(offering: Offering, stage: MarkStage, now: datetime) -> tuple[bool, str, list[tuple[str, str]]]:
    end, day = activity_end(offering), _first_done_day(offering)
    if stage == "chosen":
        did = _APPLIED.get(offering.activity_code, "신청했어요")
        closes, opens = offering.apply_close_at, offering.apply_open_at
        if apply_over(offering, now):
            return True, f"신청이 끝났어요. {did.replace('했어요', '하셨나요?')}", [(did, "applied"), ("안 했어요", "missed")]
        if opens.confirmed and opens.value > now:
            return False, f"신청은 {say_when(opens.value)}에 열려요.", [("빼기", "missed")]
        until = f" {say_deadline(closes.value)}까지예요." if closes.confirmed else " 마감일은 공지에서 확인해 주세요."
        return False, f"아직 신청 전이에요.{until}", [(did, "applied"), ("빼기", "missed")]
    if stage == "applied":
        if day and now.date() < day:
            return False, _when_to_go(offering), [("못 가요", "missed"), _UNDO]
        return end is not None and now >= end, "다녀오셨나요?", [("다녀왔어요", "attended"), ("못 갔어요", "missed")]
    if stage == "attended" and offering.point_entry == "student":
        return True, "포인트를 JUMP에서 직접 신청해야 해요. 신청하셨나요?", [("포인트 신청했어요", "claimed"), _UNDO]
    if stage in ("attended", "claimed"):
        late = end is not None and now >= end + timedelta(days=REVIEW_DAYS)
        return late, "포인트가 들어왔나요?" if late else "포인트 승인을 기다리고 있어요.", [("포인트 들어왔어요", "approved"), _UNDO]
    return False, "포인트가 들어왔다고 표시하셨어요. 다음에 엑셀을 올리시면 확인해 드릴게요.", [_UNDO]


def _when_to_go(offering: Offering) -> str:
    end = activity_end(offering)
    sessions = offering.sessions if offering.sessions_state != "check" else []
    if end is None:
        return "참여하는 날은 공지에서 확인해 주세요."
    first = min(sessions, key=lambda s: (s.date, s.start or time(0)), default=None)
    if first is None or first.date != end.date() and offering.attendance_rule == "choose_one":
        days = ", ".join(dict.fromkeys(say_day(s.date) for s in sessions[:4]))
        return f"{days} 중 고르신 날에 참여하시면 돼요." if days else f"{say_day(end.date())}까지 참여하시면 돼요."
    if first.date == end.date():
        return f"{say_day(first.date)}{f' {first.start:%H:%M}' if first.start else ''}에 참여하시면 돼요."
    return f"{say_day(first.date)}부터 {say_day(end.date())}까지 참여하시면 돼요."


def say_pressed(offering: Offering, action: str, before: RequirementStatus, after: RequirementStatus, now: datetime) -> list[str]:
    """버튼을 누른 뒤 비서가 하는 말."""
    points = offering.claimed_points
    worth = f"{points.value:g}점을" if points.confirmed and points.value is not None else "이 활동을"
    row = next((a for a in after.pending.activities if a.program_key == offering.program_key), None) if after.pending else None
    counted, lines = bool(row and row.counted), []
    if action == "applied":
        day = _first_done_day(offering)
        if offering.attendance_rule == "none":
            lines.append(f"표시했어요. {worth} 승인 대기에 넣었어요." if counted else "표시했어요.")
        else:
            lines.append("신청한 것으로 표시했어요." + (f" {_when_to_go(offering)}" if day is None or now.date() <= day else ""))
    elif action == "attended":
        if offering.point_entry == "student":
            lines.append("수고하셨어요. 이 활동은 포인트를 JUMP에서 직접 신청해야 해요. 수료증 같은 증빙을 PDF로 준비해 주세요.")
        else:
            lines.append(f"수고하셨어요. {worth} 승인 대기에 넣었어요." if counted else "수고하셨어요.")
            lines.append("포인트는 주관 부서가 넣어 줘요." if offering.point_entry == "org" else "포인트를 부서가 넣는지, 직접 신청하는지 공지에서 확인해 주세요.")
    elif action == "claimed":
        lines.append((f"{worth} 승인 대기에 넣었어요." if counted else "신청한 것으로 표시했어요.") + f" 보통 {REVIEW_DAYS // 7}주 안에 승인돼요.")
    elif action == "approved":
        lines.append("포인트가 들어온 것으로 표시했어요. 엑셀은 지금 올리지 않으셔도 돼요.")
    elif action == "missed":
        lines.append("할 일에서 뺐어요. 잘못 누르셨으면 되돌릴 수 있어요.")
    else:
        lines.append("되돌렸어요.")
    lines += _progress(before, after)
    if after.pending and after.pending.ready and not (before.pending and before.pending.ready):
        lines.append(f"표시하신 대로면 {after.belt}에 필요한 것을 모두 채웠어요. 벨트를 신청하기 전에 JUMP 엑셀을 올려 주시면 확인해 드릴게요.")
    return lines


def _progress(before: RequirementStatus, after: RequirementStatus) -> list[str]:
    left = lambda s: (s.pending.elective_left, s.pending.total_left) if s.pending else (s.elective.need, s.total.need)
    was = {i.item_id: i.status for i in before.items}
    lines = [
        f"{after.belt} 필수 '{i.name}' 항목은 엑셀로 확인만 하면 돼요." if after.pending and all(
            a.stage == "approved" for a in after.pending.activities if a.item_id == i.item_id and a.counted) else f"승인되면 {after.belt} 필수 '{i.name}' 항목이 채워져요."
        for i in after.items if i.status == "waiting" and was.get(i.item_id) in ("missing", "unknown")
    ]
    for label, old, new in zip(("선택 점수는", "총점은"), left(before), left(after)):
        if old != new and new is not None:
            lines.append(f"{after.belt} {label} 이제 {new:g}점 남아요." if new else f"{after.belt} {label} 다 채워져요.")
    return lines
