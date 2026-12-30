"""② 공지에서 신청 정보를 뽑고 검증한다 (M2).

AI 모델이 있으면 모델이 읽고, 없으면 규칙으로 읽는다. 어느 쪽이든
날짜와 점수는 원문 근거에서 코드가 다시 계산하며, 맞지 않으면 `check`로 둔다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from datetime import date, datetime, time
from urllib.parse import urlsplit

from . import kdate
from .contracts import Eligibility, Extracted, Model, Notice, Offering, OfferingKind, RequiredDocument, Session
from .llm import DraftOffering, ModelError, NoticeModel
from .rules import _load, activities, activity_points
from .sources import Bundle, Loader, Source, collect


_SUBJECT = r"(?:개최|운영|모집|행사|프로그램|특강|강좌|강의|과정|교육|캠프|교과목|과목|워크숍|상담|대회|공모전|설명회|탐방)"
# '수강 취소 불가', '합격이 취소될 수 있음', '취소 시'처럼 활동 자체의 취소가 아닌 말이 훨씬 많다.
_NOT_CANCEL = re.compile(r"(?:수강|신청|등록|합격|선발|예약|지원)\s*(?:을|를|이|가)?\s*취소|경우|취소\s*(?:시|기간|불가|될\s*수)|폐강\s*(?:시|기준|될\s*수)")
_TITLE_CANCEL = re.compile(r"(?:취소|폐강)\s*(?:안내|공지|알림|됨|[\])】]|$)")
_BODY_CANCEL = re.compile(_SUBJECT + r"[^.\n]{0,30}?(?:취소|폐강)\s*(?:되었|됐|됨|하게\s*되|합니다|하였|했)")
_POSTPONED = re.compile(_SUBJECT + r"[^.\n]{0,30}?연기\s*(?:되었|됐|됨|하게\s*되|합니다|하였|했)")


def cancellation(title: str, text: str) -> str:
    """활동 자체를 취소한다는 문장. 없으면 빈 문자열."""
    if _TITLE_CANCEL.search(title) and not _NOT_CANCEL.search(title):
        return title
    return next((line for line in text.splitlines() if _BODY_CANCEL.search(line) and not _NOT_CANCEL.search(line)), "")


class Extraction(Model):
    notice_id: str
    kind: OfferingKind
    offerings: list[Offering] = []
    problems: list[str] = []
    cancelled: str = ""  # 활동을 취소한다는 문장


def extract(
    notice: Notice, load: Loader | None = None, model: NoticeModel | None = None, problems: Sequence[str] = ()
) -> Extraction:
    """problems에는 이미 읽어 본 자료에서 생긴 문제를 넣는다."""
    bundle = collect(notice, load, model)
    bundle.problems = [*problems, *bundle.problems]
    kind = _kind(notice, bundle)
    problems = list(bundle.problems)
    offerings = [_finish(o, notice, bundle, kind) for o in _by_rules(notice, bundle, kind)]
    if model is not None and kind in ("program", "survey"):
        try:
            draft = model.extract(notice.title, notice.department, notice.posted_at, bundle.text)
        except ModelError as error:
            problems.append(f"{error} 규칙으로 읽은 결과입니다.")
        else:
            kind = draft.kind
            rule_based = offerings[0] if len(offerings) == 1 and len(draft.offerings) == 1 else None
            offerings = [
                _finish(_from_draft(d, notice, bundle, rule_based), notice, bundle, kind) for d in draft.offerings
            ]
    if kind in ("info", "result"):
        offerings = []
    cancelled = cancellation(notice.title, "\n".join(s.text for s in bundle.sources if s.kind != "title"))
    _mark_cancelled(offerings, cancelled, whole=cancelled == notice.title)
    # 과목이 하나면 이름을 쓰지 않는다. AI 모델이 이름을 조금 다르게 붙여도 재공지와 묶인다.
    parts = [re.sub(r"[(（][^)）]*[)）]", "", o.name) if len(offerings) > 1 else "" for o in offerings]
    if len(set(parts)) != len(parts):
        parts = [o.name for o in offerings]
    for number, (offering, part) in enumerate(zip(offerings, parts), 1):
        offering.offering_id = f"{notice.notice_id}-{number}"
        offering.program_key = program_key(notice, part)
        offering.posted_at = notice.posted_at
        offering.unread = bool(problems)
        if problems:
            more = f" 외 {len(problems) - 1}건" if len(problems) > 1 else ""
            offering.to_confirm.append(f"읽지 못한 자료가 있습니다: {problems[0]}{more}")
    return Extraction(notice_id=notice.notice_id, kind=kind, offerings=offerings, problems=problems, cancelled=cancelled)


def _mark_cancelled(offerings: list[Offering], quote: str, whole: bool) -> None:
    if not quote:
        return
    core = lambda o: squash(re.sub(r"[(（][^)）]*[)）]", "", o.name))
    named = [o for o in offerings if core(o) and core(o) in squash(quote)]
    if len(offerings) > 1 and not named and not whole:
        for offering in offerings:
            offering.to_confirm.append(f"취소 안내가 있습니다. 어느 활동인지 확인해 주세요: {quote[:60]}")
        return
    for offering in named or offerings:
        offering.cancelled = True


# --- 공통 -----------------------------------------------------------------


def _spaced(words: str) -> str:
    """'신청|접수' → 글자 사이가 벌어진 '신 청'도 찾는 정규식."""
    return "|".join(r"\s*".join(word) for word in words.split("|"))


_APPLY = re.compile(rf"(?:{_spaced('신청|접수|모집|공모|응모|조사|설문')})\s*(?:{_spaced('기간|기한|마감|일정|일시')})")
_HELD = re.compile(
    rf"(?:{_spaced('교육|수강|운영|행사|진행|캠프|특강|활동|프로그램|상담|강의|시험|대회|개최')})?\s*(?:{_spaced('일시|기간|일정|날짜')})"
)
_NOT_HELD = re.compile(r"신\s*청|접\s*수|모\s*집|공\s*모|조\s*사|응\s*모|설\s*문|발\s*표|제\s*출|심\s*사|지\s*급|취\s*소|문\s*의|변\s*경|게\s*시|방학")
_WHO = re.compile(rf"(?:{_spaced('모집|수강|지원|참가|참여|신청|교육|공모')})?\s*(?:{_spaced('대상|자격')})")
_HOW = re.compile(rf"(?:{_spaced('신청|접수|참여|응모|지원|제출')})\s*(?:및\s*\S+\s*)?(?:{_spaced('방법|처')})")
_URL = re.compile(r"https?://[^\s<>()\[\]\"']+")
_BULLET = re.compile(r"^\s*(?:[●○◎◆◇■□▶▷※★☆❍ㅇ❏]|\d{1,2}[.)]\s|[가-하]\.\s|붙임|문의|<)")
_POINT_WORD = re.compile(r"큰\s*사람|포인트|(?<![A-Za-z])belt(?![A-Za-z])", re.I)
_POINT = re.compile(r"(?<![\d.,])(\d{1,3})\s*(?:점|포인트|points?\b|p\b)", re.I)
# '글자 크기 11포인트', '쿠폰 10포인트'처럼 큰사람포인트가 아닌 말을 거른다.
_GIVES = re.compile(r"큰\s*사람|belt|(?:부여|지급|적립|인정|획득)", re.I)
_NOT_OURS = re.compile(r"크기|글자|글꼴|폰트|미만|사용\s*(?:불가|가능)|쿠폰|마일리지")
_PRIZE = re.compile(r"입상|수상|대상\s*\d|당선|우수작|최우수")
_BELTS = re.compile(r"WHITE|YELLOW|BLUE|RED|ORANGE")


def _kind(notice: Notice, bundle: Bundle) -> OfferingKind:
    title = notice.title
    if re.search(r"(결과|합격자|선정자|당첨자|수상자).{0,8}(발표|안내|공고|공지)|결과\s*$", title):
        return "result"
    if re.search(r"조사|설문|강의\s*평가", title):
        return "survey"
    if re.search(r"포인트\s*마감", title):
        return "info"
    text = bundle.text
    asks = re.search(r"모집|신청|참가|참여|접수|공모", title)
    if _POINT_WORD.search(text) or (asks and _APPLY.search(text)) or (asks and _BELTS.search(title)):
        return "program"
    # 읽지 못한 포스터가 있으면 '안내'로 단정하지 않는다.
    return "program" if asks and bundle.problems else "info"


def _after(line: str, label: re.Match) -> str:
    rest = re.sub(r"^\s*[(（][^)）]*[)）]", "", line[label.end() :]) if ":" in line or "：" in line else line[label.end() :]
    return re.sub(r"^\s*[:：)）|\-]+\s*", "", rest).strip()


def _labelled(text: str, label: re.Pattern, reject: re.Pattern | None = None, limit: int = 24) -> list[str]:
    """'신청기간 : …'처럼 이름이 앞에 붙은 줄의 내용. 이름만 있는 줄이면 다음 줄을 이어 읽는다."""
    lines, found = text.splitlines(), []
    for index, line in enumerate(lines):
        match = label.search(line)
        if not match or match.start() > limit:
            continue
        if reject and reject.search(line[: match.end()]):
            continue
        # '기간은', '일정이 변경될' 같은 문장 속 단어는 이름이 아니다.
        if re.match(r"[가-힣]", line[match.end() : match.end() + 1]):
            continue
        value = _after(line, match)
        if len(value) < 4:
            value = " ".join([value, *lines[index + 1 : index + 3]]).strip()
        found.append(value)
    return found


# --- 규칙으로 읽기 ---------------------------------------------------------


def _is_form(source: Source) -> bool:
    """학생이 채울 빈 양식에는 신청 정보가 없다."""
    return source.kind == "attachment" and bool(re.search(r"신청서|동의서|양식|서식|예시", source.name))


def _held_dates(text: str, posted: date) -> list[str]:
    found = []
    for value in _labelled(text, _HELD, _NOT_HELD):
        moments = kdate.find_moments(value, posted)
        # '추진 일정' 표의 '계획 수립', '심사' 같은 줄은 학생이 참여하는 날이 아니다.
        if moments and not re.search(r"수립|심사|발표|선정|제출|접수|신청", value[: moments[0].start]):
            found.append(value)
    return found


def _by_rules(notice: Notice, bundle: Bundle, kind: OfferingKind) -> list[Offering]:
    sources = [s for s in bundle.sources if not _is_form(s)]
    base = Offering(
        offering_id="", notice_id=notice.notice_id, program_key="", name=clean_title(notice.title), kind=kind,
    )
    opens, closes = _window(sources, notice.posted_at)
    base.apply_open_at, base.apply_close_at = opens, closes
    base.claimed_points = _points(sources)
    base.eligibility = _eligibility(sources)
    base.apply_method, base.apply_url = _method(sources)
    base.capacity = _capacity(sources)
    base.first_come = "선착순" in bundle.text
    for source in sources[1:]:
        blocks = _course_blocks(source.text)
        if blocks:
            return [_course(base, name, block, notice.posted_at) for name, block in blocks]
    for source in sources[1:]:
        lines = _held_dates(source.text, notice.posted_at)
        if lines:
            _set_sessions(base, " / ".join(dict.fromkeys(lines)), lines, notice.posted_at)
            break
    return [base]


def _window(sources: list[Source], posted: date) -> tuple[Extracted[datetime], Extracted[datetime]]:
    found: list[tuple[kdate.Window, Source]] = []
    for source in sources:
        values = [source.text] if source.kind == "title" else _labelled(source.text, _APPLY)
        for value in values:
            window = kdate.find_window(value, posted)
            if window and (window.closes or source.kind != "title"):
                found.append((window, source))
    opens, closes = Extracted[datetime](), Extracted[datetime]()
    endings = [(w.closes, w, s) for w, s in found if w.closes]
    if endings:
        closes = _pick(endings, posted, end=True)
        days = {moment.day for moment, _, _ in endings}
        if len(days) > 1:
            listed = ", ".join(sorted(f"{d.month}/{d.day}" for d in days))
            closes.state, closes.note = "check", f"마감일이 여러 개로 적혀 있습니다({listed})."
    starts = [(w.opens, w, s) for w, s in found if w.opens]
    if starts:
        opens = _pick(starts, posted, end=False)
        if len({moment.day for moment, _, _ in starts}) > 1:
            opens.state, opens.note = "check", "신청 시작일이 여러 개로 적혀 있습니다."
    if opens.value and closes.value and opens.value >= closes.value:
        closes.state, closes.note = "check", "신청 시작이 마감보다 늦게 적혀 있습니다."
    return opens, closes


def _pick(items, posted: date, end: bool) -> Extracted[datetime]:
    """같은 날이면 시각까지 적힌 쪽을 쓴다."""
    first_day = items[0][0].day
    moment, window, source = next((i for i in items if i[0].day == first_day and i[0].clock), items[0])
    result = Extracted[datetime](
        value=moment.at_end_of_day if end else moment.at_start_of_day,
        quote=window.text.strip(), source=source.name,
        state="stated" if moment.year_stated and moment.clock else "inferred",
    )
    clocks = {i[0].clock for i in items if i[0].day == first_day and i[0].clock}
    if not all(i[0].weekday_ok for i in items):
        result.state, result.note = "check", "적힌 날짜와 요일이 맞지 않습니다."
    elif len(clocks) > 1:
        result.state, result.note = "check", "시각이 서로 다르게 적혀 있습니다."
    elif end and moment.day < posted:
        result.state, result.note = "check", "마감일이 게시일보다 빠릅니다."
    elif end and moment.clock is None:
        result.note = "마감 시각이 적혀 있지 않아 그날 끝으로 봤습니다."
    return result


def _point_clauses(text: str) -> list[tuple[str, float]]:
    """참여나 이수로 받는 점수만 찾는다. 입상 점수는 뺀다."""
    found = []
    for line in text.splitlines():
        labelled = any(re.search(pattern, line) for pattern, _ in _load("aliases.json")["label_rules"])
        if not _POINT_WORD.search(line) or _NOT_OURS.search(line) or not (_GIVES.search(line) or labelled):
            continue
        # 여러 대학이 함께 하는 행사에서 다른 대학의 점수는 뺀다.
        if re.search(r"[(（][^)）]*대(?:학교)?[)）]", line) and "전북대" not in line:
            continue
        for clause in re.split(r"[,，;/]|(?<=부여)\s", line):
            if _PRIZE.search(clause):
                continue
            for match in _POINT.finditer(clause):
                near = _POINT_WORD.search(clause) or "포인트" in match.group(0)
                if near and 1 <= int(match.group(1)) <= 90:
                    found.append((clause.strip(), float(match.group(1))))
    return found


def _points(sources: list[Source]) -> Extracted[float]:
    found = [(clause, value, s) for s in sources for clause, value in _point_clauses(s.text)]
    if not found:
        return Extracted[float]()
    clause, value, source = found[0]
    result = Extracted[float](value=value, quote=clause, source=source.name, state="stated")
    values = sorted({v for _, v, _ in found})
    if len(values) > 1:
        result.state = "check"
        result.note = f"점수가 여러 개로 적혀 있습니다({', '.join(f'{v:g}' for v in values)}점)."
    elif "최대" in clause:
        result.state, result.note = "check", f"최대 {value:g}점이며 받을 점수는 달라질 수 있습니다."
    else:
        line = next((x for x in source.text.splitlines() if clause in x), "")
        others = {float(m.group(1)) for c in line.split(",") if not _PRIZE.search(c) for m in _POINT.finditer(c)} - {value}
        if others:
            result.note = f"참여 방식에 따라 점수가 다릅니다: {line[:80]}"
    return result


def _eligibility(sources: list[Source]) -> Eligibility:
    for source in sources[1:]:
        lines = [v for v in _labelled(source.text, _WHO) if re.search(r"학생|재학|휴학|학부생|대학원생|학년(?!도)|누구나|구성원|사용자|등록\s*학기|수강자", v)]
        # 표 머리글 때문에 이름 바로 옆에 없을 때는 학년이 적힌 줄을 찾는다.
        lines = lines or [
            line for line in source.text.splitlines()
            if len(line) < 60 and re.search(r"[1-4]\s*학년\s*(?:학부생|재학생|이상|대상|$)", line)
        ]
        if lines:
            quote = lines[0]
            # 표에서는 '3, 4학년' 다음 줄에 '(등록학기 5학기 이상)'이 이어진다.
            index = source.text.find(quote)
            following = source.text[index + len(quote) :].strip().splitlines()[:1] if index >= 0 else []
            if following and re.match(r"^[(（]", following[0]):
                quote = f"{quote} {following[0]}"
            return parse_eligibility(quote)
    return Eligibility()


def parse_eligibility(text: str) -> Eligibility:
    grades: set[int] = set()
    for match in re.finditer(r"([1-4](?:\s*(?:학년)?\s*[,·ㆍ/~∼～\-]\s*[1-4])*)\s*학년\s*(이상|부터)?", text):
        numbers = [int(n) for n in re.findall(r"[1-4]", match.group(1))]
        if match.group(2):
            grades.update(range(min(numbers), 5))
        elif re.search(r"[~∼～\-]", match.group(1)):
            grades.update(range(min(numbers), max(numbers) + 1))
        else:
            grades.update(numbers)
    semesters = re.search(r"(\d)\s*학기\s*이상", text)
    excludes = "제외" in text
    on_leave = "휴학" in text
    enrolled = bool(re.search(r"재\s*학\s*생", text)) and (excludes or not on_leave) or (on_leave and excludes)
    # 제외한다고 적힌 괄호 안의 말은 조건으로 읽지 않는다.
    rest = re.sub(r"[(（][^)）]*제외[^)）]*[)）]", "", text)
    special = re.search(r"학과|전공|단과대|대학원|외국인|유학생|장애|여학생|남학생|신입생|편입|졸업|미취업|학점|성적|이수자|수료자|수강자|사업단|선발|프로그램\s*참여", rest)
    return Eligibility(
        found=True, grades=sorted(grades),
        min_registered_semesters=int(semesters.group(1)) if semesters else None,
        enrollment="enrolled" if enrolled else None,
        exclude_extra_semester=bool(re.search(r"초과\s*학기", text) and excludes),
        exclude_graduating="졸업" in text and excludes,
        other=[text[:120]] if special else [], quote=text[:300],
    )


def _method(sources: list[Source]) -> tuple[str, str | None]:
    for source in sources[1:]:
        for value in _labelled(source.text, _HOW):
            index = source.text.find(value)
            near = source.text[max(index, 0) : max(index, 0) + len(value) + 200]
            url = _URL.search(near)
            return value[:200], url.group(0).rstrip(".,") if url else None
    return "", None


def _capacity(sources: list[Source]) -> int | None:
    for source in sources[1:]:
        for line in source.text.splitlines():
            if re.search(r"대\s*상|인\s*원|정\s*원|모\s*집", line[:30]) and "대기" not in line:
                found = re.search(r"(\d{1,4})\s*명", line)
                if found:
                    return int(found.group(1))
    return None


def _course_blocks(text: str) -> list[tuple[str, str]]:
    """'취업실전1, 취업실전2'처럼 번호만 다른 이름이 줄마다 나오면 과목별로 나눈다."""
    lines = text.splitlines()
    heads = [(i, m["stem"].strip(), int(m["n"])) for i, line in enumerate(lines)
             if (m := re.fullmatch(r"\W*(?P<stem>[가-힣A-Za-z /]{2,20}?)\s*(?P<n>\d{1,2})(?:차|기|반|회차)?\W*", line))]
    if len(heads) < 2 or len({s for _, s, _ in heads}) != 1 or [n for *_, n in heads] != sorted({n for *_, n in heads}):
        return []
    blocks = []
    for (start, *_), end in zip(heads, [h[0] for h in heads[1:]] + [len(lines)]):
        stop = next((i for i in range(start + 1, end) if _BULLET.match(lines[i])), end)
        blocks.append((lines[start].strip(" \t●○-·"), "\n".join(lines[start:stop])))
    return blocks if all(kdate.find_clock_range(block) for _, block in blocks) else []


def _course(base: Offering, name: str, block: str, posted: date) -> Offering:
    course = base.model_copy(deep=True)
    course.name = name
    seats = re.search(r"(\d{1,3})\s*명", block)
    course.capacity = int(seats.group(1)) if seats else None
    detail = re.search(r"^[(（]([^)）]{2,20})[)）]", "\n".join(block.splitlines()[1:]), re.M)
    if detail and not re.search(r"\d", detail.group(1)):
        course.name = f"{name}({detail.group(1)})"
    _set_sessions(course, " ".join(block.splitlines()), [" ".join(block.splitlines())], posted)
    return course


def _set_sessions(offering: Offering, quote: str, lines: list[str], posted: date) -> None:
    sessions, state, last = parse_sessions(lines, posted)
    offering.sessions, offering.sessions_state, offering.sessions_quote = sessions, state, quote[:300]
    offering.activity_end = last


def _colon_clock(line: str) -> str:
    """'14시~16시 30분'을 '14:00~16:30'으로 바꾼다. 오전·오후가 있으면 그대로 둔다."""
    if re.search(r"오전|오후|낮|밤|저녁|새벽", line):
        return line
    hour = r"(\d{1,2})\s*시(?!간)(?:\s*(\d{1,2})\s*분)?"
    say = lambda h, m: f"{h}:{int(m or 0):02d}"
    return re.sub(hour + r"\s*[~∼～\-–]\s*" + hour, lambda m: f"{say(m[1], m[2])}~{say(m[3], m[4])}", line)


def parse_sessions(lines: list[str], posted: date) -> tuple[list[Session], str, date | None]:
    """활동 날짜 목록과 확실한 정도, 마지막 날을 돌려준다."""
    sessions: list[Session] = []
    last: date | None = None
    state = "stated"
    for line in lines:
        line = _colon_clock(line)
        moments = kdate.find_moments(line, posted)
        if not moments:
            continue
        without_clock = re.sub(r"\d{1,2}\s*:\s*\d{2}\s*[~∼～\-–]\s*\d{1,2}\s*:\s*\d{2}", "", line)
        if not all(m.weekday_ok for m in moments):
            state = "check"
        clock = kdate.find_clock_range(line)
        # '1. 12.(화) 14:00~16:00'의 물결표는 기간이 아니라 시간이다.
        window = kdate.find_window(without_clock, posted)
        if window and window.opens and window.closes:
            first, end = window.opens.day, window.closes.day
            if first == end and window.opens.clock and window.closes.clock:
                clock = (window.opens.clock, window.closes.clock)
            weekly = kdate.weekly_days(line)
            count = re.search(r"총\s*(\d{1,2})\s*(?:일|회)", line)
            if weekly:
                days = kdate.days_between(first, end, weekly)
            elif (end - first).days <= 7:
                days = kdate.days_between(first, end)
                if (end - first).days > 2:
                    days = [d for d in days if d.weekday() < 5]
                    state = "inferred" if state == "stated" else state
            else:
                days = []
            if count and days and len(days) != int(count.group(1)):
                state = "check"
            elif count and days and state == "inferred":
                state = "stated"
            if not days:
                # 긴 기간만 있고 요일을 모르면 어느 날에 있는지 알 수 없다.
                state = "check"
            last = max(filter(None, [last, end]))
        elif window or re.search(r"[~∼～]|\d{4}\s*년\s*\d{1,2}\s*월\s*(?!\s*\d)", without_clock):
            # '~ 2월 28일까지'처럼 한쪽만 알면 언제 활동하는지 정할 수 없다.
            state, days = "check", []
            last = max(filter(None, [last, window.closes.day if window and window.closes else None]), default=None)
        else:
            days = [m.day for m in moments]
            last = max(filter(None, [last, *days]))
        start_end = clock or (next((m.clock for m in moments if m.clock), None), None)
        sessions += [Session(date=d, start=start_end[0], end=start_end[1]) for d in days]
    unique = {(s.date, s.start, s.end): s for s in sessions}
    return sorted(unique.values(), key=lambda s: (s.date, s.start or time(0))), state if lines else "missing", last


# --- AI 모델이 읽은 결과 검증 ----------------------------------------------


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _from_draft(draft: DraftOffering, notice: Notice, bundle: Bundle, rules: Offering | None) -> Offering:
    offering = Offering(
        offering_id="", notice_id=notice.notice_id, program_key="", name=draft.name.strip() or clean_title(notice.title),
        first_come=draft.first_come, capacity=draft.capacity, attendance_rule=draft.attendance_rule,
        apply_method=draft.apply_method[:200], extracted_by="llm",
    )
    whole = squash(bundle.text)

    def source_of(quote: str) -> str:
        return next((s.name for s in bundle.sources if quote and squash(quote) in squash(s.text)), "")

    for name, end in (("apply_open_at", False), ("apply_close_at", True)):
        value = _checked_date(getattr(draft, name), source_of, notice.posted_at, end)
        ours = getattr(rules, name) if rules else None
        if ours and value.confirmed and ours.value and ours.value != value.value:
            value.state, value.note = "check", "두 가지 방법으로 읽은 날짜가 서로 다릅니다."
        elif ours and value.value is None and ours.value:
            value = ours
        elif ours and value.confirmed and ours.state == "check":
            value.state, value.note = "check", ours.note
        setattr(offering, name, value)

    if draft.points.value is not None:
        numbers = [v for _, v in _point_clauses(draft.points.quote)] or [float(n) for n in re.findall(r"\d+", draft.points.quote)]
        try:
            claimed = float(re.sub(r"[^\d.]", "", draft.points.value))
        except ValueError:
            claimed = None
        ok = claimed is not None and claimed in numbers and source_of(draft.points.quote) and not _PRIZE.search(draft.points.quote)
        offering.claimed_points = Extracted[float](
            value=claimed, quote=draft.points.quote, source=source_of(draft.points.quote),
            state="stated" if ok else "check", note="" if ok else "점수의 근거를 원문에서 확인하지 못했습니다.",
        )

    if draft.eligibility_quote and squash(draft.eligibility_quote) in whole:
        ours = parse_eligibility(draft.eligibility_quote)
        same = (ours.grades, ours.min_registered_semesters) == (sorted(draft.grades), draft.min_registered_semesters)
        offering.eligibility = ours.model_copy(update={"other": list(dict.fromkeys(draft.other_conditions))})
        if not same:
            offering.eligibility.other.append(draft.eligibility_quote[:120])

    if draft.sessions_quote and squash(draft.sessions_quote) in whole:
        ours, state, last = parse_sessions([" ".join(draft.sessions_quote.splitlines())], notice.posted_at)
        theirs = [s for s in map(_draft_session, draft.sessions) if s]
        days = {s.date for s in theirs}
        offering.sessions, offering.sessions_quote = theirs or ours, draft.sessions_quote[:300]
        offering.sessions_state = state if not theirs or days == {s.date for s in ours} else "check"
        offering.activity_end = last or max(days, default=None)
    elif draft.sessions:
        offering.sessions = [s for s in map(_draft_session, draft.sessions) if s]
        offering.sessions_state = "check"

    if draft.apply_url and draft.apply_url in bundle.text:
        offering.apply_url = draft.apply_url
    offering.documents = [
        RequiredDocument(name=d.name, phase=d.phase) for d in draft.documents if squash(d.name) in whole
    ]
    return offering


def _draft_session(draft) -> Session | None:
    try:
        return Session(
            date=date.fromisoformat(draft.date),
            start=time.fromisoformat(draft.start) if draft.start else None,
            end=time.fromisoformat(draft.end) if draft.end else None,
        )
    except ValueError:
        return None


def _checked_date(draft, source_of, posted: date, end: bool) -> Extracted[datetime]:
    if draft.value is None:
        return Extracted[datetime]()
    result = Extracted[datetime](quote=draft.quote, source=source_of(draft.quote), state="check")
    try:
        result.value = datetime.fromisoformat(draft.value).replace(tzinfo=None)
    except ValueError:
        result.note = "날짜 형식을 읽지 못했습니다."
        return result
    if not result.source:
        result.note = "날짜의 근거를 원문에서 찾지 못했습니다."
        return result
    window = kdate.find_window(draft.quote, posted)
    moments = [m for m in ([window.closes if end else window.opens] if window else kdate.find_moments(draft.quote, posted)) if m]
    match = next((m for m in moments if (m.at_end_of_day if end else m.at_start_of_day) == result.value), None)
    if match is None:
        result.note = "원문에 적힌 날짜와 다릅니다."
    elif not match.weekday_ok:
        result.note = "적힌 날짜와 요일이 맞지 않습니다."
    elif end and match.day < posted:
        result.note = "마감일이 게시일보다 빠릅니다."
    else:
        result.state = "stated" if match.year_stated and match.clock else "inferred"
        if end and match.clock is None:
            result.note = "마감 시각이 적혀 있지 않아 그날 끝으로 봤습니다."
    return result


# --- 마무리: 활동 분류, 서류, 확인할 것 -------------------------------------


def _finish(offering: Offering, notice: Notice, bundle: Bundle, kind: OfferingKind) -> Offering:
    offering.kind = kind
    offering.organizer = notice.department
    offering.source_url = notice.url
    offering.closed = bool(re.match(r"\s*[(\[（]\s*(?:모집\s*|접수\s*)?마감\s*[)\]）]", notice.title))
    offering.belt_tags = sorted(set(_BELTS.findall(notice.title.upper()))) if re.search(r"belt|벨트|필수|선택", notice.title, re.I) else []
    offering.activity_code, offering.code_basis = classify(notice, offering)
    points = offering.claimed_points
    if points.value is None and offering.code_basis in ("stated", "rule"):
        fixed = activity_points(offering.activity_code)
        if fixed:
            offering.claimed_points = Extracted[float](value=fixed, state="inferred", source="매뉴얼", note="공지에 점수가 없어 매뉴얼 기준을 썼습니다.")
    if not offering.documents:
        offering.documents = _documents(notice, bundle)
    hours = re.search(r"총\s*(\d{1,3})\s*시간", bundle.text)
    if hours:
        offering.total_hours = float(hours.group(1))
    elif offering.sessions and all(s.start and s.end for s in offering.sessions):
        offering.total_hours = sum((s.end.hour * 60 + s.end.minute - s.start.hour * 60 - s.start.minute) / 60 for s in offering.sessions)
    if offering.attendance_rule == "unknown":
        offering.attendance_rule = _attendance(offering, bundle)
    offering.point_entry, offering.point_timing = _point_entry(offering, bundle)
    postponed = _POSTPONED.search(bundle.text)
    if postponed and offering.sessions:
        offering.sessions_state = "check"
    offering.warnings = _warnings(offering, bundle)
    offering.to_confirm = _to_confirm(offering, bundle)
    return offering


def classify(notice: Notice, offering: Offering) -> tuple[str, str]:
    rules = _load("aliases.json")
    stated = next((code for pattern, code in rules["label_rules"] if re.search(pattern, offering.claimed_points.quote)), None)
    title = f"{notice.title} {offering.name}"
    for rule in rules["title_rules"]:
        if not re.search(rule["title"], title):
            continue
        if "org" in rule and not re.search(rule["org"], f"{notice.department} {notice.title}"):
            continue
        # '진로프로그램'은 진로캠프도 포함하는 넓은 이름이라 제목이 더 정확하다.
        if stated and not (stated == "CAREER_PROGRAM" and rule["basis"] == "rule"):
            break
        return rule["code"], rule["basis"]
    return (stated, "stated") if stated else ("UNKNOWN", "none")


_DOCUMENT = re.compile(r"(?<![가-힣A-Za-z])(?:[가-힣A-Za-z]+[·ㆍ ]{0,2}){0,2}?[가-힣A-Za-z]*?(?:신청서|동의서|계획서|보고서|확인서|서약서|증명서|추천서|성적표|통장\s*사본)")


def _documents(notice: Notice, bundle: Bundle) -> list[RequiredDocument]:
    found: dict[str, RequiredDocument] = {}
    for source in bundle.sources:
        if source.kind not in ("body", "poster"):
            continue
        for line in source.text.splitlines():
            if not re.search(r"제출|작성|서류|붙임|첨부|양식|서식", line):
                continue
            for match in _DOCUMENT.finditer(line):
                name = re.sub(r"^(?:및|의|후|붙임|첨부|제출|서류|작성|또는|를|을|하여|시)?[\s,·ㆍ]+", "", match.group(0)).strip(" ,·ㆍ")
                if re.search(r"강의|수업|운영", name) or len(name) < 3:
                    continue
                after = re.search(r"종료|수료|이수\s*후|참여\s*후|시상|선정(?:된|자)|결과", line)
                found.setdefault(squash(name), RequiredDocument(name=name, phase="after_apply" if after else "at_apply"))
    for attachment in notice.attachments:
        stem = re.sub(r"\.[A-Za-z]+$", "", attachment.name)
        if re.search(r"신청서|동의서|서약서|지원서|양식|서식", stem) and not re.search(r"작성\s*예시|강의", stem):
            name = re.sub(r"^(?:붙임|첨부|서식)?\s*\d{0,2}[.)\]\s-]+(?=\D|20)|_", " ", stem).strip()
            if not any(squash(d.name) in squash(name) for d in found.values()):
                found.setdefault(squash(name), RequiredDocument(name=name))
    names = list(found)
    return [doc for key, doc in found.items() if not any(key != n and key in n for n in names)][:8]


def _attendance(offering: Offering, bundle: Bundle) -> str:
    if offering.activity_code in ("CONTEST_JOIN", "SURVEY"):
        return "none"
    if re.search(r"택\s*1|중\s*(?:하나|1개|택일)를?\s*선택|원하는\s*(?:날짜|회차|시간)", bundle.text):
        return "choose_one"
    if re.search(r"모든\s*(?:시간|회기|회차)|전\s*(?:과정|회차|일정)|100%\s*출석", bundle.text) or offering.activity_code == "JOB_COURSE":
        return "all"
    return "all" if len(offering.sessions) == 1 else "unknown"


def _point_entry(offering: Offering, bundle: Bundle) -> tuple[str, str]:
    lines = [line for line in bundle.text.splitlines() if _POINT_WORD.search(line)]
    joined = " ".join(lines)
    timing = re.search(r"\d{1,2}\s*월\s*(?:중|말|초)[^,()]{0,8}|[’'\d. ()월화수목금토일]{4,20}이후[^,()]{0,10}", joined)
    entry = activities().get(offering.activity_code, {}).get("entry", "unknown")
    if entry == "mixed":
        entry = "org" if re.search(r"취업진로|행복드림", offering.organizer) else "unknown"
    if re.search(r"일괄\s*(?:입력|부여|지급|등록)", joined):
        entry = "org"
    elif re.search(r"(?:개별|직접|본인이?)\s*(?:신청|입력)", joined):
        entry = "student"
    return entry, timing.group(0).strip(" (") if timing else ""


def _warnings(offering: Offering, bundle: Bundle) -> list[str]:
    text, found = bundle.text, []
    if offering.first_come:
        found.append("선착순이라 일찍 마감될 수 있습니다.")
    elif re.search(r"조기\s*마감", text):
        found.append("신청 인원에 따라 일찍 마감될 수 있습니다.")
    if re.search(r"취소가?\s*(?:불가|할\s*수\s*없)", text):
        found.append("신청한 뒤에는 취소할 수 없습니다.")
    if re.search(r"(?:무단|노쇼|불참|결석|참여하지\s*않).{0,30}(?:제한|불이익)", text):
        found.append("신청하고 참여하지 않으면 불이익이 있을 수 있습니다.")
    host = urlsplit(offering.apply_url).hostname if offering.apply_url else None
    if host and not (host == "jbnu.ac.kr" or host.endswith(".jbnu.ac.kr")):
        found.append(f"신청 주소가 학교 밖 사이트입니다({host}).")
    return found


def _to_confirm(offering: Offering, bundle: Bundle) -> list[str]:
    found = []
    closes = offering.apply_close_at
    if closes.value is None:
        found.append("신청 마감일을 찾지 못했습니다.")
    elif closes.note:
        found.append(closes.note if closes.state != "check" else f"신청 마감: {closes.note}")
    poster = next((s for s in bundle.sources if s.name == closes.source and s.kind == "poster"), None)
    if closes.confirmed and poster and not re.search(r"[(（]\s*[월화수목금토일]", closes.quote):
        found.append("마감일을 포스터 이미지에서 읽었습니다. 원문을 한 번 확인해 주세요.")
    if offering.apply_open_at.state == "check":
        found.append(f"신청 시작: {offering.apply_open_at.note}")
    if offering.claimed_points.note:
        found.append(offering.claimed_points.note)
    if offering.code_basis == "guess":
        found.append("어떤 활동으로 인정되는지 공지에 적혀 있지 않습니다.")
    elif offering.code_basis == "history":
        found.append("이전 승인 기록을 보고 활동 종류를 정했습니다.")
    if offering.sessions_state == "check":
        found.append("활동 날짜를 확정할 수 없습니다.")
    return found


# --- 이름 -----------------------------------------------------------------


def clean_title(title: str) -> str:
    name = re.sub(r"^\s*(?:\[[^\]]*\]|\([^)]*\)|【[^】]*】)\s*", "", title)
    name = re.sub(r"[(（](?![^)）]*\d\s*[차기회])[^()（）]*(?:포인트|까지|접수|신청|간식|제공|마감)[^()（）]*(?:\([^()]*\)[^()]*)?[)）]", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    tail = r"\s*(?:(?:참여자?|참가자?|참가\s*학생|수강생|교육생)\s*)?(?:추가\s*)?(?:모집|선발|참여|참가|신청|운영|개최|이수\s*방법)?\s*(?:재?안내|공고|공지|요청|모집)$"
    return re.sub(tail, "", name).strip(" -:·") or name


def program_key(notice: Notice, part: str) -> str:
    """재공지에서도 같은 값이 나오도록 '재안내', '추가모집' 같은 말을 뺀다."""
    stem = clean_title(notice.title)
    stem = re.sub(r"재\s*안내|재\s*공지|추가\s*(?:모집|신청|접수)|취소|폐강|연기|변경|정정|안내|모집|신청|참여자?|수강생|선발|연장|공고|알림|요청", "", stem)
    stem = re.sub(r"[^0-9A-Za-z가-힣]", "", stem)
    part = re.sub(r"[^0-9A-Za-z가-힣]", "", part)
    office = re.sub(r"\s", "", notice.department)
    return hashlib.sha256(f"{office}|{stem}|{part}".encode()).hexdigest()[:16]
