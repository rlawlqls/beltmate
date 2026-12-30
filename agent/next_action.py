"""⑥ 포인트 결과를 보고 다음에 할 일을 정한다 (M4)."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .contracts import JumpSnapshot, Model, Offering, PointRecord, RequirementStatus, Student, Task
from .rules import activities, belt_rule, code_of
from .tasks import REVIEW_DAYS, activity_end, point_task, task_key

URGENT_DAYS = 7

# (반려 사유에 나오는 말, 할 일 제목, 방법)
_FIXES = [
    (r"중복|이미\s*(?:인정|신청|지급)", "중복 신청인지 확인", "JUMP 승인내역에 같은 활동이 이미 있는지 확인합니다. 있으면 다시 신청하지 않습니다."),
    (r"서명|직인|날인|확인서", "주관 부서 확인을 받아 다시 신청", "확인서에 서명이나 직인을 받아 PDF로 첨부합니다."),
    (r"항목|분류|구분|카테고리", "알맞은 항목으로 다시 신청", "매뉴얼의 활동 항목을 확인하고 JUMP에서 항목을 바꿔 신청합니다."),
    (r"증빙|첨부|파일|PDF|서류|이수증|수료증|누락|식별|흐", "증빙을 보완해 다시 신청", "이름, 활동명, 날짜가 보이는 증빙을 PDF로 첨부합니다."),
    (r"점수|시간", "점수와 활동 시간을 고쳐 다시 신청", "증빙에 적힌 시간에 맞는 점수로 신청합니다."),
]


class Change(Model):
    """이전 동기화와 달라진 점."""

    kind: str  # approved, rejected, reflected, unreflected, total
    label: str
    point_id: str | None = None
    before: str = ""
    after: str = ""


class NextActions(Model):
    tasks: list[Task] = []
    waiting: list[str] = []
    finished_task_keys: list[str] = []


def link_record(offering: Offering, records: list[PointRecord]) -> PointRecord | None:
    """공지 활동과 JUMP 기록을 잇는다. 하나로 좁혀지지 않으면 잇지 않는다."""
    direct = [r for r in records if r.offering_id == offering.offering_id]
    if direct:
        return max(direct, key=lambda r: (r.submitted_at or date.min))
    if offering.sessions:
        since = min(s.date for s in offering.sessions)
    elif offering.apply_open_at.confirmed:
        since = offering.apply_open_at.value.date()
    else:
        # 언제 한 활동인지 모르면 지난해의 같은 이름 활동과 헷갈릴 수 있다.
        return None
    name = _plain(offering.name)
    found = [
        r for r in records
        if r.submitted_at and since <= r.submitted_at <= since + timedelta(days=180)
        and min(len(name), len(_plain(r.program_name))) >= 4
        and (name in _plain(r.program_name) or _plain(r.program_name) in name)
    ]
    return found[0] if len(found) == 1 else None


def _plain(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]|안내|참여자?|모집|신청|\d{4}학?년도?", "", text)


def next_actions(
    student: Student,
    snapshot: JumpSnapshot,
    status: RequirementStatus,
    joined: list[Offering],
    now: datetime,
    point_deadline: datetime | None = None,
) -> NextActions:
    """joined는 학생이 신청하거나 참여한 활동이다. point_deadline은 학기별 포인트 신청 마감."""
    result = NextActions()
    linked: set[str] = set()
    for offering in joined:
        record = link_record(offering, snapshot.points)
        if record is None:
            _without_record(student, offering, now, point_deadline, result)
            continue
        linked.add(record.point_id)
        base = task_key(student.student_id, offering.program_key, "")
        if record.status in ("submitted", "approved"):
            result.finished_task_keys.append(f"{base}:request_point")
        if record.status == "approved":
            result.finished_task_keys.append(f"{base}:check_point")
        _with_record(student, record, now, point_deadline, result, offering)
    for record in snapshot.points:
        if record.point_id not in linked:
            _with_record(student, record, now, point_deadline, result, None)
    _not_reflected(student, snapshot, status, result)
    result.tasks.sort(key=lambda t: (t.priority, t.due_at or datetime.max, t.task_key))
    return result


def _without_record(student, offering, now, point_deadline, result) -> None:
    end = activity_end(offering)
    if end is None or end > now:
        return
    if offering.point_entry == "student":
        task = point_task(student, offering, now)
        result.tasks.append(_before(task, point_deadline, now))
        return
    if now <= end + timedelta(days=REVIEW_DAYS):
        result.waiting.append(f"{offering.name}: 주관 부서의 포인트 입력을 기다리고 있습니다.")
        return
    result.tasks.append(
        _ask(student, offering.program_key, f"{offering.name} 포인트 입력 여부 문의", _office(offering, None),
             f"활동이 끝난 지 {(now - end).days}일이 지났지만 JUMP에 기록이 없습니다.", now, point_deadline, offering)
    )


def _with_record(student, record: PointRecord, now, point_deadline, result, offering) -> None:
    key = offering.program_key if offering else record.point_id
    name = record.program_name or record.subcategory or record.category
    office = _office(offering, record)
    if record.status == "submitted":
        days = (now.date() - record.submitted_at).days if record.submitted_at else None
        if days is not None and days > REVIEW_DAYS:
            result.tasks.append(
                _ask(student, key, f"{name} 포인트 처리 상태 문의", office,
                     f"신청한 지 {days}일이 지났습니다. 보통 {REVIEW_DAYS}일 안에 승인됩니다.", now, point_deadline, offering)
            )
        else:
            result.waiting.append(f"{name}: 포인트 승인을 기다리고 있습니다.")
    elif record.status == "rejected":
        result.tasks.append(_rejected(student, record, key, name, office, now, point_deadline, offering))
    elif record.status == "unknown":
        result.tasks.append(
            _ask(student, key, f"{name} 처리 상태 확인", office,
                 f"JUMP의 승인구분이 '{record.status_text or '빈칸'}'입니다. 뜻을 확인해 주세요.", now, None, offering)
        )


def _rejected(student, record, key, name, office, now, point_deadline, offering) -> Task:
    reason = (record.reject_reason or "").strip()
    fix = next(((title, how) for pattern, title, how in _FIXES if re.search(pattern, reason, re.I)), None)
    if not fix:
        # 사유가 없거나 처음 보는 사유면 추측하지 않는다.
        why = f"반려 사유: {reason}" if reason else "JUMP에 반려 사유가 적혀 있지 않습니다."
        return _ask(student, key, f"{name} 반려 사유 문의", office, why, now, point_deadline, offering, priority=1)
    title, how = fix
    return _before(
        Task(
            task_key=task_key(student.student_id, key, "fix_reject", record.point_id),
            student_id=student.student_id, offering_id=offering.offering_id if offering else None,
            program_key=offering.program_key if offering else None, type="fix_reject",
            title=f"{name}: {title}", reason=f"반려 사유: {reason}. {how}", priority=1,
            source_url=offering.source_url if offering else "",
        ),
        point_deadline, now,
    )


def _not_reflected(student, snapshot, status: RequirementStatus, result) -> None:
    """포인트는 승인됐는데 벨트 이수현황에 없는 항목은 완료로 치지 않는다."""
    approved = {code_of(r) for r in snapshot.points if r.status == "approved"}
    codes = {spec["id"]: set(spec["codes"]) for spec in belt_rule(status.belt)["required"]}
    items = [i for i in status.items if i.status == "waiting" and approved & codes[i.item_id]]
    if not items:
        return
    if status.data_origin == "calculated":
        result.tasks.append(
            Task(
                task_key=task_key(student.student_id, status.belt, "check_point"), student_id=student.student_id,
                type="check_point", priority=3, title=f"{status.belt} 벨트이수현황 엑셀 올리기",
                reason=f"승인된 포인트로 보면 {len(items)}개 항목이 채워졌습니다. JUMP에 반영됐는지 확인하려면 엑셀이 필요합니다.",
            )
        )
        return
    for item in items:
        result.tasks.append(
            Task(
                task_key=task_key(student.student_id, item.item_id, "check_point"), student_id=student.student_id,
                type="check_point", priority=3, title=f"{status.belt} '{item.name}' 이수 반영 확인",
                reason="포인트는 승인됐지만 JUMP 이수현황에 반영되지 않았습니다. 취업진로지원과(270-4833)에 확인해 주세요.",
            )
        )


def _office(offering: Offering | None, record: PointRecord | None) -> str:
    code = record and code_of(record) or offering and offering.activity_code or "OTHER"
    office = activities().get(code, {}).get("office", "취업진로지원과")
    if office in ("주관 부서", "소속 학과") and offering and offering.organizer:
        return offering.organizer
    if offering and record is None and offering.organizer:
        return offering.organizer
    return office


def _ask(student, key, title, office, why, now, point_deadline, offering, priority=2) -> Task:
    return _before(
        Task(
            task_key=task_key(student.student_id, key, "ask_office"), student_id=student.student_id,
            offering_id=offering.offering_id if offering else None, program_key=offering.program_key if offering else None,
            type="ask_office", title=title, reason=f"{why} 문의: {office}", priority=priority,
            source_url=offering.source_url if offering else "",
        ),
        point_deadline, now,
    )


def _before(task: Task, point_deadline: datetime | None, now: datetime) -> Task:
    """학기별 포인트 신청 마감이 가까우면 맨 위로 올린다."""
    if point_deadline is None or point_deadline < now:
        return task
    task.due_at = min(filter(None, [task.due_at, point_deadline]))
    if point_deadline - now <= timedelta(days=URGENT_DAYS):
        task.priority = 0
        task.reason += f" 포인트 신청 마감이 {point_deadline.month}월 {point_deadline.day}일입니다."
    return task


# --- 새로 받은 JUMP 자료 비교 ----------------------------------------------


def compare(old: JumpSnapshot, new: JumpSnapshot) -> list[Change]:
    """승인, 반려, 이수 반영이 새로 생겼는지 찾는다. 새 자료에 없는 벨트는 비교하지 않는다."""
    changes = []
    before = {r.point_id: r for r in old.points}
    for record in new.points:
        last = before.get(record.point_id)
        if (last is None or last.status != record.status) and record.status in ("approved", "rejected"):
            changes.append(
                Change(kind=record.status, label=record.program_name or record.subcategory, point_id=record.point_id,
                       before=last.status if last else "", after=record.status)
            )
    items = {(i.belt, i.section, i.name): i for i in old.belt_items}
    for item in new.belt_items:
        last = items.get((item.belt, item.section, item.name))
        if last is None or last.reflected == item.reflected or item.reflected is None:
            continue
        changes.append(
            Change(kind="reflected" if item.reflected else "unreflected", label=f"{item.belt} {item.name}",
                   before=last.short or "", after=item.short or "이수")
        )
    if None not in (old.total_points, new.total_points) and old.total_points != new.total_points:
        changes.append(Change(kind="total", label="총점", before=f"{old.total_points:g}", after=f"{new.total_points:g}"))
    return changes
