"""비서의 말. 공지가 학생에게 어떤 뜻인지 구분하고, 회차를 견주어 말해 준다.

판단은 match.py가 하고 여기서는 말로 옮기기만 한다. AI 모델을 부르지 않으므로
학생 정보가 밖으로 나가지 않고, 날짜와 점수를 지어내지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, time
from itertools import groupby
from typing import Literal

from .contracts import Button, JumpSnapshot, KstDatetime, MatchResult, Model, Offering, RequirementStatus, Role, Session, Student
from .match import DAYS, ROUND_WORD, clash, core, judge, say_day, say_deadline, say_when, session_end
from .requirements import requirement_status

LABELS: dict[str, str] = {
    "required": "필수", "elective": "선택", "total": "포인트 채우기", "unknown": "확인 필요", "later": "다음 벨트용",
    "taken": "이미 들음", "done": "이미 채운 항목", "none": "지금은 필요 없음",
}
_ORDER = list(LABELS)
_LIMIT = "신청 조건을 확인해 주세요: "
_CARDS = 5  # 글로 보낼 때 늘어놓는 회차 수
_OPEN = ("RECOMMEND", "CHECK_NEEDED")
_PERIODS = {"morning": (0, 12, "오전"), "afternoon": (12, 18, "오후"), "evening": (18, 24, "저녁")}


class Option(Model):
    """고를 수 있는 회차나 활동 하나."""

    offering_id: str
    label: str  # 2차
    when: str = ""  # 1/8(금) 10:00~12:00
    start: KstDatetime | None = None
    role: Role = "unknown"
    state: Literal["good", "check", "clash", "closed", "no"]
    note: str = ""


class Message(Model):
    """공지 하나에 대해 비서가 하는 말. lines 사이에 options를 카드로 보여준다."""

    notice_id: str
    student_id: str
    role: Role
    label: str
    quiet: bool  # 알릴 필요가 없는 공지. 하루 요약에 개수로만 보여준다.
    name: str
    lines: list[str]  # 앞의 두 줄은 무슨 공지이고 나에게 어떤 뜻인지
    options: list[Option] = []
    pick: str | None = None  # 권하는 offering_id
    pick_start: KstDatetime | None = None  # 권하는 날. 하루만 가는 활동은 날짜마다 offering_id가 같다.
    buttons: list[Button] = []
    source_url: str = ""
    dismissed: bool = False  # 관심 없다고 한 공지

    @property
    def text(self) -> str:
        cards = [f"  - {o.label}{f' {o.when}' if o.when else ''}{f': {o.note}' if o.note else ''}" for o in self.options]
        if len(cards) > _CARDS:
            cards = [*cards[:_CARDS], f"  - 외 {len(cards) - _CARDS}개"]
        return "\n".join([*self.lines[:2], *(cards if len(cards) > 1 and not self.quiet else []), *self.lines[2:]])


class Briefing(Model):
    """하루에 한 번 모아서 하는 말."""

    lines: list[str]
    important: list[Message] = []  # 필수, 선택, 확인이 필요한 것
    points: list[Message] = []  # 포인트 채우기
    others: list[Message] = []  # 알릴 필요가 없는 공지

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def tell(
    student: Student, snapshot: JumpSnapshot, offerings: Sequence[Offering], now: datetime, chosen: Sequence[Offering] = (),
    prefer: Mapping[str, str] | None = None,
) -> list[Message]:
    """공지마다 하나씩, 중요한 것부터 돌려준다. offerings에는 latest를 거친 활동을, chosen에는 이미 고른 활동을 넣는다.

    prefer에 계획(plan.py)의 prefer를 넣으면 계획과 같은 회차를 권한다.
    """
    status = requirement_status(student, snapshot)
    messages = []
    for _, group in groupby(sorted(offerings, key=lambda o: o.notice_id), key=lambda o: o.notice_id):
        rows = [(o, judge(student, snapshot, status, o, now, chosen)) for o in group]
        messages.append(_message(student, status, rows, now, {o.program_key for o in chosen}, prefer or {}))
    return sorted(messages, key=lambda m: (m.quiet, _ORDER.index(m.role)))


def briefing(messages: Sequence[Message], checked: int | None = None) -> Briefing:
    """checked는 확인한 공지 수. 활동이 없는 안내 공지까지 세려면 넣는다."""
    loud, others = [m for m in messages if not m.quiet], [m for m in messages if m.quiet]
    total = max(checked or 0, len(messages))
    if not total:
        return Briefing(lines=["새로 올라온 공지가 없어요."])
    lines = [f"새 공지 {total}개를 확인했어요."]
    for role in ("required", "elective", "total", "unknown"):
        if names := [m.name for m in loud if m.role == role]:
            more = f" 외 {len(names) - 2}개" if len(names) > 2 else ""
            lines.append(f"{LABELS[role]} {len(names)}개: {', '.join(names[:2])}{more}")
    counts = [f"{LABELS[r]} {n}개" for r in ("taken", "done", "later") if (n := sum(m.role == r for m in others))]
    tail = f" ({', '.join(counts)})" if counts else ""
    if not loud:
        lines.append(f"지금 신청할 활동은 없어요. 따로 열어 보지 않으셔도 돼요.{tail}")
    elif total > len(loud):
        lines.append(f"나머지 {total - len(loud)}개는 지금 신청하지 않으셔도 돼요.{tail}")
    return Briefing(
        lines=lines, important=[m for m in loud if m.role != "total"], points=[m for m in loud if m.role == "total"], others=others,
    )


# --- 공지 하나 -----------------------------------------------------------------

Row = tuple[Offering, MatchResult]


def _message(student: Student, status: RequirementStatus, rows: list[Row], now: datetime, chosen: set[str], prefer: Mapping[str, str]) -> Message:
    usable = [r for r in rows if r[1].verdict in _OPEN]
    offering, result = min(usable or rows, key=lambda r: (_ORDER.index(r[1].role), r[1].verdict != "RECOMMEND"))
    # 고를 수 있는 것과 시간만 겹치는 것을 보여주고, 끝났거나 필요 없는 회차는 개수만 말한다.
    shown = [r for r in rows if r in usable or usable and r[1].checks.schedule == "fail" and r[1].fills and r[1].checks.deadline != "fail"
             and r[1].checks.eligibility != "fail"] or rows
    rounds = len(rows) > 1 and len({core(o.name) for o, _ in shown}) == 1  # 같은 활동의 여러 회차
    options = [x for row, label in zip(shown, _labels(shown, rounds)) for x in _options(student, row, label, now)]
    picked = any(o.program_key in chosen for o, _ in rows)
    # 꼭 필요한 활동은 시간이 겹쳐도 알려야 일정을 바꿀지 정할 수 있다.
    blocked = not usable and result.role == "required" and any(o.state == "clash" for o in options)
    gone = not picked and all(o.program_key in student.dismissed for o, _ in rows)
    quiet = picked or gone or not (usable or blocked) or result.role in ("later", "taken", "done", "none")

    name = _title(shown, rounds)
    lines = [f"{offering.organizer}에서 '{name}' 공지를 올렸어요." if offering.organizer else f"'{name}' 공지가 올라왔어요."]
    lines.append(_meaning(status, offering, result))
    best, buttons = None, []
    if picked:
        lines.append("이미 고르신 활동이에요.")
    elif gone:
        lines.append("관심 없다고 하셔서 알리지 않았어요.")
        buttons = [Button(label="되돌리기", action="restore", offering_id=offering.offering_id)]
    elif result.verdict == "REFERENCE":
        lines.append("포인트를 준다는 말이 공지에 없어서 알리지 않았어요.")
    elif not usable and result.role not in ("later", "taken", "done", "none"):
        lines.append(f"지금은 신청하기 어려워요. {' '.join(dict.fromkeys(m.reasons[0] for _, m in rows if m.reasons))}".strip())
        if blocked:
            lines.append("일정을 바꿀 수 있는지 한번 봐 주세요.")
    elif not quiet:
        same = rounds or len(shown) == 1
        if hidden := len(rows) - len(shown):
            lines.append(f"이 공지의 다른 {hidden}개는 신청이 끝났거나 지금 필요하지 않아서 뺐어요.")
        best, why = _pick(student, options, same, prefer)
        lines += why
        if best:
            offering, result = next(r for r in rows if r[0].offering_id == best.offering_id)
        lines += _applying(offering, result, now)
        if asks := [c for c in result.to_confirm if not c.startswith(("입력한 일정이 없어", _LIMIT.strip()))][:2]:
            lines.append(f"확인할 것: {' '.join(asks)}")
        lines += [w for w in result.warnings if not w.startswith("선착순")]
        if limits := ", ".join(c.removeprefix(_LIMIT) for c in result.to_confirm if c.startswith(_LIMIT)):
            lines.append(f"신청 조건이 있어요. 해당하시는지 먼저 봐 주세요: {limits[:80]}{'…' if len(limits) > 80 else ''}")
        buttons = _buttons(options, best, same)
    return Message(
        notice_id=offering.notice_id, student_id=student.student_id, role=result.role, label=LABELS[result.role], quiet=quiet,
        name=name, lines=lines, options=options, pick=best and best.offering_id, pick_start=best and best.start, source_url=offering.source_url, dismissed=gone,
        buttons=[*buttons, Button(label="공지 보기", action="open_notice")],
    )


def _labels(rows: list[Row], rounds: bool) -> list[str]:
    names = [o.name for o, _ in rows]
    if not rounds:
        return names
    found = [re.findall(ROUND_WORD.replace(r"(\d{1,2})", r"\d{1,2}"), n) for n in names]
    labels = [f[-1].replace(" ", "") if f else "" for f in found]
    return labels if all(labels) and len(names) > 1 and len(set(labels)) == len(labels) else names


def _title(rows: list[Row], rounds: bool) -> str:
    first = rows[0][0].name
    if len(rows) == 1 and not rounds:
        return first
    if rounds:
        return re.sub(r"\s+", " ", re.sub(r"[(（]\s*[)）]", "", re.sub(ROUND_WORD, "", first))).strip(" -_·") or first
    return f"{first} 외 {len(rows) - 1}개"


def _meaning(status: RequirementStatus, offering: Offering, result: MatchResult) -> str:
    """이 활동이 나에게 무엇인지."""
    fill, points = result.fills, offering.claimed_points
    worth = f"이 활동은 {points.value:g}점이에요." if points.value is not None and points.confirmed else "몇 점인지는 확인이 필요해요."
    sure = result.checks.requirement == "pass"
    if any(c.startswith(_LIMIT) and not c.startswith(f"{_LIMIT}제외") for c in result.to_confirm):
        sure = False  # 정해진 대상이 아니면 들을 수 없다.
    if result.role == "required":
        item = next(i for i in status.items if i.item_id == fill.item_id)
        p = item.progress
        line = f"꼭 들어야 하는 활동{'이에요' if sure else '일 수 있어요'}. {fill.belt} 필수 '{item.name}' 항목이에요(지금 {p.have:g}/{p.need:g}{p.unit})."
        if mine := _on_the_way(status, fill.item_id, offering):
            line += f" 이 항목은 '{mine[0]}'{f' 외 {len(mine) - 1}개' if len(mine) > 1 else ''}로 이미 신청해 두셨어요."
        return f"{line} 전에도 들으셨지만 아직 다 채우지 못했어요." if result.taken else line
    if result.role == "elective":
        return f"{fill.belt} 선택 점수에 들어가{'요' if sure else '는 활동일 수 있어요'}. 선택 점수가 {_left(status, True)} 남았고, {worth}"
    if result.role == "total":
        return f"포인트 채우기용이에요. 필수나 선택 항목은 아니에요. {fill.belt} 총점이 {_left(status, False)} 남았고, {worth}"
    if result.role == "taken":
        if result.taken:
            return f"전에 들으신 활동으로 보여요({result.taken[0]}). 다시 들어도 포인트가 인정되는지는 확인이 필요해요."
        return "이미 포인트를 신청했거나 받으신 활동이에요."
    if result.role == "done":
        return f"{status.belt} 필수 항목이지만 이미 채웠거나 승인을 기다리는 중이에요."
    if result.role == "later":
        return f"지금 채우는 {status.belt}에는 필요 없고, 다음 벨트에 필요한 활동이에요."
    if result.role == "none":
        return "지금 부족한 요건에는 들어가지 않는 활동이에요."
    return "나에게 필요한 활동인지 아직 확실하지 않아요."


def _left(status: RequirementStatus, elective: bool) -> str:
    """남은 점수. 승인을 기다리는 점수는 아직 모르므로 빼지 않고 함께 말한다."""
    left = status.elective_open if elective else status.total_open
    waiting = (status.pending.waiting_elective if elective else status.pending.waiting_total) if status.pending else 0
    return f"{left:g}점" + (f"(승인 대기 {waiting:g}점)" if waiting else "")


def _on_the_way(status: RequirementStatus, item_id: str | None, offering: Offering) -> list[str]:
    rows = status.pending.activities if status.pending else []
    return [a.name for a in rows if a.item_id == item_id and a.program_key not in (None, offering.program_key)]


# --- 회차 고르기 -----------------------------------------------------------------


def _options(student: Student, row: Row, label: str, now: datetime) -> list[Option]:
    offering, result = row
    upcoming = [s for s in offering.sessions if session_end(s) >= now]
    base = dict(offering_id=offering.offering_id, role=result.role)
    if offering.attendance_rule == "choose_one" and len(upcoming) > 1 and result.verdict in _OPEN:
        return [Option(**base, label=say_day(s.date), when=_clock(s), start=_start(s), **_state(student, [s], offering)) for s in upcoming]
    whole = dict(label=label, when=_when(upcoming or offering.sessions), start=_start(upcoming[0]) if upcoming else None)
    if result.verdict == "CLOSED":
        return [Option(**base, **whole, state="closed", note=result.reasons[0] if result.reasons else "신청이 끝났어요.")]
    state = _state(student, upcoming, offering)
    if result.verdict not in _OPEN and state["state"] != "clash":
        state = dict(state="no", note=result.reasons[0] if result.reasons else "")
    return [Option(**base, **whole, **state)]


def _state(student: Student, sessions: list[Session], offering: Offering) -> dict:
    if offering.attendance_rule == "none":
        return dict(state="good", note="")
    if not sessions or offering.sessions_state == "check":
        return dict(state="check", note="시간을 공지에서 확인해 주세요.")
    found = [clash(student, s) for s in sessions]
    if busy := next((label for label, _ in found if label), ""):
        return dict(state="clash", note=f"'{busy}' 일정과 겹쳐요.")
    if not all(sure for _, sure in found):
        return dict(state="check", note="시간이 적혀 있지 않아 겹치는지 확인해 주세요.")
    return dict(state="good", note="비어 있는 시간이에요." if _has_schedule(student) else "")


def _pick(student: Student, options: list[Option], same: bool, prefer: Mapping[str, str]) -> tuple[Option | None, list[str]]:
    """되는 회차 가운데 하나를 권한다. 일정을 모르면 고르지 않고 물어본다."""
    if len(options) < 2:
        when, state = options[0].when, options[0].state
        if not when:
            return None, []
        return None, [f"일정: {when}" + (" (비어 있는 시간이에요)" if state == "good" and _has_schedule(student) else "")]
    good = [o for o in options if o.state == "good"]
    if not good:
        return None, ["확실히 비어 있는 회차를 찾지 못했어요. 시간을 한번 확인해 주세요."]
    if not same:
        return None, ["서로 다른 활동이라 필요한 것을 골라 주세요."]
    if not _has_schedule(student):
        return None, ["시간표를 알려 주시면 되는 회차를 골라 드릴게요."]
    best = min(good, key=lambda o: (_dislike(student, o), o.start or datetime.max))
    if len(good) == 1:
        return best, [f"{best.label} 어떠세요? 시간이 되는 회차가 이것뿐이에요."]
    if planned := min((o for o in good if o.offering_id in prefer), key=lambda o: _dislike(student, o), default=None):
        return planned, [f"{planned.label} 어떠세요? {prefer[planned.offering_id]}"]
    others = [o for o in good if o is not best]
    if _dislike(student, best) < min(_dislike(student, o) for o in others):
        return best, [f"{best.label} 어떠세요? 말씀하신 취향({_likes(student)})에 맞춰 골랐어요."]
    return best, [f"{best.label} 어떠세요? 시간이 되는 회차 중 가장 빨라요."]


def _dislike(student: Student, option: Option) -> int:
    want, start = student.preference, option.start
    if start is None:
        return 0
    miss = 2 * (DAYS[start.weekday()] in want.avoid_days)
    if want.like_time:
        first, last, _ = _PERIODS[want.like_time]
        miss += not first <= start.hour < last
    return miss


def _likes(student: Student) -> str:
    want = student.preference
    days = "·".join("월화수목금토일"[DAYS.index(d)] for d in want.avoid_days)
    said = [f"{days}요일 제외"] if days else []
    return ", ".join(said + ([f"{_PERIODS[want.like_time][2]} 선호"] if want.like_time else []))


def _applying(offering: Offering, result: MatchResult, now: datetime) -> list[str]:
    opens, closes = result.apply_open_at, result.apply_close_at
    until = f"{say_deadline(closes)}까지예요." if closes else ""
    if opens and opens > now:
        lines = [f"신청은 {say_when(opens)}부터 {until}" if until else f"신청은 {say_when(opens)}에 열려요."]
    else:
        lines = [f"신청은 {until}" if until else "신청 마감이 분명하지 않아요. 공지에서 확인해 주세요."]
    if offering.first_come:
        lines.append("선착순이라 일찍 신청하시는 게 좋아요.")
    return lines


def _buttons(options: list[Option], best: Option | None, same: bool) -> list[Button]:
    able = sorted((o for o in options if o.state in ("good", "check")), key=lambda o: o != best)
    many = len(options) > 1
    buttons = [
        Button(label=f"{o.label}{'로' if same else ''} 할게요" if many else "할게요", action="select", offering_id=o.offering_id, start=o.start)
        for o in able[:4]
    ]
    return [*buttons, Button(label="관심 없어요", action="dismiss", offering_id=options[0].offering_id)]


def _has_schedule(student: Student) -> bool:
    return bool(student.timetable or student.events)


def _start(session: Session) -> datetime:
    return datetime.combine(session.date, session.start or time(0))


def _clock(session: Session) -> str:
    if session.start is None:
        return ""
    return f"{session.start:%H:%M}" + (f"~{session.end:%H:%M}" if session.end else "")


def _when(sessions: Sequence[Session]) -> str:
    if not sessions:
        return ""
    first, last = sessions[0], sessions[-1]
    if first.date == last.date:
        return f"{say_day(first.date)} {_clock(first)}".strip()
    clocks = {_clock(s) for s in sessions}
    clock = f" {clocks.pop()}" if len(clocks) == 1 else ""
    return f"{say_day(first.date)}~{say_day(last.date)} {len({s.date for s in sessions})}일{clock}".strip()
