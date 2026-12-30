"""대화에서 내 정보, 일정, 취향을 알아듣고 기억한다. 규칙으로만 읽고 AI 모델에 보내지 않는다."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from .contracts import EventEntry, Model, Student, TimetableEntry
from .match import DAYS, say_day

_WEEK = 16  # 매주 하는 일정은 한 학기 동안으로 기억한다.
_NO = r"피하|피해|싫|안\s*돼|안\s*되|안돼|빼|못\s*가|못가|못\s*해|어려|어렵|불가|힘들|바빠|바쁘"
_YES = r"괜찮|상관\s*없|상관없|가능|돼요|되요|풀어"
_LIKE = r"좋|선호|편해|편하|원해|나아|위주"
_ASK = r"\?|？|뭐|무엇|언제|어떻게|얼마|몇|왜|어느|까요|나요|있어요$"
_BELTS = ("WHITE", "YELLOW", "BLUE", "RED", "ORANGE")
_KOREAN = {"화이트": "WHITE", "옐로우": "YELLOW", "옐로": "YELLOW", "블루": "BLUE", "레드": "RED", "오렌지": "ORANGE"}
_CLOCK = r"(오전|아침|오후|저녁|밤|낮)?\s*(\d{1,2})(?::(\d\d)|\s*시(?:\s*(반)|\s*(\d{1,2})\s*분)?)"
_SPAN = re.compile(rf"{_CLOCK}\s*(?:부터|에서|~|-|–)\s*{_CLOCK}")
_PERIODS = {"morning": "오전", "afternoon": "오후", "evening": "저녁"}


class Remembered(Model):
    """알아들은 것. student는 고친 내 정보다."""

    student: Student
    lines: list[str]


def find_belt(text: str) -> str | None:
    upper = text.upper()
    return next((b for b in _BELTS if b in upper), None) or next((b for k, b in _KOREAN.items() if k in text), None)


def remember(text: str, student: Student, now: datetime) -> Remembered | None:
    """기억할 말이 아니면 None. 알아들었지만 쓸 수 없으면 ValueError를 낸다."""
    if re.search(r"(취향|좋아하는|피하는).*(지워|잊|초기화|없애)", text):
        return Remembered(student=student.model_copy(update={"preference": student.preference.model_copy(update={"avoid_days": [], "like_time": None})}),
                          lines=["취향을 지웠어요. 이제 가장 빠른 날짜부터 권해 드릴게요."])
    if found := _busy(text, now):
        return _save_busy(student, now.date(), *found)
    if re.search(_ASK, text):
        return None
    return _belt(text, student) or _grade(text, student) or _taste(text, student)


# --- 일정 -----------------------------------------------------------------------


def _busy(text: str, now: datetime):
    """'1월 8일 9시~12시 아르바이트', '매주 화요일 13시부터 17시까지 수업'"""
    span = _SPAN.search(text)
    if not span or re.search(r"\?|？|뭐|왜|언제", text):
        return None
    start, end = _clock(*span.groups()[:5]), _clock(*span.groups()[5:])
    if start is None or end is None:
        raise ValueError("없는 시각이에요. '1월 8일 9시~12시 아르바이트'처럼 적어 주세요.")
    if not span[1] and not span[3] and 1 <= start.hour <= 6:  # '2시~5시'는 오후로 본다.
        start = start.replace(hour=start.hour + 12)
    if end <= start and end.hour < 12:
        end = end.replace(hour=end.hour + 12)
    if end <= start:
        raise ValueError("끝나는 시각이 시작보다 늦어야 해요.")
    rest = (text[: span.start()] + " " + text[span.end() :])
    weekly = re.search(r"매주|마다", rest)
    days = [DAYS["월화수목금토일".index(d)] for d in re.findall(r"([월화수목금토일])요일", rest)]
    label = _label(rest)
    if weekly and days:
        return start, end, label, days, None
    day = _day(rest, now.date()) or (_next(days[0], now.date()) if days else None)
    return (start, end, label, [], day) if day else None


def _clock(half: str | None, hour: str, minute: str | None, thirty: str | None, spoken: str | None) -> time | None:
    h, m = int(hour), int(minute or spoken or (30 if thirty else 0))
    if half in ("오후", "저녁", "밤", "낮") and h < 12 and not (half == "낮" and h >= 10):
        h += 12
    if half in ("오전", "아침") and h == 12:
        h = 0
    return time(h, m) if h < 24 and m < 60 else None


def _day(text: str, today: date) -> date | None:
    for word, days in (("오늘", 0), ("내일", 1), ("모레", 2)):
        if word in text:
            return today + timedelta(days=days)
    if full := re.search(r"(20\d\d)\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", text):
        return _date(int(full[1]), int(full[2]), int(full[3]))
    if short := re.search(r"(\d{1,2})\s*(?:월|/|\.)\s*(\d{1,2})", text):
        day = _date(today.year, int(short[1]), int(short[2]))
        return day if day >= today else _date(today.year + 1, int(short[1]), int(short[2]))
    return None


def _date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        raise ValueError("없는 날짜예요. 다시 적어 주세요.") from None


def _next(day: str, today: date) -> date:
    return today + timedelta(days=(DAYS.index(day) - today.weekday()) % 7)


def _label(rest: str) -> str:
    text = re.sub(r"20\d\d\s*[-./년]\s*\d{1,2}\s*[-./월]\s*\d{1,2}\s*일?|\d{1,2}\s*(?:월|/|\.)\s*\d{1,2}\s*일?|매주|마다|[월화수목금토일]요일|\([월화수목금토일]\)|오늘|내일|모레", " ", rest)
    text = re.sub(r"까지|부터|에는|에\s|나\s|저는|나는|일정|기억해\s*줘|추가해\s*줘|넣어\s*줘|해야\s*해\S*|있어요?|있습니다|있음|이야|이에요|예요|[.,!~]|(?<=[가-힣]{2})(?:해요?|함|가요?|간다|합니다)(?=\s|$)", " ", f" {text} ")
    words = [re.sub(r"(?<=[가-힣]{2})(?:이|가|을|를|은|는)$", "", w) for w in text.split()]
    return " ".join(w for w in words if w)[:20] or "내 일정"


def _save_busy(student: Student, today: date, start: time, end: time, label: str, days: list[str], day: date | None) -> Remembered:
    clock = f"{start:%H:%M}~{end:%H:%M}"
    if day:
        event = EventEntry(start=datetime.combine(day, start), end=datetime.combine(day, end), label=label)
        if event in student.events:
            return Remembered(student=student, lines=[f"{say_day(day)} {clock} '{label}' 일정은 이미 알고 있어요."])
        events = sorted([*student.events, event], key=lambda e: e.start)
        return Remembered(student=student.model_copy(update={"events": events}), lines=[f"{say_day(day)} {clock} '{label}' 일정을 기억했어요.", "이 시간과 겹치는 날짜는 권하지 않을게요."])
    until = today + timedelta(weeks=_WEEK)
    rows = [TimetableEntry(day=d, start=start, end=end, label=label, valid_from=today, valid_to=until) for d in days]
    said = "·".join("월화수목금토일"[DAYS.index(d)] for d in days)
    return Remembered(student=student.model_copy(update={"timetable": [*student.timetable, *rows]}), lines=[f"매주 {said}요일 {clock} '{label}' 일정을 {say_day(until)}까지 기억할게요."])


# --- 벨트, 학년, 취향 --------------------------------------------------------------


def _belt(text: str, student: Student) -> Remembered | None:
    if "목표" not in text or not (belt := find_belt(text)):
        return None
    if student.current_belt in _BELTS and _BELTS.index(belt) <= _BELTS.index(student.current_belt):
        raise ValueError(f"지금 {student.current_belt} 벨트를 가지고 계셔서 그보다 높은 벨트를 목표로 골라 주세요.")
    return Remembered(student=student.model_copy(update={"target_belt": belt}), lines=[f"목표를 {belt} 벨트로 바꿨어요."])


def _grade(text: str, student: Student) -> Remembered | None:
    found = re.search(r"(?:나|저|이제|올해|내년)\S*\s.*?([1-6])\s*학년", text)
    if not found:
        return None
    return Remembered(student=student.model_copy(update={"grade": int(found[1])}), lines=[f"{found[1]}학년으로 기억했어요."])


def _taste(text: str, student: Student) -> Remembered | None:
    want, days = student.preference, [DAYS["월화수목금토일".index(d)] for d in re.findall(r"([월화수목금토일])요일", text)]
    days += ["SAT", "SUN"] if "주말" in text else ["MON", "TUE", "WED", "THU", "FRI"] if "평일" in text else []
    name = "주말" if "주말" in text else "평일" if "평일" in text else "·".join("월화수목금토일"[DAYS.index(d)] for d in days) + "요일"
    if days and re.search(_YES, text) and not re.search(_NO, text):
        kept = [d for d in want.avoid_days if d not in days]
        return Remembered(student=student.model_copy(update={"preference": want.model_copy(update={"avoid_days": kept})}), lines=[f"이제 {name}도 권해 드릴게요."])
    if days and re.search(_NO, text):
        avoid = [d for d in DAYS if d in {*want.avoid_days, *days}]
        return Remembered(student=student.model_copy(update={"preference": want.model_copy(update={"avoid_days": avoid})}),
                          lines=[f"기억했어요. {name}은 되도록 피해서 골라 드릴게요.", "다른 날이 없으면 알려는 드릴게요."])
    if re.search(r"시간대?\S*\s*(?:는|은)?\s*(?:아무|상관)", text):
        return Remembered(student=student.model_copy(update={"preference": want.model_copy(update={"like_time": None})}), lines=["이제 시간대를 가리지 않고 골라 드릴게요."])
    times = [key for key, words in (("morning", "오전|아침"), ("afternoon", "오후|낮"), ("evening", "저녁|밤")) if re.search(words, text)]
    if len(times) == 1 and re.search(_LIKE, text) and not re.search(rf"{_NO}|좋지|안\s*좋", text):
        return Remembered(student=student.model_copy(update={"preference": want.model_copy(update={"like_time": times[0]})}),
                          lines=[f"기억했어요. 되는 날짜가 여럿이면 {_PERIODS[times[0]]}부터 권해 드릴게요."])
    return None


def known(student: Student) -> list[str]:
    """내 정보로 기억하는 것."""
    want = student.preference
    rows = [f"지금 벨트는 {'없음' if student.current_belt == 'NONE' else student.current_belt}, 목표는 {student.target_belt}예요."]
    me = [f"{student.grade}학년" if student.grade else "", {"enrolled": "재학", "leave": "휴학"}.get(student.enrollment or "", ""), student.college, *student.majors]
    if any(me):
        rows.append(f"내 정보: {', '.join(filter(None, me))}.")
    days = "·".join("월화수목금토일"[DAYS.index(d)] for d in want.avoid_days)
    taste = [f"피하고 싶은 요일: {days}"] if days else []
    if want.like_time:
        taste.append(f"좋아하는 시간: {_PERIODS[want.like_time]}")
    if taste:
        rows.append(f"{', '.join(taste)}.")
    count = len(student.events) + len(student.timetable)
    rows.append(f"입력하신 일정은 {count}개예요." if count else "입력하신 일정은 아직 없어요. '1월 8일 9시~12시 아르바이트'처럼 말씀하시면 기억할게요.")
    return rows
