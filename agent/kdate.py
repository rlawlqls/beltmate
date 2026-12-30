"""한국어 공지에 적힌 날짜와 시각을 읽는다. 요일이 틀리면 표시한다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

WEEKDAYS = "월화수목금토일"
_WEEK = r"(?:\s*[(（]\s*(?P<{0}w>[월화수목금토일])(?:요일)?\s*(?:,[^)）]*)?[)）])?"
_YEAR = r"(?:(?P<{0}y>20\d\d|['’‘`]\s?\d\d)\s*[.년/-]\s*)?"
_DATE = _YEAR + r"(?<![\d.:/-])(?P<{0}m>1[0-2]|0?[1-9])\s*(?:[./-]|월)\s*(?P<{0}d>3[01]|[12]\d|0?[1-9])(?![\d:])\s*(?P<{0}u>일|\.)?" + _WEEK
_TIME = r"(?:\s*,?\s*(?P<{0}ap>오전|오후|낮|밤|저녁|정오|자정)?\s*(?:(?P<{0}h>2[0-4]|1\d|0?\d)\s*(?::\s*(?P<{0}mi>[0-5]\d)|시(?:\s*(?P<{0}mk>[0-5]?\d)\s*분)?))?)"


def _named(pattern: str, prefix: str) -> str:
    return pattern.replace("{0}", prefix)


_POINT = re.compile(_named(_DATE + _TIME, "a"))
_CLOCK = re.compile(r"(?P<h1>[01]?\d|2[0-4])\s*:\s*(?P<m1>[0-5]\d)\s*[~∼～\-–]\s*(?P<h2>[01]?\d|2[0-4])\s*:\s*(?P<m2>[0-5]\d)")
_PERIOD = re.compile(r"(?P<list>\d{1,2}(?:\s*,\s*\d{1,2})*)\s*교시")
_DAY_ONLY = re.compile(r"\s*(?P<d>3[01]|[12]\d|0?[1-9])\s*일" + _named(_WEEK, "z"))
RANGE_MARK = re.compile(r"^\s*(?:부터)?\s*[~∼～\-–]\s*")


@dataclass
class Moment:
    day: date
    clock: time | None
    weekday_ok: bool
    year_stated: bool
    text: str
    start: int
    end: int

    @property
    def at_end_of_day(self) -> datetime:
        return datetime.combine(self.day, self.clock or time(23, 59))

    @property
    def at_start_of_day(self) -> datetime:
        return datetime.combine(self.day, self.clock or time(0, 0))


def _clock(found: re.Match, prefix: str = "a") -> tuple[time | None, int]:
    """시각과, 다음 날로 넘기는 일수."""
    word = found.group(f"{prefix}ap")
    if found.group(f"{prefix}h") is None:
        return ({"정오": time(12, 0)}.get(word), 0) if word != "자정" else (time(23, 59), 0)
    hour = int(found.group(f"{prefix}h"))
    minute = int(found.group(f"{prefix}mi") or found.group(f"{prefix}mk") or 0)
    if word in ("오후", "저녁", "밤") and hour < 12:
        hour += 12
    if word == "오전" and hour == 12:
        hour = 0
    if hour == 24:
        return time(23, 59), 0
    return time(hour, minute), 0


def _year(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return int(digits) if len(digits) == 4 else 2000 + int(digits)


def find_moments(text: str, posted: date) -> list[Moment]:
    """글에 나온 날짜를 순서대로 찾는다. 연도가 없으면 앞 날짜나 게시일로 정한다."""
    moments: list[Moment] = []
    for found in _POINT.finditer(text):
        # '3.0', '1/2'처럼 날짜인지 알 수 없는 숫자는 버린다.
        sure = found["ay"] or found["aw"] or found["au"] or "월" in found.group(0) or found["ah"]
        if not sure and not re.match(r"\s*까지", text[found.end() :]):
            continue
        stated = _year(found["ay"])
        month, day_number = int(found["am"]), int(found["ad"])
        year = stated or _guess_year(month, day_number, posted, moments[-1] if moments else None, text, found.start())
        try:
            day = date(year, month, day_number)
        except ValueError:
            continue
        clock, shift = _clock(found)
        weekday = found["aw"]
        moments.append(
            Moment(
                day=day + timedelta(days=shift),
                clock=clock,
                weekday_ok=weekday is None or WEEKDAYS[day.weekday()] == weekday,
                year_stated=stated is not None,
                text=found.group(0).strip(),
                start=found.start(),
                end=found.end(),
            )
        )
    return moments


def _guess_year(month: int, day: int, posted: date, before: Moment | None, text: str, position: int) -> int:
    if before and RANGE_MARK.match(text[before.end : position] + " ") and text[before.end : position].strip(" ~∼～-–부터") == "":
        year = before.day.year
        return year + 1 if (month, day) < (before.day.month, before.day.day) else year
    options = []
    for year in (posted.year - 1, posted.year, posted.year + 1):
        try:
            options.append(date(year, month, day))
        except ValueError:
            continue
    if not options:
        return posted.year
    # 공지는 대개 앞으로의 일을 알리므로 지난 날짜보다 다가올 날짜를 고른다.
    return min(options, key=lambda d: (d - posted).days if d >= posted - timedelta(days=60) else 10_000).year


@dataclass
class Window:
    opens: Moment | None
    closes: Moment | None
    text: str


def find_window(text: str, posted: date) -> Window | None:
    """'시작 ~ 끝' 또는 '~ 끝까지'를 찾는다. 날짜 하나만 있고 뜻이 불분명하면 None."""
    moments = find_moments(text, posted)
    if not moments:
        return None
    first = moments[0]
    if len(moments) > 1:
        between = text[first.end : moments[1].start]
        if re.fullmatch(r"[\s,]*(?:부터)?\s*[~∼～\-–]\s*", between):
            return Window(first, moments[1], text[first.start : moments[1].end])
        if re.fullmatch(r"\s*부터\s*", between):
            return Window(first, moments[1], text[first.start : moments[1].end])
    tail = text[first.end :]
    day_only = re.match(r"\s*[~∼～\-–]" + _DAY_ONLY.pattern, tail)
    if day_only:
        try:
            day = first.day.replace(day=int(day_only["d"]))
        except ValueError:
            return None
        weekday = day_only["zw"]
        last = Moment(day, None, weekday is None or WEEKDAYS[day.weekday()] == weekday, first.year_stated, day_only.group(0).strip(), first.end, first.end + day_only.end())
        return Window(first, last, text[first.start : last.end])
    if re.search(r"[~∼～]\s*$", text[: first.start]) or re.match(r"\s*[(（]?\s*(?:까지|限|마감)", tail):
        return Window(None, first, text[max(first.start - 2, 0) : first.end])
    if re.match(r"\s*(?:부터|[~∼～])", tail):
        return Window(first, None, text[first.start : first.end])
    return None


def find_clock_range(text: str) -> tuple[time, time] | None:
    found = _CLOCK.search(text)
    if found:
        start, end = (int(found["h1"]), int(found["m1"])), (int(found["h2"]), int(found["m2"]))
        if start < end and end[0] < 24:
            return time(*start), time(*end)
        return None
    # 교시는 1교시 09:00부터 한 시간 단위다.
    period = _PERIOD.search(text)
    if period:
        numbers = [int(n) for n in re.findall(r"\d+", period["list"])]
        if all(1 <= n <= 13 for n in numbers):
            return time(8 + min(numbers)), time(9 + max(numbers))
    return None


def weekly_days(text: str) -> list[int]:
    """'매주 화,목'에서 요일 번호를 꺼낸다."""
    found = re.search(r"매주\s*((?:[월화수목금토일](?:요일)?\s*[,·ㆍ/및와~\-]*\s*)+)", text)
    if not found:
        return []
    return sorted({WEEKDAYS.index(c) for c in re.sub(r"요일", "", found.group(1)) if c in WEEKDAYS})


def days_between(first: date, last: date, weekdays: list[int] | None = None) -> list[date]:
    if last < first or (last - first).days > 366:
        return []
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return [d for d in days if weekdays is None or d.weekday() in weekdays]
