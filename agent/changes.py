"""M5 공지가 바뀌었을 때 무엇이 달라졌고 누구에게 어떻게 알릴지 정한다.

글자가 아니라 뽑은 값끼리 비교하므로 오타 수정에는 알림이 가지 않는다.
어느 한쪽이라도 확실하지 않은 값은 바뀐 것으로 단정하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .contracts import Eligibility, FieldChange, MatchResult, Offering, OfferingChange, Session
from .extract import squash
from .match import say_deadline, say_when

URGENT = timedelta(hours=48)


def compare_offerings(before: Offering, after: Offering) -> OfferingChange:
    if after.cancelled:
        fields = [] if before.cancelled else [FieldChange(kind="cancelled", text="활동이 취소됐습니다.")]
    else:
        fields = [
            *_closed(before, after), *_deadline(before, after), *_opens(before, after), *_sessions(before, after),
            *_documents(before, after), *_eligibility(before, after), *_points(before, after),
        ]
    return OfferingChange(program_key=after.program_key, offering_id=after.offering_id, name=after.name, fields=fields)


def _closed(old: Offering, new: Offering) -> list[FieldChange]:
    return [FieldChange(kind="closed", text="모집이 마감됐습니다.")] if new.closed and not old.closed else []


def _deadline(old: Offering, new: Offering) -> list[FieldChange]:
    a, b = old.apply_close_at, new.apply_close_at
    if b.confirmed and not a.confirmed:
        return [FieldChange(kind="deadline_set", after=say_deadline(b.value), text=f"신청 마감은 {say_deadline(b.value)}입니다.")]
    if a.confirmed and b.confirmed and a.value != b.value:
        later = b.value > a.value
        text = f"신청 마감이 {say_deadline(a.value)}에서 {say_deadline(b.value)}{'로 늦춰졌습니다' if later else '로 당겨졌습니다'}."
        return [FieldChange(kind="deadline_later" if later else "deadline_earlier", before=say_deadline(a.value), after=say_deadline(b.value), text=text)]
    if a.confirmed and b.value and b.state == "check":
        return [FieldChange(kind="deadline_unsure", before=say_deadline(a.value), after=b.note,
                            text=f"신청 마감 안내가 바뀐 것 같습니다. {b.note} 원문을 확인해 주세요.")]
    return []


def _opens(old: Offering, new: Offering) -> list[FieldChange]:
    a, b = old.apply_open_at, new.apply_open_at
    if not (a.confirmed and b.confirmed) or a.value == b.value:
        return []
    return [FieldChange(kind="opens", before=say_when(a.value), after=say_when(b.value),
                        text=f"신청 시작이 {say_when(a.value)}에서 {say_when(b.value)}로 바뀌었습니다.")]


def _sessions(old: Offering, new: Offering) -> list[FieldChange]:
    a, b = _fixed(old), _fixed(new)
    if a and b:
        if _times(a) == _times(b):
            return []
        # 날짜는 같고 한쪽에만 시각이 있으면 바뀐 것이 아니라 더 자세히 적힌 것이다.
        if {s.date for s in a} == {s.date for s in b} and not all(s.start for s in a):
            return [FieldChange(kind="sessions_set", after=say_sessions(b), text=f"활동 시간은 {say_sessions(b)}입니다.")]
        if {s.date for s in a} == {s.date for s in b} and not all(s.start for s in b):
            return []
        return [FieldChange(kind="sessions", before=say_sessions(a), after=say_sessions(b),
                            text=f"활동 일정이 {say_sessions(a)}에서 {say_sessions(b)}로 바뀌었습니다.")]
    if b and not old.sessions:
        return [FieldChange(kind="sessions_set", after=say_sessions(b), text=f"활동 일정은 {say_sessions(b)}입니다.")]
    if a and new.sessions:
        return [FieldChange(kind="sessions_unsure", before=say_sessions(a), after="확인 필요",
                            text="활동 일정 안내가 바뀐 것 같습니다. 원문을 확인해 주세요.")]
    return []


def _fixed(offering: Offering) -> list[Session]:
    return offering.sessions if offering.sessions_state != "check" else []


def _times(sessions: list[Session]) -> set:
    return {(s.date, s.start, s.end) for s in sessions}


def say_sessions(sessions: list[Session]) -> str:
    """같은 시간끼리 묶는다. 예: 1/6, 1/7 15:00~18:00"""
    groups: dict[str, list[str]] = {}
    for s in sorted(sessions, key=lambda s: s.date):
        clock = f" {s.start:%H:%M}" + (f"~{s.end:%H:%M}" if s.end else "") if s.start else ""
        groups.setdefault(clock, []).append(f"{s.date.month}/{s.date.day}")
    return " / ".join(", ".join(days) + clock for clock, days in groups.items())


def new_documents(old: Offering, new: Offering) -> list[str]:
    """이름이 조금 다르게 적힌 같은 서류는 새 서류로 보지 않는다. 예: 신청서, 참가 신청서"""
    known = [squash(d.name) for d in old.documents]
    return [d.name for d in new.documents if not any(k in squash(d.name) or squash(d.name) in k for k in known)]


def _documents(old: Offering, new: Offering) -> list[FieldChange]:
    names = ", ".join(new_documents(old, new))
    return [FieldChange(kind="documents_added", after=names, text=f"필요한 서류가 늘었습니다: {names}.")] if names else []


def _eligibility(old: Offering, new: Offering) -> list[FieldChange]:
    rules = lambda e: e.model_dump(include={"grades", "min_registered_semesters", "max_registered_semesters", "enrollment", "exclude_extra_semester", "exclude_graduating"})
    a, b = old.eligibility, new.eligibility
    if not (a.found and b.found) or rules(a) == rules(b):
        return []
    return [FieldChange(kind="eligibility", before=_quote(a), after=_quote(b), text=f"신청 대상이 바뀌었습니다: {_quote(b)}.")]


def _quote(rule: Eligibility) -> str:
    return rule.quote[:80].rstrip(" .")


def _points(old: Offering, new: Offering) -> list[FieldChange]:
    a, b = old.claimed_points, new.claimed_points
    if not (a.confirmed and b.confirmed) or a.value == b.value:
        return []
    return [FieldChange(kind="points", before=f"{a.value:g}점", after=f"{b.value:g}점",
                        text=f"큰사람포인트가 {a.value:g}점에서 {b.value:g}점으로 바뀌었습니다.")]


# --- 누구에게, 얼마나 빨리 -------------------------------------------------------

# 고른 학생에게 보내는 등급. 앞쪽 묶음은 아직 신청하지 않은 학생에게만 의미가 있다.
_BEFORE_APPLY = {
    "closed": "now", "deadline_earlier": "now", "deadline_later": "digest", "deadline_set": "digest",
    "deadline_unsure": "now", "opens": "digest",
}
_ALWAYS = {
    "cancelled": "now", "sessions": "now", "sessions_set": "digest", "sessions_unsure": "now",
    "documents_added": "now", "points": "digest",
}


@dataclass
class Told:
    """학생 한 명에게 알릴 내용."""

    level: str = "digest"
    lines: list[str] = field(default_factory=list)

    def add(self, level: str, text: str) -> None:
        if level == "now":
            self.level = "now"
        if text not in self.lines:
            self.lines.append(text)


def for_chosen(change: OfferingChange, after: Offering, was: MatchResult, now_is: MatchResult, applied: bool, now: datetime) -> Told:
    """활동을 고르거나 신청한 학생."""
    found = Told()
    for item in change.fields:
        level = _ALWAYS.get(item.kind) or (None if applied else _BEFORE_APPLY.get(item.kind))
        if item.kind == "eligibility" and was.checks.eligibility != now_is.checks.eligibility:
            level = "now"
        if level:
            found.add("now" if level == "digest" and _soon(item.kind, after, now) else level, item.text)
    if found.lines and now_is.checks.schedule == "fail" and was.checks.schedule != "fail":
        found.lines += [r for r in now_is.reasons if "겹칩니다" in r]
    if not (applied or after.cancelled) and now_is.checks.deadline == "fail" and was.checks.deadline != "fail" and found.lines:
        found.lines.append("지금은 신청할 수 없습니다.")
    if now_is.checks.eligibility == "fail" and was.checks.eligibility != "fail" and found.lines:
        found.lines.append("지금 입력한 정보로는 신청 대상이 아닙니다.")
    return found


def for_recommended(change: OfferingChange, was: MatchResult, now_is: MatchResult) -> Told:
    """추천받았지만 아직 고르지 않은 학생. 지금 행동해야 하거나 추천이 틀리게 된 경우만 알린다."""
    found = Told()
    if was.verdict != "RECOMMEND":
        return found
    for item in change.fields:
        if item.kind == "deadline_earlier" and now_is.verdict == "RECOMMEND":
            found.add("now", item.text)
        if item.kind == "eligibility" and now_is.verdict == "NOT_FIT" and now_is.checks.eligibility == "fail":
            found.add("now", f"{item.text} 지금 입력한 정보로는 신청 대상이 아닙니다.")
    return found


def _soon(kind: str, after: Offering, now: datetime) -> bool:
    if kind == "opens":
        return after.first_come or after.apply_open_at.value - now <= URGENT
    return kind in ("deadline_later", "deadline_set") and after.apply_close_at.value - now <= URGENT
