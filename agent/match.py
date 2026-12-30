"""③ 학생에게 맞는 활동인지 판단하고 이유를 붙인다 (M3).

점수를 매기지 않고 요건, 자격, 일정, 마감을 차례로 확인한다.
확실히 안 되는 것만 제외하고, 모르는 것은 확인 필요로 보여준다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from functools import lru_cache

from .contracts import (
    Check,
    Fill,
    JumpSnapshot,
    Mark,
    MatchChecks,
    MatchResult,
    Offering,
    PointRecord,
    RequirementStatus,
    Role,
    Session,
    Student,
)
from .extract import _grades, clean_title, words
from .profile import settle
from .requirements import fills_of, requirement_status
from .rules import activities, belt_rule, belts_before, code_of

DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
_VERDICTS = ("RECOMMEND", "CHECK_NEEDED", "REFERENCE", "NOT_FIT", "CLOSED")
_KINDS = {"required": 0, "elective": 1, "total": 2}


def match(
    student: Student, snapshot: JumpSnapshot, offerings: list[Offering], now: datetime, chosen: Sequence[Offering] = ()
) -> list[MatchResult]:
    """추천할 순서대로 돌려준다. chosen은 학생이 이미 고른 활동이다."""
    status = requirement_status(student, snapshot)
    results = [judge(student, snapshot, status, offering, now, chosen) for offering in offerings]
    return sorted(results, key=_order)


def judge(
    student: Student, snapshot: JumpSnapshot, status: RequirementStatus, offering: Offering, now: datetime,
    chosen: Sequence[Offering] = (),
) -> MatchResult:
    why: dict[str, list[str]] = {"requirement": [], "eligibility": [], "schedule": [], "deadline": []}
    confirm = list(offering.to_confirm)
    before, counted = taken(snapshot, offering)
    fill, requirement = _requirement(student, snapshot, status, offering, why["requirement"], confirm, before, counted)
    eligibility = _eligibility(student, offering, why["eligibility"], confirm)
    schedule = _schedule(student, offering, now, why["schedule"], confirm)
    if schedule != "fail" and (lines := overlaps(offering, chosen, now)):
        # 고른 활동에 선정되지 않을 수도 있으므로 제외하지 않는다.
        schedule = "unknown"
        confirm += lines
    deadline = _deadline(offering, now, why["deadline"])
    checks = MatchChecks(requirement=requirement, eligibility=eligibility, schedule=schedule, deadline=deadline)

    values = (requirement, eligibility, schedule)
    if deadline == "fail":
        verdict = "CLOSED"
    elif "fail" in values:
        verdict = "NOT_FIT"
    elif offering.kind == "survey" and offering.claimed_points.value is None:
        verdict = "REFERENCE"
    elif deadline == "unknown" or "unknown" in values:
        verdict = "CHECK_NEEDED"
    else:
        verdict = "RECOMMEND"
    excluded = verdict in ("CLOSED", "NOT_FIT")
    # 제외할 때는 걸린 이유만 보여준다.
    reasons = [line for name, lines in why.items() if not excluded or getattr(checks, name) == "fail" for line in lines]
    return MatchResult(
        student_id=student.student_id, offering_id=offering.offering_id, name=offering.name, verdict=verdict,
        fills=fill, role=_role(student, status, offering, fill, requirement, counted or bool(before) and _times(before) < 2),
        taken=[_said(r) for r in before], checks=checks, reasons=reasons, warnings=offering.warnings,
        to_confirm=[] if excluded else list(dict.fromkeys(confirm)),
        apply_open_at=offering.apply_open_at.value if offering.apply_open_at.confirmed else None,
        apply_close_at=offering.apply_close_at.value if offering.apply_close_at.confirmed else None,
        source_url=offering.source_url, computed_at=now,
    )


def _order(result: MatchResult) -> tuple:
    kind = _KINDS[result.fills.kind] if result.fills else 9
    points = result.fills.points if result.fills else 0
    return (_VERDICTS.index(result.verdict), kind, result.apply_close_at or datetime.max, -points, result.offering_id)


# --- 요건 -----------------------------------------------------------------


def _requirement(student, snapshot, status, offering, reasons, confirm, before, counted) -> tuple[Fill | None, Check]:
    belt, code = status.belt, offering.activity_code
    points = offering.claimed_points.value
    total_short = status.total_open is None or status.total_open > 0
    if offering.kind == "survey" and points is None:
        if not total_short:
            reasons.append(f"{belt} 총점을 이미 채워 이 조사로 채워지는 요건이 없습니다.")
            return None, "fail"
        confirm.append("포인트를 주는지 공지에 적혀 있지 않습니다. 주관 부서에 확인해 주세요.")
        reasons.append("총점이 모자라 참고로 보여드립니다.")
        return None, "unknown"
    if counted:
        reasons.append("이미 포인트를 신청했거나 받은 활동입니다.")
        return None, "fail"

    fills = fills_of(status, code, points or 0)
    promised = offering.claimed_points.state == "check"  # 준다고는 적혀 있고 점수만 모른다.
    no_points = points is None and offering.code_basis in ("none", "guess") and not promised
    if no_points and not offering.unread:
        # 이름만 비슷하고 포인트 안내도 없으면 큰사람포인트 활동으로 보지 않는다.
        fills = []
    if not fills:
        later = _helps_later(student, belt, code)
        if later:
            confirm.append(f"지금 채울 {belt}이 아니라 다음 단계인 {later} 요건에 해당합니다.")
        if no_points and (code == "UNKNOWN" or not offering.unread):
            reasons.append("큰사람포인트를 준다는 안내를 찾지 못했습니다.")
        elif status.total.need is None:
            reasons.append("총점을 몰라 이 활동이 필요한지 알 수 없습니다.")
            return None, "unknown"
        elif points is None and (total_short or promised and code == "UNKNOWN"):
            reasons.append("몇 점을 주는지 알 수 없습니다.")
            return None, "unknown"
        else:
            reasons.append(f"지금 부족한 {belt} 요건을 채우지 않습니다.")
        return None, "fail"

    best = fills[0]
    for fill in fills:
        if fill.kind == "required":
            item = next(i for i in status.items if i.item_id == fill.item_id)
            reasons.append(f"{belt} 필수 '{item.name}'에 해당합니다(현재 {item.progress.have:g}/{item.progress.need:g}{item.progress.unit}).")
        elif fill.kind == "elective":
            reasons.append(f"{belt} 선택 점수가 {status.elective_open:g}점 부족하고, 이 활동은 {_worth(points)}입니다.")
        elif status.total_open:
            reasons.append(f"{belt} 총점이 {status.total_open:g}점 부족하고, 이 활동은 {_worth(points)}입니다.")

    check: Check = "pass"
    if offering.code_basis in ("guess", "none") and best.kind != "total":
        # 이름만 비슷한 활동을 필수나 선택으로 단정하지 않는다.
        confirm.append(f"'{best.label}' 항목으로 인정되는지 주관 부서나 취업진로지원과(270-4833)에 확인해 주세요.")
        check = "unknown"
    if offering.claimed_points.state == "check" or (points is None and best.kind != "required"):
        check = "unknown"
    if best.kind == "required" and not _long_enough(offering, confirm):
        check = "unknown"
    # 두 번 넘게 승인된 활동은 다시 들어도 인정된다는 뜻이다.
    if (times := _times(before)) >= 2:
        reasons.append(f"전에도 {times}번 인정된 활동입니다.")
    elif before and best.kind != "required":
        # 다시 들어도 승인된 기록이 있어 제외하지는 않는다.
        confirm.append(f"전에 들은 활동으로 보입니다({_said(before[0])}). 다시 들어도 포인트가 인정되는지 확인해 주세요.")
        check = "unknown"
    return best, check


def _role(student, status, offering, fill: Fill | None, requirement: Check, known: bool) -> Role:
    if fill and fill.kind == "required":
        return "required"
    if known:
        return "taken"
    if fill:  # 여러 번 인정된 활동도 여기로 온다.
        return fill.kind
    if _helps_later(student, status.belt, offering.activity_code):
        return "later"
    codes = {spec["id"]: spec["codes"] for spec in belt_rule(status.belt)["required"]}
    if any(offering.activity_code in codes[i.item_id] and i.status in ("done", "waiting") for i in status.items):
        return "done"
    return "unknown" if requirement == "unknown" else "none"


def _worth(points: float | None) -> str:
    return "점수를 확인해야 하는 활동" if points is None else f"{points:g}점"


def taken(snapshot: JumpSnapshot, offering: Offering) -> tuple[list[PointRecord], bool]:
    """(전에 들은 같은 활동의 기록, 바로 이 활동의 포인트를 이미 신청했거나 받았는지). 최근 기록부터."""
    before, counted = [], False
    names = {core(n) for n in (offering.name, *offering.old_names)}
    if any(m.counted and m.program_key == offering.program_key for m in snapshot.marks):
        counted = True
    for record in [*snapshot.points, *(_as_record(m) for m in snapshot.marks if m.counted and m.point_id is None)]:
        if record.status not in ("submitted", "approved"):
            continue
        if record.offering_id == offering.offering_id:
            counted = True
        elif not _alike(names, core(record.program_name)):
            continue
        elif offering.kind == "survey" and _other_term(record.program_name, offering.name):
            continue  # 해마다 하는 조사는 해마다 새로 참여한다.
        elif record.submitted_at and offering.posted_at and offering.posted_at <= record.submitted_at <= offering.posted_at + _ONE_TERM:
            # 공지가 올라온 뒤의 기록이다. 학기나 차수가 다르면 다른 때에 들은 것이다.
            same = _round_numbers(record.program_name) == _round_numbers(offering.name)
            same = same and not _other_term(record.program_name, offering.name)
            counted |= same
            if not same:
                before.append(record)
        else:
            before.append(record)
    return sorted(before, key=lambda r: r.submitted_at or date.min, reverse=True), counted


def _as_record(mark: Mark) -> PointRecord:
    """버튼으로 표시한 활동도 전에 들은 활동으로 본다. 점수 계산에는 쓰지 않는다."""
    return PointRecord(
        point_id=f"mark:{mark.program_key}", category="", program_name=mark.name, offering_id=mark.offering_id, points=mark.points or 0,
        status="approved" if mark.stage == "approved" else "submitted", submitted_at=mark.day,
    )


_ONE_TERM = timedelta(days=180)
ROUND_WORD = r"제?\s*(\d{1,2})\s*(?:회차|차수|차|기)(?![가-힣])"


@lru_cache(maxsize=4096)
def core(name: str) -> str:
    """연도, 학기, 차수, 안내하는 말을 뺀 이름."""
    text = re.sub(r"(?<!\d)(?:20)?\d\d\s*(?:학\s*년도|년도|년)|(?<!\d)20\d\d(?!\d)|[12]\s*학기|[상하]반기|[동하]계|(?:여름|겨울)\s*방학", " ", clean_title(name))
    return re.sub(r"[^0-9A-Za-z가-힣]", "", words(re.sub(ROUND_WORD, " ", text))).upper()


@lru_cache(maxsize=4096)
def _round_numbers(name: str) -> frozenset[str]:
    return frozenset(re.findall(ROUND_WORD, name))


@lru_cache(maxsize=4096)
def _terms(name: str) -> tuple[frozenset[str], frozenset[str]]:
    halves = frozenset("1" if t[0] in "1상" else "2" for t in re.findall(r"[12]\s*학기|[상하]반기", name))
    return frozenset(re.findall(r"(?<!\d)20\d\d(?!\d)", name)), halves


def _other_term(one: str, other: str) -> bool:
    """둘 다 연도나 학기를 적었는데 서로 다른지."""
    return any(a and b and a != b for a, b in zip(_terms(one), _terms(other)))


def _alike(names: set[str], other: str) -> bool:
    """이름이 같거나, 한쪽이 다른 쪽을 거의 다 담고 있는지. '취업실전1'과 '취업실전3'처럼 숫자가 다르면 다른 활동이다."""
    for name in names:
        short, long = sorted((name, other), key=len)
        if len(short) >= 4 and short == long:
            return True
        if len(short) >= 8 and short in long and len(short) >= 0.75 * len(long) and re.findall(r"\d+", short) == re.findall(r"\d+", long):
            return True
    return False


def _times(before: list[PointRecord]) -> int:
    return sum(r.status == "approved" for r in before)


def _said(record: PointRecord) -> str:
    day = record.decided_at or record.submitted_at
    when = f"{day.year}. {day.month}. {day.day}. " if day else ""
    return f"{when}{'승인' if record.status == 'approved' else '신청'}, {record.points:g}점"


def _helps_later(student: Student, belt: str, code: str) -> str | None:
    if belt == student.target_belt:
        return None
    for later in [*belts_before(belt, student.target_belt), student.target_belt]:
        rule = belt_rule(later)
        if code in rule["elective"] or any(code in item["codes"] for item in rule["required"]):
            return later
    return None


def _long_enough(offering: Offering, confirm: list[str]) -> bool:
    """면접 교육은 취업진로지원과에서 들으면 시간과 관계없이 1회로 인정된다."""
    minimum = activities()[offering.activity_code].get("min_hours_outside")
    if minimum is None or "취업진로" in offering.organizer:
        return True
    if offering.total_hours is not None and offering.total_hours >= minimum:
        return True
    confirm.append(f"취업진로지원과 교육이 아니면 {minimum}시간 이상이어야 할 수 있습니다. 인정 여부를 확인해 주세요.")
    return False


# --- 자격 -----------------------------------------------------------------


def _eligibility(student: Student, offering: Offering, reasons: list[str], confirm: list[str]) -> Check:
    rule = offering.eligibility
    if not rule.found:
        if rule.other:
            return _settled(student, rule.other, reasons, confirm)
        confirm.append("신청 대상을 찾지 못했습니다. 공지에서 대상을 확인해 주세요.")
        return "unknown"
    result: Check = "pass"

    def unknown(message: str) -> None:
        nonlocal result
        result = "unknown"
        confirm.append(message)

    if rule.grades:
        target = ", ".join(map(str, rule.grades))
        if student.grade is None:
            unknown(f"{target}학년 대상입니다. 내 학년을 입력해 주세요.")
        elif student.grade not in rule.grades and rule.if_short and student.grade in (_grades(rule.if_short) or [student.grade]):
            unknown(f"{target}학년이 먼저입니다. {student.grade}학년도 신청할 수 있는지 확인해 주세요: {rule.if_short}")
        elif student.grade > 4 and 4 in rule.grades:  # 5년제나 6년제 학과. '3학년 이상'이면 되고, '3, 4학년'이면 공지에 따라 다르다.
            if not re.search(r"학년\s*(?:이상|부터)|전\s*학년|모든\s*학년", rule.quote):
                unknown(f"{target}학년 대상입니다. {student.grade}학년도 신청할 수 있는지 확인해 주세요.")
        elif student.grade not in rule.grades:
            reasons.append(f"{target}학년 대상이라 {student.grade}학년은 신청할 수 없습니다.")
            return "fail"
    if rule.min_registered_semesters:
        if student.registered_semesters is None:
            unknown(f"등록학기 {rule.min_registered_semesters}학기 이상이어야 합니다.")
        elif student.registered_semesters < rule.min_registered_semesters:
            reasons.append(f"등록학기 {rule.min_registered_semesters}학기 이상이어야 합니다(현재 {student.registered_semesters}학기).")
            return "fail"
    last, now_in = rule.max_registered_semesters, student.registered_semesters
    if last and (now_in > last if now_in is not None else student.grade is None or student.grade * 2 > last):
        unknown(f"등록학기 {last}학기까지 신청할 수 있습니다. 해당하는지 확인해 주세요.")
    if rule.enrollment:
        word = {"enrolled": "재학생", "leave": "휴학생"}[rule.enrollment]
        if student.enrollment is None:
            unknown(f"{word} 대상입니다.")
        elif student.enrollment != rule.enrollment:
            reasons.append(f"{word} 대상입니다.")
            return "fail"
    if rule.exclude_extra_semester and student.extra_semester:
        reasons.append("초과학기 학생은 신청할 수 없습니다.")
        return "fail"
    if rule.exclude_extra_semester and student.extra_semester is None and (student.registered_semesters or 0) > 8:
        unknown("초과학기 학생은 제외됩니다. 해당하는지 확인해 주세요.")
    if rule.exclude_graduating and student.graduating is not False and (student.graduating or student.grade is None or student.grade >= 4):
        unknown("졸업(예정)자나 수료생은 제외됩니다. 해당하는지 확인해 주세요.")
    others = _settled(student, rule.other, reasons, confirm)
    if others == "fail":
        return "fail"
    if others == "unknown":
        result = "unknown"
    if result == "pass":
        reasons.append("신청 대상에 해당합니다.")
    return result


def _settled(student: Student, conditions: list[str], reasons: list[str], confirm: list[str]) -> Check:
    """값으로 읽지 못한 조건을 처음에 입력한 내 정보로 판단하고, 모르는 것만 묻는다."""
    answers = [settle(student, c) for c in conditions]
    if refused := next((text for answer, text in answers if answer == "fail"), None):
        reasons.append(f"신청 조건에 맞지 않습니다: {refused}")
        return "fail"
    confirm += [f"신청 조건을 확인해 주세요: {text}" for answer, text in answers if answer is None]
    return "pass" if all(answer == "pass" for answer, _ in answers) else "unknown"


# --- 일정 -----------------------------------------------------------------


def _schedule(student: Student, offering: Offering, now: datetime, reasons: list[str], confirm: list[str]) -> Check:
    if offering.attendance_rule == "none":
        return "pass"
    if not offering.sessions:
        confirm.append("활동 날짜와 시간을 공지에서 확인해 주세요.")
        return "unknown"
    if all(session_end(s) < now for s in offering.sessions):
        reasons.append("활동이 이미 끝났습니다.")
        return "fail"
    upcoming = [s for s in offering.sessions if session_end(s) >= now]
    clashes, unclear = [], False
    for session in upcoming:
        found, sure = clash(student, session)
        if found:
            clashes.append(f"{say_day(session.date)} {found}")
        unclear |= not sure
    if offering.attendance_rule == "choose_one" and len(clashes) < len(upcoming):
        if unclear or offering.sessions_state == "check":
            confirm.append("선택할 회차의 시간을 확인해 주세요.")
            return "unknown"
        if student.timetable or student.events:
            reasons.append("겹치지 않는 회차가 있습니다.")
        else:
            confirm.append("입력한 일정이 없어 겹치는지 확인하지 못했습니다.")
        return "pass"
    if clashes and offering.sessions_state != "check" and offering.attendance_rule != "unknown":
        reasons.append(f"내 일정과 겹칩니다: {', '.join(clashes[:3])}.")
        return "fail"
    if clashes:
        confirm.append(f"내 일정과 겹칠 수 있습니다: {', '.join(clashes[:3])}.")
        return "unknown"
    if unclear or offering.sessions_state == "check":
        confirm.append("활동 시간이 정확하지 않아 겹치는 일정이 있는지 확인해 주세요.")
        return "unknown"
    if student.timetable or student.events:
        reasons.append("입력한 일정과 겹치지 않습니다.")
    else:
        confirm.append("입력한 일정이 없어 겹치는지 확인하지 못했습니다.")
    return "pass"


def overlaps(offering: Offering, chosen: Sequence[Offering], now: datetime) -> list[str]:
    """이미 고른 다른 활동과 시간이 겹치면 활동마다 한 줄. 날짜와 시각이 확실한 회차만 본다."""
    mine = _sure_times(offering, now)
    lines = []
    for other in chosen:
        if other.program_key == offering.program_key or other.attendance_rule == "choose_one":
            continue
        theirs = _sure_times(other, now)
        clashing = [start for start, end in mine if any(start < e and end > s for s, e in theirs)]
        if not clashing or offering.attendance_rule == "choose_one" and len(clashing) < len(mine):
            continue
        days = sorted({start.date() for start in clashing})
        lines.append(f"고른 활동 '{other.name}'과 시간이 겹칩니다: {', '.join(map(say_day, days[:3]))}.")
    return lines


def _sure_times(offering: Offering, now: datetime) -> list[tuple[datetime, datetime]]:
    if offering.cancelled or offering.attendance_rule == "none" or offering.sessions_state == "check":
        return []
    return [
        (datetime.combine(s.date, s.start), datetime.combine(s.date, s.end))
        for s in offering.sessions if s.start and s.end and session_end(s) >= now
    ]


def blockers(student: Student, offering: Offering, now: datetime, applied: bool = False) -> dict[str, str]:
    """고른 활동에 참여하기 어려운 학생 쪽 까닭. 신청을 마쳤으면 학년과 등록학기는 다시 따지지 않는다."""
    if applied:
        rule = offering.eligibility.model_copy(update={"grades": [], "min_registered_semesters": None})
        offering = offering.model_copy(update={"eligibility": rule})
    eligibility, schedule = [], []
    found = {}
    if _eligibility(student, offering, eligibility, []) == "fail":
        found["eligibility"] = eligibility[-1]
    if _schedule(student, offering, now, schedule, []) == "fail" and "겹칩니다" in schedule[-1]:
        found["schedule"] = schedule[-1]
    return found


def say_day(day: date) -> str:
    return f"{day.month}/{day.day}({'월화수목금토일'[day.weekday()]})"


def session_end(session: Session) -> datetime:
    return datetime.combine(session.date, session.end or time(23, 59))


def clash(student: Student, session: Session) -> tuple[str, bool]:
    """겹치는 일정 이름과, 시각을 알고 판단했는지 여부."""
    day = session.date
    busy: list[tuple[datetime, datetime, str]] = [
        (datetime.combine(day, t.start), datetime.combine(day, t.end), t.label or "수업")
        for t in student.timetable
        if t.day == DAYS[day.weekday()] and t.valid_from <= day <= t.valid_to
    ]
    first, last = datetime.combine(day, time(0)), datetime.combine(day, time(0)) + timedelta(days=1)
    busy += [(e.start, e.end, e.label or "일정") for e in student.events if e.start < last and e.end > first]
    if session.start is None or session.end is None:
        return "", not busy
    start, end = datetime.combine(day, session.start), datetime.combine(day, session.end)
    return next((label for s, e, label in busy if s < end and e > start), ""), True


# --- 마감 -----------------------------------------------------------------


def _deadline(offering: Offering, now: datetime, reasons: list[str]) -> Check:
    opens, closes = offering.apply_open_at, offering.apply_close_at
    if offering.cancelled:
        reasons.append("취소된 활동입니다.")
        return "fail"
    if offering.closed:
        reasons.append("모집이 마감된 공지입니다.")
        return "fail"
    if not closes.confirmed:
        # 날짜가 이미 끝난 활동은 마감일을 몰라도 신청할 수 없다.
        if offering.sessions and offering.sessions_state != "check" and all(session_end(s) < now for s in offering.sessions):
            reasons.append("활동이 이미 끝났습니다.")
            return "fail"
        if _too_old(offering, now.date()):
            reasons.append("마감일이 적혀 있지 않은 오래된 공지입니다.")
            return "fail"
        return "unknown"
    if closes.value < now:
        reasons.append(f"{say_deadline(closes.value)}에 신청이 끝났습니다.")
        return "fail"
    if opens.confirmed and opens.value > now:
        reasons.append(f"{say_when(opens.value)}부터 {say_deadline(closes.value)}까지 신청할 수 있습니다.")
    else:
        reasons.append(f"{say_deadline(closes.value)}까지 신청할 수 있습니다.")
    return "pass"


def _too_old(offering: Offering, today: date) -> bool:
    if offering.activity_end and offering.activity_end >= today:  # 몇 달 동안 하는 활동
        return False
    limit = 14 if offering.kind == "survey" else 60
    return offering.posted_at is not None and (today - offering.posted_at).days > limit


def say_when(moment: datetime) -> str:
    clock = "" if moment.time() in (time(0), time(23, 59)) else f" {moment:%H:%M}"
    return f"{moment.month}월 {moment.day}일({'월화수목금토일'[moment.weekday()]}){clock}"


def say_deadline(moment: datetime) -> str:
    """0시 마감은 전날 밤이 끝나는 때라고 말한다. 예: 12월 31일(목) 24:00"""
    return f"{say_when(moment - timedelta(minutes=1))} 24:00" if moment.time() == time(0) else say_when(moment)
