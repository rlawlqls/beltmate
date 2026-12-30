"""① 남은 요건 계산 (M1).

JUMP 엑셀이 있으면 그 결과를 그대로 따른다. 없으면 승인된 포인트로 계산하되
JUMP에 반영된 것을 확인하지 못했으므로 `done` 대신 `waiting`으로 둔다.
"""

from __future__ import annotations

from datetime import date

from .contracts import (
    Belt,
    BeltItem,
    BeltItemDetail,
    ElectiveStatus,
    Fill,
    JumpSnapshot,
    PointRecord,
    Progress,
    RequirementStatus,
    StatusItem,
    StatusSummary,
    Student,
    TotalStatus,
)
from .jump_excel import number_of
from .rules import activity_name, belt_rule, belts_before, code_of, language_levels


def next_belt(student: Student, snapshot: JumpSnapshot | None = None) -> tuple[Belt, list[Belt]]:
    """지금 채워야 할 벨트와, 목표까지 먼저 취득해야 하는 벨트."""
    # 프로필과 JUMP 자료 중 한쪽만 고쳤을 수 있어 더 높은 벨트를 따른다.
    known = [student.current_belt, (snapshot.current_belt if snapshot else None) or "NONE"]
    before = min((belts_before(belt, student.target_belt) for belt in known), key=len)
    return (before[0] if before else student.target_belt), before


def requirement_status(
    student: Student, snapshot: JumpSnapshot, belt: Belt | None = None
) -> RequirementStatus:
    """belt를 주면 그 벨트를, 없으면 지금 채워야 할 벨트를 계산한다."""
    active, before = next_belt(student, snapshot)
    belt = belt or active
    items = [item for item in snapshot.belt_items if item.belt == belt]
    calculated = _Calculated(belt, snapshot)
    if items:
        status = _from_jump(student, snapshot, belt, items, calculated)
    else:
        status = calculated.status(student)
    status.blocked_by = [b for b in before if b != belt]
    minimum = belt_rule(belt).get("min_grade")
    if minimum and (student.grade is None or student.grade < minimum):
        status.to_confirm.append(f"{belt} 벨트는 {minimum}학년부터 취득할 수 있습니다.")
    return status


# --- JUMP 엑셀을 그대로 읽는 경우 ------------------------------------------


def _from_jump(
    student: Student, snapshot: JumpSnapshot, belt: Belt, items: list[BeltItem], calculated: _Calculated
) -> RequirementStatus:
    rule = belt_rule(belt)
    required, confirm = [], []
    unmatched = [item for item in items if item.section == "required"]
    for spec in rule["required"]:
        source = next((i for i in unmatched if spec["match"].replace(" ", "") in i.name.replace(" ", "")), None)
        if source is None:
            required.append(_unknown_item(spec))
            confirm.append(f"엑셀에서 '{spec['name']}' 항목을 찾지 못했습니다.")
            continue
        unmatched.remove(source)
        required.append(_jump_item(spec, source, calculated))
    for item in unmatched:
        confirm.append(f"규칙에 없는 필수항목 '{item.name}'이 있습니다. 매뉴얼을 확인해 주세요.")

    elective_item = next((i for i in items if i.section == "elective"), None)
    elective = ElectiveStatus(earned=0, min=rule["elective_min"], need=rule["elective_min"])
    if elective_item:
        elective = ElectiveStatus(
            earned=sum(d.earned or 0 for d in elective_item.details),
            min=number_of(elective_item.required),
            need=0 if elective_item.reflected else number_of(elective_item.short),
            breakdown=[d for d in elective_item.details if d.earned],
        )
        if elective.min != rule["elective_min"]:
            confirm.append("선택 항목 기준 점수가 알고 있던 규칙과 다릅니다. JUMP 기준을 따릅니다.")
        if snapshot.points and calculated.elective != elective.earned:
            confirm.append(
                f"선택 점수가 JUMP는 {elective.earned:g}점, 승인내역 계산은 {calculated.elective:g}점입니다. JUMP를 따릅니다."
            )

    total_item = next(i for i in items if i.section == "total")
    total_min = number_of(total_item.required)
    earned = snapshot.total_points
    if total_item.reflected:
        need = 0.0
    elif total_item.short:
        need = number_of(total_item.short)
    else:
        need = None if earned is None else max(total_min - earned, 0)
    if earned is None and need is not None and not total_item.reflected:
        earned = total_min - need
    return _assemble(
        student, snapshot, belt, required, elective,
        TotalStatus(earned=earned, min=total_min, need=need), "excel", confirm,
    )


def _jump_item(spec: dict, source: BeltItem, calculated: _Calculated) -> StatusItem:
    need = max((number_of(d.required) for d in source.details), default=spec["need"])
    if source.reflected:
        have, status, note = need, "done", ""
    else:
        have = max((number_of(d.required) - number_of(d.short) for d in source.details), default=0)
        status, note = "missing", ""
        if source.reflected is None:
            status, note = "unknown", "JUMP의 이수 여부를 읽지 못했습니다."
        elif calculated.satisfied(spec) and spec["codes"] != ["BOOK"]:
            status, note = "waiting", "포인트는 승인됐지만 JUMP 이수현황에는 아직 반영되지 않았습니다."
        elif calculated.submitted(spec):
            status, note = "waiting", "포인트 승인을 기다리고 있습니다."
    return StatusItem(
        item_id=spec["id"], name=spec["name"], status=status, options=source.details,
        progress=Progress(have=have, need=need, short=max(need - have, 0), unit=spec["unit"]),
        how=spec["how"], self_service=spec.get("self_service", False), note=note,
    )


