"""벨트 취득 계획. 남은 항목을 언제, 무엇부터 할지 순서를 정한다.

지금 신청할 수 있는 활동은 마감 순으로, 공지 없이 할 수 있는 것은 그다음에, 공지를 기다려야 하는 것은 맨 뒤에 둔다.
언제 모집하는지는 지난 공지(data/seasons.json)에서 확인한 달만 말하고, 모르면 모른다고 한다. AI 모델은 쓰지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal

from .assistant import _OPEN, _title, tell
from .contracts import Belt, JumpSnapshot, KstDatetime, MatchResult, Model, Offering, RequirementStatus, StatusItem, Student
from .match import DAYS, overlaps, say_day, say_deadline, say_when
from .pipeline import Overview, sibling
from .requirements import requirement_status
from .rules import activities, activity_name, belt_rule, seasons
from .tasks import activity_end

Kind = Literal["required", "elective", "total"]
_BOOK_DAYS = 14  # 책 한 권에 잡는 날
_BOOK_POINTS = 15.0  # 권당 15점이나 20점이다. 모자라지 않게 낮은 쪽으로 센다.
_ALONE = ("CERT_", "HISTORY_", "KOREAN_", "HANJA_", "CONTEST_")  # 혼자 준비하는 것


class Step(Model):
    step_id: str
    when: Literal["doing", "now", "anytime", "wait"]  # 하는 중, 지금 신청, 언제든 가능, 공지를 기다림
    kind: Kind
    title: str
    text: str  # 언제, 어떻게
    due: KstDatetime | None = None
    opens: KstDatetime | None = None  # 아직 신청이 열리지 않았으면 열리는 때
    points: float | None = None
    months: list[int] = []  # 지난 공지에서 모집을 확인한 달
    item_id: str | None = None
    offering_id: str | None = None  # 권하는 회차
    offering_ids: list[str] = []  # 고를 수 있는 회차
    source_url: str = ""


class Way(Model):
    """선택 점수를 채우는 방법 하나."""

    name: str
    points: str
    when: str


class Forecast(Model):
    """하는 중인 것과 지금 신청할 수 있는 것을 모두 했을 때."""

    activities: int
    required_done: int
    elective: float
    total: float | None


class Ahead(Model):
    """이 벨트 다음에 채울 벨트."""

    belt: Belt
    required: int
    elective: float
    total: float | None


class Plan(Model):
    student_id: str
    belt: Belt
    headline: str
    lines: list[str]
    steps: list[Step]
    forecast: Forecast
    elective_gap: float  # 계획한 활동을 모두 해도 모자란 선택 점수
    total_gap: float | None
    ways: list[Way] = []
    ahead: list[Ahead] = []
    prefer: dict[str, str] = {}  # 비서가 권할 회차와 그 까닭. assistant.tell에 넣는다.
    made_at: KstDatetime

    @property
    def text(self) -> str:
        rows = [self.headline, *self.lines]
        for when, label in LABELS.items():
            if mine := [s for s in self.steps if s.when == when]:
                rows += ["", label, *(f"  {n}. {s.title}{f' (+{s.points:g}점)' if s.points and s.when != 'wait' else ''}\n     {s.text}" for n, s in enumerate(mine, 1))]
        if self.ways:
            rows += ["", "선택 점수를 채우는 방법", *(f"  - {w.name} {w.points}: {w.when}" for w in self.ways)]
        return "\n".join(rows)


LABELS = {"doing": "하는 중", "now": "지금 신청할 것", "anytime": "공지 없이 할 수 있는 것", "wait": "공지를 기다릴 것"}


def make_plan(
    student: Student, snapshot: JumpSnapshot, view: Overview, offerings: Sequence[Offering], now: datetime, point_deadline: datetime | None = None,
) -> Plan:
    """view는 pipeline.overview의 결과, offerings는 latest를 거친 활동이다. 점수는 다시 계산하지 않고 view의 값을 쓴다."""
    status, rule = view.status, belt_rule(view.status.belt)
    specs = {s["id"]: s for s in rule["required"]}
    steps = _doing(status, view, {o.offering_id: o for o in offerings})
    finder = _Finder(student, snapshot, view, offerings, now)

    # 필수: 공지가 있으면 신청, 없으면 혼자 할 수 있는지, 그것도 아니면 기다린다.
    extra, done = 0.0, status.summary.required_done  # 앞으로 할 필수 항목의 점수, 계획대로 하면 채워지는 수
    for item in status.items:
        if item.status in ("done", "waiting"):
            done += item.status == "waiting"
            continue
        codes = specs[item.item_id]["codes"]
        short = max(int(item.progress.short), 1) - sum(s.item_id == item.item_id for s in steps)
        found, guide = finder.take(short, item.item_id)
        steps += found
        if (short := short - len(found)) <= 0:
            done += 1
            continue
        step = _alone(item, codes, short, now, point_deadline, guide) or _waiting(item, codes, now)
        extra += step.points or 0
        steps.append(step)

    # 필수로 인정되는 활동은 선택 점수에 들어가지 않는다(belts.json에서 서로 겹치지 않는다).
    steps += finder.fill("elective", status.elective.need - sum(s.points or 0 for s in steps if s.kind == "elective"))
    elective = sum(s.points or 0 for s in steps if s.kind == "elective")
    elective_gap = max(status.elective.need - elective, 0)

    # 총점: 필수와 선택을 채우며 함께 오르는 점수를 빼고도 모자라면 포인트 채우기 활동을 더한다.
    total_gap = None
    total = sum(s.points or 0 for s in steps if s.when in ("doing", "now"))
    if status.total.need is not None:
        filler = finder.fill("total", status.total.need - total - extra - elective_gap)
        steps += filler
        total += sum(s.points or 0 for s in filler)
        total_gap = max(status.total.need - total - extra - elective_gap, 0)
    steps += _rest(status, elective_gap, total_gap)

    order = ["doing", "now", "anytime", "wait"]
    steps.sort(key=lambda s: (order.index(s.when), bool(s.opens), s.due or datetime.max, _soon(s.months, now) if s.when == "wait" else 0))
    forecast = Forecast(
        activities=sum(s.when in ("doing", "now") for s in steps), required_done=done, elective=status.elective.earned + elective,
        total=None if status.total.earned is None else status.total.earned + total,
    )
    return Plan(
        student_id=student.student_id, belt=status.belt, headline=headline(status), lines=_lines(status, steps, elective_gap, total_gap),
        steps=steps, forecast=forecast, elective_gap=elective_gap, total_gap=total_gap,
        ways=ways(status.belt, now) if elective_gap else [], ahead=_ahead(student, snapshot, status), prefer=finder.prefer, made_at=now,
    )


def headline(status: RequirementStatus) -> str:
    """총점은 필수와 선택을 채워도 모자랄 때만 말한다."""
    if status.complete:
        return f"{status.belt}에 필요한 것을 모두 채웠어요"
    if status.pending and status.pending.ready:
        return f"표시하신 대로면 {status.belt}에 필요한 것을 모두 채웠어요"
    required = status.summary.required_total - status.summary.required_done
    parts = [f"필수 {required}개"] if required else []
    parts += [f"선택 {status.elective.need:g}점"] if status.elective.need else []
    codes = {s["id"]: s["codes"] for s in belt_rule(status.belt)["required"]}
    along = sum(min((_least(c) or 0 for c in codes[i.item_id]), default=0) * max(i.progress.short, 1) for i in status.items if i.status in ("missing", "unknown"))
    if status.total.need and status.total.need > status.elective.need + along:
        parts.append(f"총점 {status.total.need:g}점")
    return f"{status.belt}까지 {', '.join(parts)} 남았어요" if parts else f"{status.belt}의 총점을 확인해 주세요"


def _lines(status: RequirementStatus, steps: list[Step], elective_gap: float, total_gap: float | None) -> list[str]:
    if status.complete:
        return ["JUMP에서 벨트를 신청하시면 돼요."]
    if status.pending and status.pending.ready:
        return ["벨트를 신청하기 전에 JUMP 엑셀을 새로 올려 확인해 주세요."]
    todo = [s for s in steps if s.when == "now"]
    first = next((s for s in todo if not s.opens), todo[0]) if todo else next((s for s in steps if s.when == "anytime"), None)
    lines = []
    if todo:
        until = f"{say_when(first.opens)}에 신청이 열리는 " if first.opens else f"{say_deadline(first.due)}에 마감되는 " if first.due else ""
        lines.append(f"{until}'{first.title}'부터 신청하세요.")
    elif first:
        lines.append(f"지금 신청할 활동은 없어요. '{first.title}'부터 시작하세요.")
    elif any(s.when == "wait" for s in steps):
        lines.append("지금은 기다리시면 돼요. 맞는 공지가 올라오면 알려 드릴게요.")
    if elective_gap and elective_gap < status.elective.need:
        lines.append(f"계획한 활동을 모두 해도 선택 점수가 {elective_gap:g}점 모자라요.")
    elif status.elective.need and not elective_gap:
        lines.append("계획한 활동을 모두 하면 선택 점수가 다 채워져요.")
    if total_gap:
        lines.append(f"총점은 {total_gap:g}점을 더 채워야 해요.")
    return lines


# --- 하는 중 ---------------------------------------------------------------------


def _doing(status: RequirementStatus, view: Overview, by_id: dict[str, Offering]) -> list[Step]:
    going = {a.program_key: a for a in status.pending.activities if a.program_key} if status.pending else {}
    fills = {m.offering_id: m.fills for m in view.matches if m.verdict in _OPEN}
    steps = []
    for row in view.check_ins:
        mine, offering = going.get(row.program_key), by_id.get(row.offering_id)
        closes, points = offering.apply_close_at if offering else None, None
        kind, item_id = (mine.kind, mine.item_id) if mine else ("total", None)
        if mine is None and (fill := fills.get(row.offering_id)):  # 고르기만 한 활동
            kind, item_id, points = fill.kind, fill.item_id, fill.points or None
        elif mine and (mine.counted or row.stage == "applied" or row.stage == "attended" and offering and offering.point_entry == "student"):
            points = mine.points  # 엑셀에 이미 들어 있는 활동은 세지 않는다.
        steps.append(Step(
            step_id=f"doing:{row.program_key}", when="doing", kind=kind, title=row.name, text=row.text,
            due=closes.value if closes and closes.confirmed and row.stage == "chosen" else None, points=points,
            item_id=item_id, offering_id=row.offering_id, source_url=row.source_url,
        ))
    # 버튼으로 표시하지 않았지만 JUMP에 신청해 둔 것
    for number, row in enumerate(a for a in (status.pending.activities if status.pending else []) if not a.program_key):
        steps.append(Step(
            step_id=f"doing:jump:{number}", when="doing", kind=row.kind, title=row.name, text="JUMP에 신청한 포인트의 승인을 기다리고 있어요.",
            points=row.points, item_id=row.item_id,
        ))
    seen = {s.item_id for s in steps}
    steps += [
        Step(step_id=f"doing:{i.item_id}", when="doing", kind="required", title=i.name, text="포인트는 승인됐어요. JUMP 이수현황에 반영됐는지 확인해 주세요.", item_id=i.item_id)
        for i in status.items if i.status == "waiting" and i.item_id not in seen
    ]
    return steps


# --- 지금 신청할 것 --------------------------------------------------------------


def _days(offering: Offering) -> set[str]:
    return {DAYS[s.date.weekday()] for s in offering.sessions}


class _Finder:
    """신청할 수 있는 활동을 회차끼리 묶고, 서로 시간이 겹치지 않게 고른다."""

    def __init__(self, student: Student, snapshot: JumpSnapshot, view: Overview, offerings: Sequence[Offering], now: datetime) -> None:
        self.now, self.belt, self.avoid = now, view.status.belt, set(student.preference.avoid_days)
        self.by_id = {o.offering_id: o for o in offerings}
        mine = {c.program_key for c in view.check_ins}
        self.planned = [o for o in offerings if o.program_key in mine]
        open_ = [(m, self.by_id[m.offering_id]) for m in view.matches if m.verdict in _OPEN and m.offering_id in self.by_id]
        self.groups: list[list[tuple[MatchResult, Offering]]] = []
        for row in open_:
            if row[1].program_key in {*mine, *student.dismissed} or sibling(row[1], self.planned):
                continue
            home = next((g for g in self.groups if sibling(row[1], [o for _, o in g])), None)
            home.append(row) if home else self.groups.append([row])
        # 어느 회차가 좋은지는 비서가 고른 것을 그대로 따른다.
        said = tell(student, snapshot, [o for g in self.groups for _, o in g], now, self.planned)
        self.picks = {m.pick for m in said if m.pick}
        self.prefer: dict[str, str] = {}

    def take(self, count: int, item_id: str) -> tuple[list[Step], str]:
        """필수 항목을 채울 활동을 먼저 마감되는 것부터 count개. 확인이 필요해도 넣는다. 이용 방법만 알리는 공지면 그 주소를 함께 돌려준다."""
        steps, guide = [], ""
        for group in sorted(self.groups, key=self._closes):
            if not any(m.fills and m.fills.item_id == item_id for m, _ in group):
                continue
            if self._closes(group) == datetime.max and group[0][1].activity_code in seasons()["anytime"]:
                guide = group[0][1].source_url  # 'AI 면접 이수 방법 안내'처럼 언제든 할 수 있는 것
            elif len(steps) < count and (step := self._step(group, "required")):
                steps.append(step)
        return steps, guide

    def fill(self, kind: Kind, need: float) -> list[Step]:
        """점수가 확실한 활동을 마감 순으로 담아 need를 채우고, 없어도 되는 것은 다시 뺀다."""
        steps, left = [], need
        for group in sorted(self.groups, key=self._closes):
            sure = all(m.checks.requirement == "pass" and m.fills and m.fills.kind == kind and m.fills.points for m, _ in group)
            dated = self._closes(group) != datetime.max or any((end := activity_end(o)) and end > self.now for _, o in group)
            if left > 0 and sure and dated and (step := self._step(group, kind)):
                steps.append(step)
                left -= step.points or 0
        for step in sorted(steps, key=lambda s: s.points or 0):
            if left + (step.points or 0) <= 0:
                steps.remove(step)
                left += step.points or 0
                self.planned = [o for o in self.planned if o.offering_id not in step.offering_ids]
        return steps

    def _blocked(self, offering: Offering, group) -> list[str]:
        """이 회차를 고르면 들을 수 없게 되는 필수, 선택 활동."""
        return [
            g[0][1].name for g in self.groups if g is not group and any(m.fills and m.fills.kind != "total" for m, _ in g)
            and any(not overlaps(o, self.planned, self.now) for _, o in g) and all(overlaps(o, [*self.planned, offering], self.now) for _, o in g)
        ]

    def _closes(self, group) -> datetime:
        return min((m.apply_close_at for m, _ in group if m.apply_close_at), default=datetime.max)

    def _step(self, group, kind: Kind) -> Step | None:
        free = [(m, o) for m, o in group if o not in self.planned and not overlaps(o, self.planned, self.now)]
        if not free:
            return None
        free.sort(key=lambda r: (r[1].offering_id not in self.picks, r[0].verdict != "RECOMMEND", r[0].apply_close_at or datetime.max))
        match, offering = free[0]
        picked, why = len(free) == 1 or offering.offering_id in self.picks, ""
        if picked and len(free) > 1 and (lost := self._blocked(offering, group)):
            # 이 회차 때문에 다른 활동을 못 듣게 되면, 둘 다 들을 수 있는 회차로 바꾼다.
            for other_match, other in free[1:]:
                if self.avoid & _days(other) - _days(offering):  # 피하고 싶다고 한 요일로는 바꾸지 않는다.
                    continue
                if other_match.verdict == "RECOMMEND" and len(self._blocked(other, group)) < len(lost):
                    saved = next(n for n in lost if n not in self._blocked(other, group))
                    match, offering, why = other_match, other, f"이 회차로 하면 '{saved}'도 함께 들을 수 있어요."
                    self.prefer[other.offering_id] = why
                    break
        if picked:
            self.planned.append(offering)
        title = offering.name if len(group) == 1 else _title([(o, m) for m, o in group], True)
        if match.apply_open_at and match.apply_open_at > self.now:
            until = f"부터 {say_deadline(match.apply_close_at)}까지 신청하세요." if match.apply_close_at else "에 신청이 열려요."
            text = f"{say_when(match.apply_open_at)}{until}"
        else:
            text = f"{say_deadline(match.apply_close_at)}까지 신청하세요." if match.apply_close_at else "신청 마감을 공지에서 확인해 주세요."
        if picked and offering.sessions and offering.sessions_state != "check":
            days = list(dict.fromkeys(s.date for s in offering.sessions if s.date >= self.now.date()))
            if days and offering.attendance_rule == "choose_one" and len(days) > 1:
                text += f" {', '.join(map(say_day, days[:4]))} 중 하루예요."
            elif days:
                text += f" 활동일은 {say_day(days[0])}{f'부터 {say_day(days[-1])}까지예' if len(days) > 1 else '이에'}요."
        elif not picked:
            text += f" {len(free)}개 회차 중 하나를 고르시면 돼요."
        if asks := [c for c in match.to_confirm if (match.apply_close_at or "마감" not in c) and not c.startswith("입력한 일정이 없어")]:
            text += f" 확인할 것: {asks[0]}"
        text += f" {why}" if why else ""
        return Step(
            step_id=f"now:{offering.program_key}", when="now", kind=kind, title=title, text=text, due=match.apply_close_at,
            opens=match.apply_open_at if match.apply_open_at and match.apply_open_at > self.now else None,
            points=offering.claimed_points.value if offering.claimed_points.confirmed else None, item_id=match.fills.item_id if match.fills else None,
            offering_id=offering.offering_id if picked else None, offering_ids=[o.offering_id for _, o in free], source_url=offering.source_url,
        )


# --- 혼자 할 것과 기다릴 것 ----------------------------------------------------------


def _alone(item: StatusItem, codes: list[str], short: int, now: datetime, point_deadline: datetime | None, url: str = "") -> Step | None:
    """공지가 없어도 할 수 있는 필수 항목."""
    code = next((c for c in codes if c in seasons()["anytime"]), None)
    if code is None:
        return None
    text, due, points = seasons()["anytime"][code], None, _least(code)
    if code == "BOOK":
        points, ends = _BOOK_POINTS * short, now + timedelta(days=_BOOK_DAYS * short)
        text = f"{short}권이 남았어요. 2주에 한 권이면 {say_day(ends.date())}쯤 끝나요."
        if point_deadline and now < point_deadline < ends:
            due, days = point_deadline, max((point_deadline - now).days // short, 1)
            text = f"{short}권이 남았어요. 포인트 신청 마감이 {say_deadline(point_deadline)}이라 {days}일에 한 권씩 읽어야 해요."
    elif code == "LANG":
        points = None  # 전에 받은 점수보다 오른 만큼만 더해져 미리 알 수 없다.
    if item.status == "unknown" and item.note:
        text = item.note
    if point_deadline and now < point_deadline and code != "BOOK":
        due = point_deadline
    return Step(step_id=f"anytime:{item.item_id}", when="anytime", kind="required", title=item.name, text=text, due=due, points=points, item_id=item.item_id, source_url=url)


def _waiting(item: StatusItem, codes: list[str], now: datetime) -> Step:
    found = {m for c in codes for m in seasons()["months"].get(c, [])}
    months, points = sorted(found), [p for c in codes if (p := _least(c))]
    text = f"{_say_months(months)} 맞는 공지가 올라오면 알려 드릴게요." if months else "언제 모집하는지는 아직 몰라요. 맞는 공지가 올라오면 알려 드릴게요."
    return Step(
        step_id=f"wait:{item.item_id}", when="wait", kind="required", title=item.name, text=text, months=months, points=min(points, default=None), item_id=item.item_id,
    )


def _rest(status: RequirementStatus, elective_gap: float, total_gap: float | None) -> list[Step]:
    steps = []
    if elective_gap:
        steps.append(Step(step_id="wait:elective", when="wait", kind="elective", title=f"선택 점수 {elective_gap:g}점 더 채우기",
                          text="선택 점수를 주는 공지가 올라오면 알려 드릴게요. 자격증처럼 혼자 준비할 수 있는 것도 있어요."))
    if total_gap:
        steps.append(Step(step_id="wait:total", when="wait", kind="total", title=f"총점 {total_gap:g}점 더 채우기", text="큰사람포인트를 주는 공지가 올라오면 알려 드릴게요."))
    if status.total.need is None:
        steps.append(Step(step_id="anytime:total", when="anytime", kind="total", title="총점 확인하기", text="포인트 승인내역 엑셀을 올리시면 총점이 얼마나 남았는지 알려 드릴게요."))
    return steps


def ways(belt: Belt, now: datetime) -> list[Way]:
    """이 벨트의 선택 점수로 인정되는 활동. 곧 모집할 것부터, 혼자 준비할 수 있는 것은 뒤에 둔다."""
    rows = []
    for code in belt_rule(belt)["elective"]:
        points, months = activities()[code]["points"], seasons()["months"].get(code, [])
        said = f"{min(points):g}~{max(points):g}점" if isinstance(points, list) else f"{points:g}점"
        alone = code.startswith(_ALONE)
        when = "혼자 준비할 수 있어요." if alone else _say_months(months) if months else "공지가 올라오면 알려 드릴게요."
        rows.append(((alone, _soon(months, now), code), Way(name=activity_name(code), points=said, when=when)))
    return [way for _, way in sorted(rows, key=lambda r: r[0])]


def _ahead(student: Student, snapshot: JumpSnapshot, status: RequirementStatus) -> list[Ahead]:
    belts = [b for b in [*status.blocked_by, status.target_belt] if b != status.belt]
    rows = [requirement_status(student, snapshot, b) for b in dict.fromkeys(belts)]
    return [Ahead(belt=r.belt, required=r.summary.required_total - r.summary.required_done, elective=r.elective.need, total=r.total.need) for r in rows]


def _least(code: str) -> float | None:
    points = activities().get(code, {}).get("points")
    return float(min(points)) if isinstance(points, list) else float(points) if points else None


def _say_months(months: list[int]) -> str:
    return f"{seasons()['year']}년에는 {', '.join(f'{m}월' for m in months)}에 모집했어요."


def _soon(months: list[int], now: datetime) -> int:
    """몇 달 뒤에 다시 모집할 만한지. 모르면 뒤로 보낸다."""
    return min(((m - now.month) % 12 for m in months), default=99)
