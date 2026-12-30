"""⑥ 포인트 결과를 보고 다음에 할 일을 정한다 (M4)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import NamedTuple

from .contracts import JumpSnapshot, Model, Offering, PointRecord, RequirementStatus, Student, Task
from .match import say_deadline
from .rules import activities, belt_rule, code_of
from .tasks import REVIEW_DAYS, activity_end, applied, by_program, my_days, point_task, task_key

URGENT_DAYS = 7
_POINTS_FILE = "POINTS"  # 승인내역 엑셀을 올리는 할 일의 키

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
    to_confirm: list[str] = []  # 학생에게 물어볼 것


class Following(NamedTuple):
    """학생이 고른 활동을 어디까지 진행했는지."""

    chosen: list[Offering]  # 고르고 취소하지 않은 활동
    joined: list[Offering]  # 신청을 마쳤거나 JUMP에 기록이 있는 활동
    unsure: list[Offering]  # 신청 마감이 지났는데 신청했는지 모르는 활동
    links: dict[str, PointRecord]


def following(tasks: list[Task], offerings: list[Offering], snapshot: JumpSnapshot, now: datetime) -> Following:
    current = my_days((o for o in offerings if not o.cancelled), tasks)
    links = link_records(current, snapshot.points)
    mine = by_program(tasks)
    chosen = [o for o in current if o.program_key in mine]
    joined = [o for o in current if o.program_key in links or o.program_key in mine and applied(mine[o.program_key])]
    unsure = [
        o for o in chosen if o not in joined and apply_over(o, now)
        and any(t.type == "apply" and t.status == "todo" for t in mine[o.program_key])
    ]
    return Following(chosen, joined, unsure, links)


def apply_over(offering: Offering, now: datetime) -> bool:
    closes, end = offering.apply_close_at, activity_end(offering)
    return offering.closed or closes.confirmed and closes.value < now or end is not None and end < now


def ask_applied(offering: Offering) -> str:
    return f"{offering.name}: 신청했다면 신청 완료로 표시해 주세요."


def link_records(offerings: list[Offering], records: list[PointRecord]) -> dict[str, PointRecord]:
    """활동(program_key)마다 JUMP 기록을 잇는다. 기록 하나는 이름이 가장 잘 맞는 활동 하나에만 잇는다."""
    found: dict[str, list[tuple[int, PointRecord]]] = {}
    for record in records:
        fits = [(fit, o) for o in offerings if (fit := _fit(o, record))]
        top = max((fit[:2] for fit, _ in fits), default=None)
        fits = [(fit, o) for fit, o in fits if fit[:2] == top]
        if not fits or top[0] == 0 and len({_plain(o.name) for _, o in fits}) > 1:
            continue
        # 이름이 같은 활동이 여럿이면 기록 직전에 끝난 활동으로 본다.
        fit, offering = max(fits, key=lambda x: x[0])
        found.setdefault(offering.program_key, []).append((min(fit[0], 1), record))
    links = {}
    for key, rows in found.items():
        best = max(level for level, _ in rows)
        same = [r for level, r in rows if level == best]
        if best == 1 or len({_plain(r.program_name) for r in same}) == 1:
            links[key] = max(same, key=_outcome)
    return links


def _fit(offering: Offering, record: PointRecord) -> tuple | None:
    """(2: 번호 일치, 1: 이름 일치, 0: 이름 포함 / 겹친 글자 수 / 활동이 끝난 뒤인지 / 날짜 차이)"""
    if record.offering_id == offering.offering_id:
        return 2, 0, True, 0
    first = min((s.date for s in offering.sessions), default=None)
    opens = offering.apply_open_at.value.date() if offering.apply_open_at.confirmed else None
    since, day = offering.posted_at or opens or first, record.submitted_at
    other = _plain(record.program_name)
    names = [n for n in map(_plain, [offering.name, *offering.old_names]) if min(len(n), len(other)) >= 4 and (n in other or other in n)]
    # 언제 한 활동인지 모르면 지난해의 같은 이름 활동과 헷갈릴 수 있다.
    if not since or not day or not names:
        return None
    name = max(names, key=lambda n: (n == other, len(n)))
    moment = activity_end(offering)
    end = moment.date() if moment else max([since, *(s.date for s in offering.sessions)])
    if not since <= day <= end + timedelta(days=180):
        return None
    return int(name == other), min(len(name), len(other)), end <= day, -abs((day - end).days)


def _outcome(record: PointRecord) -> tuple[int, date]:
    return {"approved": 3, "submitted": 2}.get(record.status, 1), record.submitted_at or date.min


def _superseded(record: PointRecord, records: list[PointRecord]) -> bool:
    """반려된 뒤 같은 이름으로 다시 신청했거나 승인됐는지."""
    name = _plain(record.program_name)
    return record.status == "rejected" and any(
        r.status in ("submitted", "approved") and name and _plain(r.program_name) == name
        and r.submitted_at and record.submitted_at and r.submitted_at >= record.submitted_at
        for r in records
    )


@lru_cache(maxsize=4096)
def _plain(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]|안내|참여자?|모집|신청|\d{4}학?년도?", "", text)


def next_actions(
    student: Student,
    snapshot: JumpSnapshot,
    status: RequirementStatus,
    joined: list[Offering],
    now: datetime,
    point_deadline: datetime | None = None,
    links: dict[str, PointRecord] | None = None,
    settle: Sequence[Offering] = (),
) -> NextActions:
    """joined는 학생이 신청하거나 참여한 활동이다. point_deadline은 학기별 포인트 신청 마감.

    settle은 to_settle이 고른, 엑셀로 확인할 때가 된 활동이다. 평소에는 엑셀을 청하지 않고 버튼으로 묻는다.
    """
    result = NextActions()
    need_points: list[Offering] = []
    links = link_records(joined, snapshot.points) if links is None else links
    linked = {r.point_id for r in links.values()}
    for offering in joined:
        record = links.get(offering.program_key)
        if record is None:
            _without_record(student, offering, snapshot, now, point_deadline, result, need_points)
            continue
        base = task_key(student.student_id, offering.program_key, "")
        if record.status in ("submitted", "approved"):
            result.finished_task_keys += [f"{base}:apply", f"{base}:request_point"]
        if record.status == "approved":
            result.finished_task_keys.append(f"{base}:check_point")
        _with_record(student, record, now, point_deadline, result, offering)
    for record in snapshot.points:
        if record.point_id not in linked and not _superseded(record, snapshot.points):
            _with_record(student, record, now, point_deadline, result, None)
    _ask_points(student, list({o.program_key: o for o in [*need_points, *settle]}.values()), result)
    _not_reflected(student, snapshot, status, result)
    result.waiting = list(dict.fromkeys(result.waiting))
    result.tasks.sort(key=lambda t: (t.priority, t.due_at or datetime.max, t.task_key))
    return result


def _without_record(student, offering, snapshot, now, point_deadline, result, need_points: list[Offering]) -> None:
    end = activity_end(offering)
    if end is None or end > now:
        return
    unknown = not snapshot.has_points or unseen(offering, snapshot, now)
    if not snapshot.has_points and snapshot.belt_items and snapshot.synced_at >= end:
        # 활동 뒤에 이수현황만 올렸으면 이 활동이 들어 있는지 승인내역으로 확인해야 한다.
        need_points.append(offering)
    if offering.point_entry == "student":
        task = point_task(student, offering, now)
        result.tasks.append(_before(task, point_deadline, now))
    elif not unknown and now <= end + timedelta(days=REVIEW_DAYS):
        result.waiting.append(f"{offering.name}: 주관 부서의 포인트 입력을 기다리고 있습니다.")
    elif not unknown:
        result.tasks.append(
            _ask(student, offering.program_key, "missing", f"{offering.name} 포인트 입력 여부 문의", _office(offering, None),
                 f"활동이 끝난 지 {(now - end).days}일이 지났지만 JUMP에서 이 활동의 기록을 찾지 못했습니다.", now, point_deadline, offering)
        )


def unseen(offering: Offering, snapshot: JumpSnapshot, now: datetime) -> bool:
    """포인트가 들어왔을 때가 지났는데 그 뒤의 승인내역을 받지 못했는지. 이때는 기록이 없다고 말할 수 없다."""
    end = activity_end(offering)
    checkable = end and end + timedelta(days=REVIEW_DAYS)
    return bool(checkable) and now > checkable and not (snapshot.has_points and snapshot.synced_at >= checkable)


SETTLE_DAYS = 14  # 학기 포인트 신청 마감 며칠 전부터 엑셀로 확인할지
_LONG_DAYS = 60  # 학기 마감을 모르면 활동이 끝나고 이만큼 지났을 때부터 한 달 동안 확인한다


def to_settle(
    snapshot: JumpSnapshot, joined: Sequence[Offering], links: dict[str, PointRecord], now: datetime,
    point_deadline: datetime | None = None, ready: bool = False,
) -> list[Offering]:
    """엑셀로 확인할 때가 됐으면 확인할 활동을, 아니면 빈 목록을 돌려준다.

    학기 포인트 신청 마감이 가깝거나, 표시한 대로면 벨트를 다 채웠거나(ready), 활동이 끝나고 오래 지났을 때만 청한다.
    snapshot은 marks.carry를 거친 자료다.
    """
    marked = {m.program_key for m in snapshot.marks if m.counted}

    def open_(offering: Offering) -> bool:
        end, record = activity_end(offering), links.get(offering.program_key)
        if end is None or end > now or record and record.status != "submitted":
            return False
        if snapshot.has_points and snapshot.synced_at >= end and now - snapshot.synced_at < timedelta(days=SETTLE_DAYS):
            return False  # 며칠 전에 올린 엑셀이 있으면 또 청하지 않는다.
        return offering.program_key in marked or unseen(offering, snapshot, now)

    left = [o for o in joined if open_(o)]
    ahead = point_deadline is not None and now < point_deadline
    near = ahead and point_deadline <= now + timedelta(days=SETTLE_DAYS)
    late = not ahead and any(timedelta(days=_LONG_DAYS) <= now - activity_end(o) < timedelta(days=_LONG_DAYS + 30) for o in left)
    return left if near or ready or late else []


def _ask_points(student, offerings: list[Offering], result) -> None:
    if not offerings:
        return
    last = max(offerings, key=activity_end)
    result.tasks.append(
        Task(
            task_key=task_key(student.student_id, _POINTS_FILE, "check_point", last.program_key), student_id=student.student_id,
            type="check_point", priority=2, title="포인트 승인내역 엑셀 올리기", reason=why_upload(offerings),
        )
    )


def why_upload(offerings: list[Offering]) -> str:
    more = f" 외 {len(offerings) - 1}개" if len(offerings) > 1 else ""
    return f"{offerings[0].name}{more}의 포인트가 들어왔는지 확인하려면 JUMP에서 포인트 승인내역 엑셀을 새로 받아 올려야 합니다."


def why_ready(belt: str) -> str:
    return f"표시하신 대로면 {belt}에 필요한 것을 모두 채웠습니다. 벨트를 신청하기 전에 JUMP의 벨트이수현황과 포인트 승인내역 엑셀을 새로 받아 올려 주세요."


def _with_record(student, record: PointRecord, now, point_deadline, result, offering) -> None:
    key = offering.program_key if offering else record.point_id
    name = record.program_name or record.subcategory or record.category
    office = _office(offering, record)
    if record.status == "submitted":
        days = (now.date() - record.submitted_at).days if record.submitted_at else None
        if days is not None and days > REVIEW_DAYS:
            result.tasks.append(
                _ask(student, key, f"slow:{record.point_id}", f"{name} 포인트 처리 상태 문의", office,
                     f"신청한 지 {days}일이 지났습니다. 보통 {REVIEW_DAYS}일 안에 승인됩니다.", now, point_deadline, offering)
            )
        else:
            result.waiting.append(f"{name}: 포인트 승인을 기다리고 있습니다.")
    elif record.status == "rejected":
        result.tasks.append(_rejected(student, record, key, name, office, now, point_deadline, offering))
    elif record.status == "unknown":
        result.tasks.append(
            _ask(student, key, f"unknown:{record.point_id}", f"{name} 처리 상태 확인", office,
                 f"JUMP의 승인구분이 '{record.status_text or '빈칸'}'입니다. 뜻을 확인해 주세요.", now, None, offering)
        )


def _rejected(student, record, key, name, office, now, point_deadline, offering) -> Task:
    reason = (record.reject_reason or "").strip()
    fix = next(((title, how) for pattern, title, how in _FIXES if re.search(pattern, reason, re.I)), None)
    if not fix:
        # 사유가 없거나 처음 보는 사유면 추측하지 않는다.
        why = f"반려 사유: {reason}" if reason else "JUMP에 반려 사유가 적혀 있지 않습니다."
        return _ask(student, key, f"reject:{rejection_id(record)}", f"{name} 반려 사유 문의", office, why, now, point_deadline, offering, priority=1)
    title, how = fix
    return _before(
        Task(
            task_key=task_key(student.student_id, key, "fix_reject", rejection_id(record)),
            student_id=student.student_id, offering_id=offering.offering_id if offering else None,
            program_key=offering.program_key if offering else None, type="fix_reject",
            title=f"{name}: {title}", reason=f"반려 사유: {reason}. {how}", priority=1,
            source_url=offering.source_url if offering else "",
        ),
        point_deadline, now,
    )


def rejection_id(record: PointRecord) -> str:
    """같은 줄이 다른 사유로 다시 반려되면 달라지는 값."""
    return f"{record.point_id}:{_short(((record.reject_reason or '').strip(), str(record.decided_at)))}"


def _short(value) -> str:
    return hashlib.sha256(repr(value).encode()).hexdigest()[:8]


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
                task_key=task_key(student.student_id, status.belt, "check_point", _short(sorted(i.item_id for i in items))), student_id=student.student_id,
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


def _ask(student, key, kind, title, office, why, now, point_deadline, offering, priority=2) -> Task:
    return _before(
        Task(
            task_key=task_key(student.student_id, key, "ask_office", kind), student_id=student.student_id,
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
        task.reason += f" 포인트 신청 마감이 {say_deadline(point_deadline)}입니다."
    return task


def resolved(
    student: Student, snapshot: JumpSnapshot, status: RequirementStatus, tasks: list[Task], new_keys: set[str], programs: set[str]
) -> list[Task]:
    """새 자료로 보아 더는 필요 없는 후속 할 일. 판단할 엑셀을 올리지 않았으면 그대로 둔다."""
    unmet = {task_key(student.student_id, i.item_id, "check_point") for i in status.items if i.status != "done"}

    def over(task: Task) -> bool:
        if task.type in ("ask_office", "fix_reject"):
            return snapshot.has_points and (task.program_key is None or task.program_key in programs)
        if task.type != "check_point" or task.program_key:
            return False
        subject = task.task_key.partition(":check_point")[0]
        if any(key.startswith(f"{subject}:check_point:") for key in new_keys):  # 같은 엑셀을 청하는 새 할 일이 생겼다.
            return True
        if subject.endswith(f":{_POINTS_FILE}"):
            return snapshot.has_points
        other_belt = not subject.startswith(f"{student.student_id}:{status.belt}")
        return other_belt or status.data_origin == "excel" and task.task_key not in unmet

    return [t for t in tasks if t.status == "todo" and t.task_key not in new_keys and over(t)]


# --- 새로 받은 JUMP 자료 비교 ----------------------------------------------


def looks_older(old: JumpSnapshot, new: JumpSnapshot) -> bool:
    """승인됐던 기록이 사라지거나 총점이 줄었으면 전에 받아 둔 엑셀일 수 있다."""
    if not (old.has_points and new.has_points):
        return False
    ids = lambda s: {r.point_id for r in s.points if r.status == "approved"}
    # 책 권수가 빠지면 총점 추정치도 줄어드므로 권수가 같을 때만 총점을 견준다.
    same_books = old.book_count == new.book_count and None not in (old.total_points, new.total_points)
    return bool(ids(old) - ids(new)) or same_books and new.total_points < old.total_points


def compare(old: JumpSnapshot, new: JumpSnapshot) -> list[Change]:
    """승인, 반려, 이수 반영이 새로 생겼는지 찾는다. 새 자료에 없는 벨트는 비교하지 않는다."""
    changes = []
    before = {r.point_id: r for r in old.points}
    # 이전에 승인내역이 없었으면 무엇이 새로 승인됐는지 알 수 없다.
    for record in new.points if old.has_points else []:
        last = before.get(record.point_id)
        new_result = last is None or last.status != record.status or _rejected_again(last, record)
        if new_result and record.status in ("approved", "rejected"):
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


def _rejected_again(last: PointRecord, record: PointRecord) -> bool:
    """사유나 날짜를 나중에 채워 넣은 것은 새 반려가 아니다."""
    pairs = ((last.reject_reason, record.reject_reason), (last.decided_at, record.decided_at))
    return record.status == "rejected" and any(a and b and a != b for a, b in pairs)