def _unknown_item(spec: dict) -> StatusItem:
    return StatusItem(
        item_id=spec["id"], name=spec["name"], status="unknown",
        progress=Progress(have=0, need=spec["need"], short=spec["need"], unit=spec["unit"]),
        how=spec["how"], self_service=spec.get("self_service", False),
    )


# --- 승인된 포인트로 계산하는 경우 -----------------------------------------


class _Calculated:
    def __init__(self, belt: Belt, snapshot: JumpSnapshot):
        self.belt = belt
        self.snapshot = snapshot
        self.rule = belt_rule(belt)
        since = self.rule.get("points_from")
        self.since = date.fromisoformat(since) if since else None
        self.points = [r for r in snapshot.points if self._in_period(r)]
        self.approved = [r for r in self.points if r.status == "approved"]
        self.by_code: dict[str, float] = {}
        for record in self.approved:
            code = code_of(record)
            if code in self.rule["elective"]:
                self.by_code[code] = self.by_code.get(code, 0) + record.points
        self.elective = sum(self.by_code.values())

    def _in_period(self, record: PointRecord) -> bool:
        if self.since is None:
            return True
        day = record.decided_at or record.submitted_at
        return day is not None and day >= self.since

    def _count(self, spec: dict) -> float:
        if spec["codes"] == ["BOOK"]:
            in_file = sum(code_of(r) == "BOOK" for r in self.approved)
            return max(in_file, self.snapshot.book_count or 0)
        if "level" in spec:
            certain, _ = language_levels(self.approved)
            return 1 if certain >= spec["level"] else 0
        return sum(code_of(r) in spec["codes"] for r in self.approved)

    def satisfied(self, spec: dict) -> bool:
        return self._count(spec) >= spec["need"]

    def submitted(self, spec: dict) -> bool:
        return any(r.status == "submitted" and code_of(r) in spec["codes"] for r in self.points)

    def _item(self, spec: dict) -> StatusItem:
        need = spec["need"]
        have = min(self._count(spec), need)
        status, note = "missing", ""
        if have >= need:
            status, note = "waiting", "승인된 포인트로 계산한 결과입니다. JUMP 이수현황에서 반영을 확인해 주세요."
        elif "level" in spec and language_levels(self.approved)[1] >= spec["level"]:
            status, note = "unknown", "점수로는 등급을 확정할 수 없습니다. JUMP 이수현황을 확인해 주세요."
        elif self.submitted(spec):
            status, note = "waiting", "포인트 승인을 기다리고 있습니다."
        return StatusItem(
            item_id=spec["id"], name=spec["name"], status=status, note=note, how=spec["how"],
            progress=Progress(have=have, need=need, short=need - have, unit=spec["unit"]),
            self_service=spec.get("self_service", False),
        )

    def status(self, student: Student) -> RequirementStatus:
        total_min, elective_min = self.rule["total_min"], self.rule["elective_min"]
        if self.since:
            earned = sum(r.points for r in self.approved) if self.snapshot.has_points else None
        else:
            earned = self.snapshot.total_points
        return _assemble(
            student, self.snapshot, self.belt, [self._item(spec) for spec in self.rule["required"]],
            ElectiveStatus(
                earned=self.elective, min=elective_min, need=max(elective_min - self.elective, 0),
                breakdown=[BeltItemDetail(name=activity_name(c), earned=p) for c, p in self.by_code.items()],
            ),
            TotalStatus(earned=earned, min=total_min, need=None if earned is None else max(total_min - earned, 0)),
            "calculated",
            [f"{self.belt} 벨트이수현황 엑셀이 없어 승인된 포인트로 계산했습니다."],
        )


def _assemble(student, snapshot, belt, required, elective, total, origin, confirm) -> RequirementStatus:
    if total.need is None:
        confirm.append("총점을 알 수 없습니다. 포인트 승인내역 엑셀을 올려 주세요.")
    elif snapshot.total_is_estimate and total.earned is not None:
        confirm.append(
            f"총점에 독서감상문 {snapshot.book_count}권을 권당 15점으로 추정해 더했습니다."
            if snapshot.book_count
            else "총점에 독서감상문 점수가 빠져 있을 수 있습니다."
        )
    done = sum(item.status == "done" for item in required)
    return RequirementStatus(
        student_id=student.student_id, belt=belt, target_belt=student.target_belt,
        summary=StatusSummary(required_done=done, required_total=len(required)),
        items=sorted(required, key=lambda item: item.status == "done"),
        elective=elective, total=total,
        complete=origin == "excel" and done == len(required) and elective.need == 0 and total.need == 0,
        data_origin=origin, synced_at=snapshot.synced_at, to_confirm=confirm,
    )


# --- 활동 하나가 무엇을 채우는지 -------------------------------------------


def fills_of(status: RequirementStatus, code: str, points: float) -> list[Fill]:
    """이 활동으로 채워지는 요건. 중요한 것(필수 → 선택 → 총점)부터 돌려준다."""
    rule = belt_rule(status.belt)
    fills = []
    for spec in rule["required"]:
        if code not in spec["codes"]:
            continue
        item = next(i for i in status.items if i.item_id == spec["id"])
        if item.status in ("missing", "unknown"):
            fills.append(Fill(belt=status.belt, kind="required", points=points, item_id=spec["id"], label=spec["name"]))
    if code in rule["elective"] and status.elective.need > 0:
        fills.append(Fill(belt=status.belt, kind="elective", points=points, label=activity_name(code)))
    if points > 0 and status.total.need is not None and status.total.need > 0:
        fills.append(Fill(belt=status.belt, kind="total", points=points, label=activity_name(code)))
    return fills
