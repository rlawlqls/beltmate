"""한국어 공지에 적힌 날짜와 시각을 읽는다. 요일이 틀리면 표시한다."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta

WEEKDAYS = "월화수목금토일"
WAVE = r"[~∼～〜\-–—]"
_WEEK = r"(?:\s*[(（]\s*(?P<{0}w>[월화수목금토일])(?:요일)?\s*(?:,[^)）]*)?[)）]|\s*(?P<{0}v>[월화수목금토일])요일)"
# 월 앞에 숫자나 점이 붙어 있으면 버전, 전화번호, 점수다. 연도가 붙어 있을 때는 연도 앞을 본다.
# '3.20.(금)/3.27.(금)', '7.24.(금)-8.28.(금)'의 이음표는 괜찮다.
_ALONE = r"(?:(?<=[)）\s][/\-])|(?<![\d.:/\-A-Za-z]))"
_YEAR = rf"(?:{_ALONE}(?P<{{0}}y>20\d\d|['’‘`]\s?\d\d|2\d(?=\s*\.\s*\d{{1,2}}\s*\.\s*\d))\s*[.년/-]\s*|{_ALONE})"
_DATE = _YEAR + r"(?P<{0}m>1[0-2]|0?[1-9])\s*(?:[./-]|월)\s*(?P<{0}d>3[01]|[12]\d|0?[1-9])(?![\d:])\s*(?P<{0}u>일|\.(?!\d))?" + _WEEK + "?"
_TIME = r"\s*,?\s*(?P<{0}ap>오전|오후|아침|낮|밤|저녁|정오|자정|[AP]M)?\s*(?:(?P<{0}h>2[0-4]|1\d|0?\d)\s*(?::\s*(?P<{0}mi>[0-5]\d)|시(?!간)(?:\s*(?P<{0}mk>[0-5]?\d)\s*분|\s*(?P<{0}hf>반))?)(?:\s*(?P<{0}pm>[AP]M))?)?"


def _named(pattern: str, prefix: str) -> str:
    return pattern.replace("{0}", prefix)


_POINT = re.compile(_named(_DATE + _TIME, "a"))
# '17.(화), 18.(수)', '5일(화) ~ 7일(목)'처럼 월을 되풀이하지 않고 이어 적은 날.
_NEXT_DAY = re.compile(
    rf"\s*(?:부터)?\s*(?P<sep>{WAVE}|[,·ㆍ/]|및)\s*(?P<ad>3[01]|[12]\d|0?[1-9])\s*"
    + _named(rf"(?:(?:일(?!\s*(?:간|차|이내|동안|정도|전|후))|\.)?{_WEEK}|일(?![가-힣]|\s*(?:간|차|이내|동안|정도|전|후))|일(?=\s*까지))" + _TIME, "a")
)
# '14~17시'처럼 앞 시각에 단위가 없을 때는 뒤에 '시'가 있어야 한다.
_CLOCKS = re.compile(
    rf"(?<![\d.:/])(?:(?P<half>오전|오후)?\s*(?P<bare>\d{{1,2}})(?=\s*{WAVE}\s*\d{{1,2}}\s*시(?!간))|{_named(_TIME, 'a')})\s*(?:부터)?\s*{WAVE}{_named(_TIME, 'b')}"
)
_PERIOD = re.compile(rf"(?P<list>\d{{1,2}}(?:\s*(?:,|{WAVE})\s*\d{{1,2}})*)\s*교시")
_MONTH = r"(?:(?P<{0}y>20\d\d|['’‘`]\s?\d\d)\s*[.년]\s*)?(?<!\d)(?P<{0}m>1[0-2]|0?[1-9])\s*(?:월|\.(?!\s*\d))"
_MONTHS = re.compile(_named(_MONTH, "a") + rf"\s*(?:부터)?\s*{WAVE}\s*" + _named(_MONTH, "b"))
RANGE_MARK = re.compile(rf"^\s*(?:부터)?\s*{WAVE}\s*")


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


def _clock(found: re.Match, prefix: str = "a") -> time | None:
    word = found[f"{prefix}pm"] or found[f"{prefix}ap"]
    if found[f"{prefix}h"] is None:
        return {"정오": time(12, 0), "자정": time(23, 59)}.get(word)
    minute = 30 if found[f"{prefix}hf"] else int(found[f"{prefix}mi"] or found[f"{prefix}mk"] or 0)
    return _time(found[f"{prefix}h"], minute, word)


def _time(digits: str, minute: int, word: str | None) -> time:
    hour = int(digits)
    if word in ("오후", "저녁", "밤", "PM") and hour < 12 or word == "낮" and hour < 6:
        hour += 12
    elif word in ("오전", "AM") and hour == 12:
        hour = 0
    elif word == "밤" and hour == 12:
        hour = 24
    elif word is None and 1 <= hour <= 6 and len(digits) == 1:
        hour += 12  # '3시', '4:30'은 새벽이 아니라 오후다.
    return time(23, 59) if hour == 24 else time(hour, minute)


def _year(text: str | None) -> int | None:
    if not text:
        return None
    digits = re.sub(r"\D", "", text)
    return int(digits) if len(digits) == 4 else 2000 + int(digits)


def find_moments(text: str, posted: date) -> list[Moment]:
    """글에 나온 날짜를 순서대로 찾는다. 연도가 없으면 앞 날짜나 게시일로 정한다."""
    moments: list[Moment] = []
    position = 0
    while found := _POINT.search(text, position):
        position = _end(found)
        if not _is_date(found, position, text):
            continue
        stated, weekday = _year(found["ay"]), found["aw"] or found["av"]
        month, number = int(found["am"]), int(found["ad"])
        year = stated or _guess_year(month, number, weekday, posted, moments[-1] if moments else None, text, found.start())
        if found["ay"] and len(found["ay"]) == 2 and abs(year - posted.year) > 1:
            continue
        try:
            day = date(year, month, number)
        except ValueError:
            continue
        moments.append(_moment(day, weekday, stated is not None, found))
        while found := _NEXT_DAY.match(text, position):
            before = moments[-1]
            month = before.day.month + (int(found["ad"]) < before.day.day)
            try:
                day = date(before.day.year + month // 13, (month - 1) % 12 + 1, int(found["ad"]))
            except ValueError:
                break
            moments.append(_moment(day, found["aw"] or found["av"], before.year_stated, found, found.start("ad")))
            position = _end(found)
    return moments


def _end(found: re.Match) -> int:
    return found.start() + len(found.group(0).rstrip(" ,\t\n"))


def _is_date(found: re.Match, end: int, text: str) -> bool:
    """'3.0', '1/2'처럼 날짜인지 알 수 없는 숫자는 버린다."""
    if any(found[f"a{key}"] for key in "ywvuh") or "월" in found.group(0):
        return True
    before, after = text[: found.start()], text[end:]
    # '(~11/17)'은 괄호 전체가 기한이다.
    return bool(re.match(r"\s*까지", after) or re.search(r"[(\[（]\s*[~∼～\-]\s*$", before) and re.match(r"\s*[,)\]）]", after))


def _moment(day: date, weekday: str | None, year_stated: bool, found: re.Match, start: int | None = None) -> Moment:
    start = found.start() if start is None else start
    return Moment(
        day=day, clock=_clock(found), weekday_ok=weekday is None or WEEKDAYS[day.weekday()] == weekday,
        year_stated=year_stated, text=found.string[start : _end(found)], start=start, end=_end(found),
    )


def _guess_year(month: int, day: int, weekday: str | None, posted: date, before: Moment | None, text: str, position: int) -> int:
    if before and RANGE_MARK.match(text[before.end : position] + " ") and text[before.end : position].strip(" ~∼～〜-–—부터") == "":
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
    best = min(options, key=lambda d: (d - posted).days if d >= posted - timedelta(days=60) else 10_000)
    # 차수별 표에는 몇 달 전에 끝난 차수도 있다. 너무 먼 날은 요일이 맞는 지난 날로 본다.
    if weekday and (best - posted).days > 180 and WEEKDAYS[best.weekday()] != weekday:
        past = [d for d in options if d < posted and (posted - d).days < 300 and WEEKDAYS[d.weekday()] == weekday]
        best = past[-1] if past else best
    return best.year


@dataclass
class Window:
    opens: Moment | None
    closes: Moment | None
    text: str


def find_window(text: str, posted: date) -> Window | None:
    """'시작 ~ 끝' 또는 '~ 끝까지'를 찾는다. 날짜 하나만 있고 뜻이 불분명하면 None."""
    moments = find_moments(text, posted)
    return _window_at(text, moments, 0) if moments else None


def find_windows(text: str, posted: date) -> list[Window]:
    """글에 나온 기간과 기한을 모두 찾는다."""
    moments, found, index = find_moments(text, posted), [], 0
    while index < len(moments):
        window = _window_at(text, moments, index)
        found += [window] if window else []
        index += 2 if window and window.opens and window.closes else 1
    return found


def _window_at(text: str, moments: list[Moment], index: int) -> Window | None:
    first = moments[index]
    if index + 1 < len(moments):
        last = moments[index + 1]
        between = text[first.end : last.start]
        # '9. 8.(화) 10:00 - 9.16.(수) 17:00'처럼 두 쪽에 시각이 있으면 빼기표도 기간이다.
        dash = first.clock and last.clock and last.day > first.day and re.fullmatch(r"\s*[-–]\s*", between)
        if dash or re.fullmatch(rf"[\s,]*(?:부터\s*{WAVE}?|{WAVE})\s*", between):
            for clock in find_clocks(text) if first.clock is None else ():
                if last.start <= clock.at < last.end and clock.end:  # '11. 19. ~ 11. 20., 09:00 ~ 18:00'
                    return Window(replace(first, clock=clock.start), replace(last, clock=clock.end), text[first.start : clock.until])
            return Window(first, last, text[first.start : last.end])
    tail = text[first.end :]
    if re.search(r"[~∼～〜]\s*$|[(\[（]\s*-\s*$", text[: first.start]) or re.match(r"(?:\s*시)?\s*[)\]）]?\s*(?:까지|限|(?:신청|접수|모집)?\s*마감)", tail):
        return Window(None, first, text[max(first.start - 2, 0) : first.end])
    if re.match(r"\s*(?:부터|[~∼～〜])", tail):
        return Window(first, None, text[first.start : first.end])
    return None


def find_months(text: str, posted: date) -> tuple[date, date] | None:
    """'2026년 7월 ~ 2027년 2월'의 첫날과 마지막 날."""
    found = _MONTHS.search(text)
    if not found:
        return None
    year = _year(found["ay"]) or posted.year
    first = date(year, int(found["am"]), 1)
    end = _year(found["by"]) or year + (int(found["bm"]) < first.month)
    after = date(end + int(found["bm"]) // 12, int(found["bm"]) % 12 + 1, 1)
    return (first, after - timedelta(days=1)) if first < after else None


@dataclass
class Clocks:
    start: time
    end: time
    at: int
    until: int


def find_clocks(text: str) -> list[Clocks]:
    """'14:00~16:00', '14~17시', '오후 12시 ~ 1시 50분' 같은 시간대를 모두 찾는다."""
    found = []
    for match in _CLOCKS.finditer(text):
        if match["bh"] is None or not match["bare"] and match["ah"] is None or int(match["bare"] or 0) > 23:
            continue
        start, end = _time(match["bare"], 0, match["half"]) if match["bare"] else _clock(match), _clock(match, "b")
        # '오후 6시~8시'의 뒤 시각도 오후다.
        if (match["half"] or match["aap"]) in ("오후", "저녁") and not match["bap"] and end <= start and end.hour < 12:
            end = end.replace(hour=end.hour + 12)
        if start < end:
            found.append(Clocks(start, end, match.start(), _end(match)))
    # 교시는 1교시 09:00부터 한 시간 단위다. 시각도 함께 적혀 있으면 시각을 쓴다.
    for match in _PERIOD.finditer(text) if not found else ():
        numbers = [int(n) for n in re.findall(r"\d+", match["list"])]
        if all(1 <= n <= 13 for n in numbers):
            found.append(Clocks(time(8 + min(numbers)), time(9 + max(numbers)), match.start(), match.end()))
    return found


def find_clock_range(text: str) -> tuple[time, time] | None:
    clocks = find_clocks(text)
    return (clocks[0].start, clocks[0].end) if clocks else None


def weekly_days(text: str) -> list[int]:
    """'매주 화,목'에서 요일 번호를 꺼낸다."""
    found = re.search(r"매주\s*((?:[월화수목금토일](?:요일)?\s*[,·ㆍ/및와~\-]*\s*)+)", text)
    if not found:
        return []
    names = re.sub(r"요일|\s", "", found.group(1))
    days = {WEEKDAYS.index(c) for c in names if c in WEEKDAYS}
    for first, last in re.findall(r"([월화수목금토일])[~\-]([월화수목금토일])", names):
        days.update(range(WEEKDAYS.index(first), WEEKDAYS.index(last) + 1))
    return sorted(days)


def days_between(first: date, last: date, weekdays: list[int] | None = None) -> list[date]:
    if last < first or (last - first).days > 366:
        return []
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return [d for d in days if weekdays is None or d.weekday() in weekdays]
