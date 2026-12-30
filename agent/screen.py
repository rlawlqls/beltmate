"""화면 하나에 필요한 것을 모두 모은다. 화면은 이 값을 그대로 그리기만 하고 점수나 날짜를 다시 계산하지 않는다.

담당 B의 서버에서는 저장해 둔 자료로 build를 부르고 결과를 JSON으로 보내면 된다.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Literal

from .assistant import Message, Option, tell
from .contracts import Button, CheckIn, JumpSnapshot, KstDatetime, MatchResult, Model, Offering, RequirementStatus, Student
from .marks import carry
from .match import DAYS, clash, core, say_day, say_deadline, say_when, session_end
from .next_action import Change
from .pipeline import latest, overview, sibling
from .plan import Plan, make_plan
from .rules import activity_name, belt_rule, belts_before, code_of
from .tasks import TaskStore, my_days

_FIRST, _LAST = 9, 18  # 날짜 막대의 기본 시간
_CHIPS = {"required": "필수", "elective": "선택", "total": "포인트"}


class Span(Model):
    start: float  # 14.5 = 14시 30분
    end: float
    label: str = ""


class Row(Option):
    """고를 수 있는 날짜 하나. mine이 있으면 막대로 그린다."""

    clock: str = ""
    mine: Span | None = None  # 활동 시간
    busy: list[Span] = []  # 그날의 내 일정
    short: str = ""  # 막대 오른쪽에 쓰는 말: 비어 있음, 아르바이트와 겹침
    button: str = ""  # 고를 수 없으면 빈 말


class Reason(Model):
    state: Literal["pass", "check", "fail"]
    text: str
    detail: str = ""


class Quote(Model):
    """공지에서 확인한 문장."""

    label: str
    text: str


class Card(Model):
    notice_id: str
    role: str
    label: str
    chip: str  # 선택 +20점
    points: float | None = None  # 공지에서 확인한 점수
    name: str
    organizer: str
    due: KstDatetime | None = None
    due_text: str = ""
    opens_text: str = ""  # 아직 신청이 열리지 않았을 때만
    days_left: int | None = None
    line: str  # 이 활동을 왜 권하는지 한두 문장
    why: str = ""  # 이 회차를 권하는 까닭
    notes: list[str] = []  # 함께 알아야 할 것
    hint: str = ""  # 목록에 쓰는 짧은 말
    rows: list[Row] = []
    hours: tuple[int, int] = (_FIRST, _LAST)
    pick: str | None = None
    pick_start: KstDatetime | None = None  # 권하는 날. 날짜 줄의 start와 견준다.
    same: bool = True  # 같은 활동의 여러 날짜인지. 아니면 서로 다른 활동이다.
    reasons: list[Reason] = []
    quotes: list[Quote] = []
    buttons: list[Button] = []
    quiet: bool = False
    dismissed: bool = False
    source_url: str = ""


class Todo(Model):
    title: str
    text: str
    due: KstDatetime | None = None
    days_left: int | None = None
    source_url: str = ""
    offering_id: str | None = None


class Meter(Model):
    """막대 하나. 확인된 값, 승인 대기, 계획대로 했을 때를 더하지 않고 따로 준다."""

    key: Literal["required", "elective", "total"]
    label: str
    unit: str
    have: float | None
    need: float
    left: float | None
    waiting: float = 0  # 승인을 기다리는 점수
    marked: float = 0  # 들어왔다고 표시했지만 아직 엑셀로 확인하지 않은 점수
    planned: float | None = None  # 계획한 활동을 모두 했을 때


class BeltMark(Model):
    belt: str
    state: Literal["done", "now", "next"]


class Filled(Model):
    name: str
    detail: str = ""


class Part(Model):
    name: str
    points: float


class Entry(Model):
    """일정 하나. mine이면 number로 지울 수 있다."""

    day: date
    clock: str = ""
    title: str
    kind: Literal["deadline", "belt", "mine"]
    number: int | None = None  # Student.events의 순서
    weekly: int | None = None  # Student.timetable의 순서
    past: bool = False  # 이미 끝났는지
    source_url: str = ""


class Screen(Model):
    label: str
    student: Student
    now: KstDatetime
    synced_at: KstDatetime
    data_origin: str  # manual이면 아직 JUMP 엑셀이 없다.
    headline: str
    belt: str
    belt_headline: str
    complete: bool  # 엑셀로 모두 확인돼 벨트를 신청해도 되는지
    ready: bool  # 표시한 대로면 모두 채웠지만 엑셀 확인이 남았는지
    belts: list[BeltMark]
    meters: list[Meter]
    plan: Plan
    cards: list[Card]  # 알릴 공지. 맨 앞이 지금 권하는 활동
    others: list[Card]  # 알릴 필요가 없는 공지
    others_count: int = 0  # 맨 앞 활동과 이미 고른 활동을 뺀 공지 수. 펼치면 보이는 수와 같다.
    others_text: str = ""
    plain_count: int = 0  # 신청할 활동이 없어 목록에 넣지 않은 안내 공지 수
    going: list[CheckIn]  # 고른 활동과 지금 누를 버튼
    todos: list[Todo]
    filled: list[Filled]
    breakdown: list[Part]  # 선택 점수의 구성
    points_loaded: bool = False  # 포인트 승인내역이 있는지
    rejected: list[Filled] = []  # 반려된 포인트
    accepts: dict[str, list[str]] = {}  # 필수 항목마다 이수현황에 적힌 인정 기준. 예: TOEIC 4등급 (700 이상)
    entries: list[Entry]
    changes: list[Change] = []
    notes: list[str] = []


def build(
    label: str, student: Student, snapshot: JumpSnapshot, offerings: Sequence[Offering], store: TaskStore, now: datetime, checked: int = 0,
    previous: JumpSnapshot | None = None, point_deadline: datetime | None = None,
) -> Screen:
    """checked는 확인한 공지 수. 활동이 없는 안내 공지까지 센 값을 넣는다."""
    current = my_days(latest(list(offerings)), store.list_tasks(student.student_id))
    view = overview(student, snapshot, current, store, now, previous, point_deadline)
    plan = make_plan(student, snapshot, view, current, now, point_deadline)
    status, by_id = view.status, {o.offering_id: o for o in current}
    results = {m.offering_id: m for m in view.matches}
    mine = {c.program_key for c in view.check_ins}
    picked = [o for o in current if o.program_key in mine]
    # 한 공지에서 하나를 골랐으면 남은 활동만 다시 본다. 고른 것과 같은 활동의 다른 회차는 뺀다.
    chosen: dict[str, list[Offering]] = {}
    for o in picked:
        chosen.setdefault(o.notice_id, []).append(o)
    left = [o for o in current if o.program_key not in mine and not sibling(o, chosen.get(o.notice_id, []))]
    messages = tell(student, carry(snapshot, current, store.list_tasks(student.student_id)), left, now, picked, plan.prefer)
    messages = [m for m in messages if m.notice_id not in chosen or not m.quiet or m.dismissed]
    cards = [_card(student, status, m, by_id, results, now) for m in messages]
    for c in cards:
        if names := ", ".join(f"'{o.name}'" for o in chosen.get(c.notice_id, [])):
            c.notes.append(f"이 공지의 {josa(names, '은')} 이미 고르셨어요.")
    going = [c.model_copy(update={"note": next((_overlap(student, o, now) for o in picked if o.program_key == c.program_key), "")}) if c.stage in ("chosen", "applied") else c for c in view.check_ins]
    order = {i: n for n, s in enumerate(plan.steps) if s.when == "now" for i in s.offering_ids}
    # 지금 바로 신청할 수 있는 것을 먼저 권한다.
    loud = sorted((c for c in cards if not c.quiet), key=lambda c: (bool(c.opens_text), min((order.get(r.offering_id, 99) for r in c.rows), default=99)))
    others = [c for c in cards if c.quiet]
    gone = len(set(chosen) - {c.notice_id for c in cards})  # 고른 활동만 있어 목록에서 뺀 공지
    total = max(checked, len(cards) + gone)
    return Screen(
        label=label, student=student, now=now, synced_at=status.synced_at, data_origin="manual" if snapshot.origin == "manual" else status.data_origin,
        headline=_headline(total, loud, going), belt=status.belt, belt_headline=plan.headline, complete=status.complete,
        ready=bool(status.pending and status.pending.ready and not status.complete), belts=_belts(student, snapshot, status),
        meters=_meters(status, plan), plan=plan, cards=loud, others=others, others_count=len(cards) - bool(loud), others_text=_others(loud, others), plain_count=total - gone - len(cards), going=going,
        todos=_todos(view, plan, now), filled=_filled(status, snapshot), breakdown=[Part(name=d.name, points=d.earned) for d in status.elective.breakdown],
        points_loaded=snapshot.has_points, rejected=[Filled(name=r.program_name or r.subcategory or r.category, detail=f"{r.points:g}점" + (f", {r.reject_reason}" if r.reject_reason else "")) for r in snapshot.points if r.status == "rejected"],
        accepts={i.item_id: [o.name for o in i.options if o.name] for i in status.items if len(i.options) > 1},
        entries=_entries(student, picked, going, loud, now), changes=view.changes, notes=[*view.warnings, *view.actions.to_confirm, *status.to_confirm],
    )


def _overlap(student: Student, offering: Offering, now: datetime) -> str:
    """고른 활동이 내 일정과 겹치면 그 말. 고른 뒤에 넣은 일정도 여기서 알린다."""
    if offering.attendance_rule == "none" or offering.sessions_state == "check":
        return ""
    ahead = [s for s in offering.sessions if session_end(s) >= now]
    found = [(s, label) for s in ahead if (label := clash(student, s)[0])]
    if not found or offering.attendance_rule == "choose_one" and len(found) < len(ahead):
        return ""
    session, label = found[0]
    return f"{say_day(session.date)} '{label}'{josa(label, '와').removeprefix(label)} 시간이 겹쳐요."


def _headline(total: int, loud: list[Card], going: list[CheckIn]) -> str:
    if asks := sum(c.ask for c in going):
        return f"답을 기다리는 활동이 {asks}개 있어요"
    if not total:
        return "새로 올라온 공지가 없어요"
    if not loud:
        return f"공지 {total}개를 확인했어요. 지금 신청할 것은 없어요"
    count = "하나가" if len(loud) == 1 else f"{len(loud)}개가"
    return f"공지 {total}개 중 {count} 지금 필요해요"


def _others(loud: list[Card], others: list[Card]) -> str:
    count = lambda *roles: sum(c.role in roles and not c.dismissed for c in others)
    said = [(len(loud) - 1, "함께 볼 만함"), (count("taken", "done"), "이미 채움"), (sum(c.dismissed for c in others), "관심 없음")]
    missed = [_missed(c.role, c.rows) for c in others if not c.dismissed]
    said += [(missed.count(name), name) for name in ("일정과 겹침", "신청 마감")]
    rest = len(others) - sum(n for n, _ in said[1:])
    return ", ".join(f"{name} {n}개" for n, name in [*said, (rest, "지금 필요 없음")] if n > 0)


def _missed(role: str, rows: list[Row]) -> str:
    """벨트에는 필요하지만 지금 신청할 수 없는 까닭."""
    if role in ("later", "taken", "done", "none") or not rows or any(r.state not in ("clash", "closed") for r in rows):
        return ""
    return "일정과 겹침" if any(r.state == "clash" for r in rows) else "신청 마감"


_PAIRS = {"와": ("과", "와"), "으로": ("으로", "로"), "이": ("이", "가"), "을": ("을", "를"), "은": ("은", "는")}


def josa(word: str, particle: str) -> str:
    """'아르바이트와', '수업과'처럼 앞말에 맞는 조사를 붙인다."""
    letters = [c for c in word.split("(")[0] or word if c.isalnum()]
    last = letters[-1] if letters else "가"
    if "가" <= last <= "힣":
        final = (ord(last) - ord("가")) % 28
    else:
        final = {"1": 8, "7": 8, "8": 8, "l": 8, "r": 8}.get(last.lower(), 1 if last.lower() in "036mn" else 0)
    closed = bool(final) and not (particle == "으로" and final == 8)
    return word + _PAIRS[particle][0 if closed else 1]


# --- 활동 카드 ------------------------------------------------------------------


def _card(student: Student, status: RequirementStatus, message: Message, by_id: dict[str, Offering], results: dict[str, MatchResult], now: datetime) -> Card:
    best = next((o for o in message.options if o.offering_id == message.pick and o.start == message.pick_start), None) or next((o for o in message.options if o.state in ("good", "check")), message.options[0])
    offering, result = by_id[best.offering_id], results[best.offering_id]
    same = len({core(by_id[o.offering_id].name) for o in message.options}) == 1
    rows = [_row(student, option, by_id[option.offering_id]) for option in message.options]
    if not message.quiet:
        rows = [r.model_copy(update={"button": _press(r, same, len(rows) > 1, len({o.offering_id for o in message.options}) > 1)}) for r in rows]
    spans = [s for r in rows for s in [r.mine, *r.busy] if s]
    if len(rows) < 2 or not all(r.mine for r in rows):  # 하루짜리가 아니면 막대로 견줄 수 없다.
        rows = [r.model_copy(update={"mine": None, "busy": []}) for r in rows]
    said = [line for line in message.lines[2:] if not line.startswith(("신청은", "일정:"))]
    effect = "" if message.quiet else _effect(status, offering, result)
    line = " ".join([*(said[:1] if message.pick or message.quiet or not effect else []), effect]).strip() or message.lines[1]
    closes = result.apply_close_at
    return Card(
        notice_id=message.notice_id, role=message.role, label=message.label, chip=_chip(message, offering), points=offering.claimed_points.value if offering.claimed_points.confirmed else None, name=message.name, organizer=offering.organizer,
        due=closes, due_text=say_deadline(closes) if closes else "", days_left=_days_left(closes, now), line=line,
        opens_text=say_when(result.apply_open_at) if result.apply_open_at and result.apply_open_at > now else "",
        why=said[0] if message.pick and said else "",
        notes=[n for n in said if n not in line], hint=_hint(message, best, rows), rows=rows,
        hours=(int(min([_FIRST, *(s.start for s in spans if s in [r.mine for r in rows])])), int(max([_LAST, *(-(-s.end // 1) for s in spans if s in [r.mine for r in rows])]))),
        pick=message.pick or (best.offering_id if len({o.offering_id for o in message.options}) == 1 and not message.quiet else None),
        pick_start=message.pick_start, same=same, reasons=_reasons(student, status, offering, result, best), quotes=_quotes(offering), buttons=message.buttons,
        quiet=message.quiet, dismissed=message.dismissed, source_url=message.source_url,
    )


def _chip(message: Message, offering: Offering) -> str:
    points = offering.claimed_points
    worth = f" +{points.value:g}점" if points.confirmed and points.value else ""
    if message.quiet and message.role not in _CHIPS:
        return message.label
    return _CHIPS[message.role] + (worth if message.role != "required" else "") if message.role in _CHIPS else message.label


def _effect(status: RequirementStatus, offering: Offering, result: MatchResult) -> str:
    """하면 무엇이 달라지는지."""
    fill, points = result.fills, offering.claimed_points
    if fill is None or result.checks.requirement != "pass":
        return ""
    if fill.kind == "required":
        item = next(i for i in status.items if i.item_id == fill.item_id)
        return f"들으면 {fill.belt} 필수 '{item.name}' 항목이 채워져요." if item.progress.short <= 1 else f"{fill.belt} 필수 '{item.name}' 항목에 필요해요."
    if points.value is None or not points.confirmed:
        return ""
    if fill.kind == "elective":
        return f"들으면 선택 점수가 {status.elective.earned + points.value:g}점이 돼요."
    return f"들으면 총점이 {status.total.earned + points.value:g}점이 돼요." if status.total.earned is not None else f"총점에 {points.value:g}점이 더해져요."


def _hint(message: Message, best: Option, rows: list[Row]) -> str:
    if message.quiet:
        missed = {"일정과 겹침": "들을 수 있는 날이 모두 내 일정과 겹쳐요.", "신청 마감": "신청이 끝났어요."}.get(_missed(message.role, rows), "")
        return message.lines[-1] if message.dismissed else missed or message.lines[1]
    if message.pick:
        return f"{f'{best.start.month}월 {best.start.day}일이' if best.start else josa(best.label, '이')} 비어 있어요"
    good = sum(r.state == "good" for r in rows)
    if len(rows) > 1:
        return f"{len(rows)}개 중 {good}개를 들을 수 있어요" if good else "시간을 확인해 주세요"
    return best.when or "참여하는 날이 따로 없어요"


def _row(student: Student, option: Option, offering: Offering) -> Row:
    sessions = [s for s in offering.sessions if s.start and (option.start is None or datetime.combine(s.date, s.start) >= option.start)]
    first = next((s for s in sessions if option.start and s.date == option.start.date()), None)
    single = first and first.end and (offering.attendance_rule == "choose_one" or len({s.date for s in offering.sessions}) == 1)
    row = Row(**option.model_dump(), short=_short(option))
    if not single:
        return row
    row.clock, row.mine, row.busy = f"{first.start:%H:%M}", Span(start=_hour(first.start), end=_hour(first.end)), _busy(student, first.date)
    row.when = say_day(first.date)
    return row


def _short(option: Option) -> str:
    if option.state == "clash":
        return f"{josa(option.note.split(chr(39))[1], '와')} 겹침" if "'" in option.note else "겹침"
    return {"good": "비어 있음" if option.note else "", "check": "확인 필요", "closed": "마감", "no": ""}[option.state]


def _press(row: Row, same: bool, many: bool, apart: bool) -> str:
    if row.state in ("closed", "no"):
        return ""
    if not many:
        return "할게요"
    still = "그래도 " if row.state == "clash" else ""
    if not apart:  # 여러 날 중 하루만 가는 활동
        return f"{still}{row.label}에 할게요"
    return still + (f"{josa(row.label, '으로')} 할게요" if same else f"{row.label} 할게요")


def _hour(clock: time) -> float:
    return clock.hour + clock.minute / 60


def _busy(student: Student, day: date) -> list[Span]:
    rows = [Span(start=_hour(t.start), end=_hour(t.end), label=t.label or "수업") for t in student.timetable
            if t.day == DAYS[day.weekday()] and t.valid_from <= day <= t.valid_to]
    first, last = datetime.combine(day, time(0)), datetime.combine(day, time(0)) + timedelta(days=1)
    for e in student.events:
        if e.start < last and e.end > first:
            begin, end = max(e.start, first), min(e.end, last)
            rows.append(Span(start=_hour(begin.time()), end=24 if end == last else _hour(end.time()), label=e.label or "일정"))
    return sorted(rows, key=lambda s: s.start)


def _reasons(student: Student, status: RequirementStatus, offering: Offering, result: MatchResult, best: Option) -> list[Reason]:
    """추천한 이유나 추천하지 않은 이유."""
    checks, asks = result.checks, [c for c in result.to_confirm]
    limit = [c.removeprefix("신청 조건을 확인해 주세요: ") for c in asks if c.startswith("신청 조건")]
    rows = []
    if text := _effect(status, offering, result):
        rows.append(Reason(state="pass", text=text.removeprefix("들으면 ").rstrip("."), detail=f"{josa(activity_name(offering.activity_code), '으로')} 인정"))
    elif checks.requirement == "fail":
        rows.append(Reason(state="fail", text="지금 부족한 요건에는 들어가지 않아요", detail=result.taken[0] if result.taken else ""))
    else:
        rows.append(Reason(state="check", text="점수나 인정 항목을 확인해 주세요", detail=next((c for c in asks if "점" in c or "항목" in c), "")))
    if checks.eligibility == "pass":
        rows.append(Reason(state="pass", text="신청할 수 있는 대상이에요", detail=f"공지에 적힌 대상: {_cut(offering.eligibility.quote, 60)}" if offering.eligibility.quote else ""))
    elif checks.eligibility == "fail":
        rows.append(Reason(state="fail", text="신청 대상이 아니에요", detail=next((r for r in result.reasons if "대상" in r or "조건" in r or "학기" in r), "")))
    else:
        rows.append(Reason(state="check", text="신청 대상인지 확인해 주세요", detail=_cut(", ".join(limit), 90) or next((c for c in asks if "대상" in c), "")))
    planned = len(student.events) + len(student.timetable)
    if offering.attendance_rule == "none":
        pass
    elif best.state == "clash":
        rows.append(Reason(state="fail", text="입력하신 일정과 겹쳐요", detail=best.note))
    elif best.state == "good" and planned and best.when:
        rows.append(Reason(state="pass", text=f"{best.when.split(' ')[0]}에 다른 일정이 없어요", detail=f"입력한 일정 {planned}개와 비교"))
    elif best.state != "closed":
        rows.append(Reason(state="check", text="일정을 알려 주시면 겹치는지 봐 드려요" if not planned else "활동 시간을 공지에서 확인해 주세요", detail=best.when))
    if checks.deadline == "fail":
        rows.append(Reason(state="fail", text="신청이 끝났어요", detail=next(iter(result.reasons), "")))
    return rows


def _quotes(offering: Offering) -> list[Quote]:
    rows = [("일정", offering.sessions_quote), ("신청", offering.apply_close_at.quote), ("대상", offering.eligibility.quote), ("혜택", offering.claimed_points.quote)]
    return [Quote(label=label, text=_cut(" ".join(text.split()), 110)) for label, text in rows if text.strip()]


def _cut(text: str, size: int) -> str:
    return text if len(text) <= size else f"{text[:size]}…"


def _days_left(moment: datetime | None, now: datetime) -> int | None:
    return (moment.date() - now.date()).days if moment else None


# --- 할 일, 벨트, 일정 -----------------------------------------------------------


def _todos(view, plan: Plan, now: datetime) -> list[Todo]:
    """마감이 있는 것부터. 고른 활동의 신청, 포인트나 엑셀처럼 처리할 일."""
    rows = [
        Todo(title=s.title, text=f"{say_deadline(s.due)}까지 신청", due=s.due, days_left=_days_left(s.due, now), source_url=s.source_url, offering_id=s.offering_id)
        for s in plan.steps if s.when == "doing" and s.due and s.due >= now
    ]
    rows += [Todo(title=t.title, text=t.reason, due=t.due_at, days_left=_days_left(t.due_at, now), source_url=t.source_url) for t in view.actions.tasks]
    return sorted(rows, key=lambda t: t.due or datetime.max)


def _belts(student: Student, snapshot: JumpSnapshot, status: RequirementStatus) -> list[BeltMark]:
    before = [*belts_before("NONE", "RED"), "RED"]
    ahead = {*status.blocked_by, status.target_belt} - {status.belt}
    if status.target_belt == "ORANGE" or student.current_belt == "ORANGE":
        known = {student.current_belt, snapshot.current_belt} & set(before)
        done = before[: max((before.index(b) for b in known), default=-1) + 1]
        return [*(BeltMark(belt=b, state="done") for b in done), *(BeltMark(belt="ORANGE", state="done") for _ in [0] if student.current_belt == "ORANGE" != status.belt),
                BeltMark(belt=status.belt, state="now"), *(BeltMark(belt=b, state="next") for b in before if b in ahead)]
    at = before.index(status.belt)
    return [BeltMark(belt=b, state="done" if n < at else "now" if n == at else "next") for n, b in enumerate(before)]


def _meters(status: RequirementStatus, plan: Plan) -> list[Meter]:
    s, e, t, p = status.summary, status.elective, status.total, status.pending
    rows = [Meter(key="required", label="필수 항목", unit="개", have=s.required_done, need=s.required_total, left=s.required_total - s.required_done, planned=plan.forecast.required_done)]
    if e.min:
        waiting, marked = (p.waiting_elective, p.approved_elective) if p else (0, 0)
        rows.append(Meter(key="elective", label="선택 점수", unit="점", have=e.earned, need=e.min, left=e.need, waiting=waiting, marked=marked, planned=plan.forecast.elective))
    waiting, marked = (p.waiting_total, p.approved_total) if p else (0, 0)
    return [*rows, Meter(key="total", label="총점", unit="점", have=t.earned, need=t.min, left=t.need, waiting=waiting, marked=marked, planned=plan.forecast.total)]


def _filled(status: RequirementStatus, snapshot: JumpSnapshot) -> list[Filled]:
    codes = {spec["id"]: spec["codes"] for spec in belt_rule(status.belt)["required"]}
    rows = []
    for item in status.items:
        if item.status != "done":
            continue
        days = [r.decided_at or r.submitted_at for r in snapshot.points if r.status == "approved" and code_of(r) in codes[item.item_id]]
        last = max(filter(None, days), default=None)
        met = next((o.name for o in item.options if o.met), "")
        if item.progress.unit == "건" and item.item_id.endswith(".BOOK"):
            detail = f"{snapshot.book_count}권" if (snapshot.book_count or 0) >= item.progress.need else ""
        elif item.item_id.endswith(".LANG"):
            detail = met.split("(")[0].strip()
        else:
            detail = f"{last.year}. {last.month}. {last.day}." if last else ""
        rows.append(Filled(name=item.name, detail=detail))
    return rows


def _entries(student: Student, picked: list[Offering], going: list[CheckIn], loud: list[Card], now: datetime) -> list[Entry]:
    """신청 마감, 고른 활동, 내 일정."""
    since, until = now.date() - timedelta(days=31), now.date() + timedelta(days=120)
    stage = {c.program_key: c.stage for c in going}
    rows = [Entry(day=c.due.date(), clock=_clock(c.due), title=f"{c.name} 신청 마감", kind="deadline", past=c.due < now, source_url=c.source_url) for c in loud if c.due]
    for o in picked:
        if stage[o.program_key] == "chosen" and o.apply_close_at.confirmed:
            rows.append(Entry(day=o.apply_close_at.value.date(), clock=_clock(o.apply_close_at.value), title=f"{o.name} 신청 마감", kind="deadline", past=o.apply_close_at.value < now, source_url=o.source_url))
        # 하루만 가는데 어느 날인지 모르면 넣지 않는다.
        if o.sessions_state != "check" and not (o.attendance_rule == "choose_one" and len(o.sessions) > 1):
            rows += [Entry(day=s.date, clock=_span(s.start, s.end), title=o.name, kind="belt", past=_over(s.date, s.end, now), source_url=o.source_url) for s in o.sessions]
    for number, e in enumerate(student.events):
        rows.append(Entry(day=e.start.date(), clock=f"{e.start:%H:%M}~{e.end:%H:%M}", title=e.label or "일정", kind="mine", past=e.end <= now, number=number))
    for number, t in enumerate(student.timetable):
        day = max(since, t.valid_from)
        while day <= min(until, t.valid_to):
            if DAYS[day.weekday()] == t.day:
                rows.append(Entry(day=day, clock=f"{t.start:%H:%M}~{t.end:%H:%M}", title=t.label or "수업", kind="mine", past=_over(day, t.end, now), weekly=number))
            day += timedelta(days=1)
    return sorted((r for r in rows if since <= r.day <= until), key=lambda r: (r.day, r.clock or "24"))


def _over(day: date, end: time | None, now: datetime) -> bool:
    """끝나는 시각을 모르면 그날이 지나야 끝난 것으로 본다."""
    return datetime.combine(day, end or time.max) <= now


def _span(start: time | None, end: time | None) -> str:
    return "" if start is None else f"{start:%H:%M}" + (f"~{end:%H:%M}" if end else "")


def _clock(moment: datetime) -> str:
    return "" if moment.time() in (time(0), time(23, 59)) else f"{moment:%H:%M}"


# --- 고른 뒤에 보여줄 순서 ----------------------------------------------------------


class Sheet(Model):
    """날짜를 고른 뒤 보여주는 다음 순서. 신청은 학생이 직접 한다."""

    title: str = "할 일에 넣어 뒀어요"
    text: str = "아직 신청된 것은 아니에요."
    steps: list[Filled]
    source_url: str = ""
    offering_id: str


def after_select(offering: Offering, now: datetime) -> Sheet:
    opens, closes = offering.apply_open_at, offering.apply_close_at
    until = f"{say_deadline(closes.value)}까지" if closes.confirmed else "마감일은 공지에서 확인해 주세요"
    if opens.confirmed and opens.value > now:
        until = f"{say_when(opens.value)}부터 {until}"
    did = {"SURVEY": "참여했어요", "CONTEST_JOIN": "제출했어요"}.get(offering.activity_code, "신청했어요")
    steps = [Filled(name="공지에서 직접 신청하기", detail=until), Filled(name=f"신청한 뒤 '{did}' 누르기", detail="누르면 신청 마감을 더 알리지 않아요")]
    days = list(dict.fromkeys(s.date for s in offering.sessions if s.date >= now.date())) if offering.sessions_state != "check" else []
    if days and offering.attendance_rule == "choose_one" and len(days) > 1:
        steps.append(Filled(name="고른 날에 참여하기", detail=", ".join(map(say_day, days[:5]))))
    elif days:
        first = next(s for s in offering.sessions if s.date == days[0])
        steps.append(Filled(name=f"{say_day(days[0])}{f' {first.start:%H:%M}' if first.start else ''} 참여하기", detail=f"{say_day(days[-1])}까지 {len(days)}일" if len(days) > 1 else "다녀온 뒤 '다녀왔어요'를 눌러 주세요"))
    return Sheet(steps=steps, source_url=offering.source_url, offering_id=offering.offering_id)
