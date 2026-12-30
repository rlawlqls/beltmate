"""② 공지에서 신청 정보를 뽑고 검증한다 (M2).

AI 모델이 있으면 모델이 읽고, 없으면 규칙으로 읽는다. 어느 쪽이든
날짜와 점수는 원문 근거에서 코드가 다시 계산하며, 맞지 않으면 `check`로 둔다.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, time
from urllib.parse import urlsplit

from . import kdate, tables
from .contracts import Eligibility, Extracted, Model, Notice, Offering, OfferingKind, RequiredDocument, Session
from .llm import DraftOffering, ModelError, NoticeModel
from .rules import _load, activities, activity_points
from .sources import Bundle, Loader, Source, collect


_SUBJECT = r"(?:개최|운영|모집|행사|프로그램|특강|강좌|강의|과정|교육|캠프|교과목|과목|워크숍|상담|대회|공모전|설명회|탐방)"
# '수강 취소 불가', '합격이 취소될 수 있음', '취소 시'처럼 활동 자체의 취소가 아닌 말이 훨씬 많다.
_NOT_CANCEL = re.compile(r"(?:수강|신청|등록|합격|선발|예약|지원)\s*(?:을|를|이|가)?\s*취소|경우|취소\s*(?:시|기간|불가|될\s*수)|폐강\s*(?:시|기준|될\s*수)")
_TITLE_CANCEL = re.compile(r"(?:취소|폐강)\s*(?:안내|공지|알림|됨|[\])】]|$)")
_BODY_CANCEL = re.compile(_SUBJECT + r"[^.\n]{0,30}?(?:취소|폐강)\s*(?:되었|됐|됨|하게\s*되|합니다|하였|했)")
_ENDED = re.compile(r"조기\s*(?:종료|마감)\s*(?:안내|공지|알림|되었|됐|됨|하였|했|합니다|[\])】]|$)|소진[^.\n]{0,10}(?:종료|마감)\s*(?:안내|되었|됐|됨|합니다)")
_POSTPONED = re.compile(_SUBJECT + r"[^.\n]{0,30}?연기\s*(?:되었|됐|됨|하게\s*되|합니다|하였|했)")


def cancellation(title: str, text: str) -> str:
    """활동 자체를 취소한다는 문장. 없으면 빈 문자열."""
    if _TITLE_CANCEL.search(title) and not _NOT_CANCEL.search(title):
        return title
    return next((line for line in text.splitlines() if _BODY_CANCEL.search(line) and not _NOT_CANCEL.search(line)), "")


def ended_early(title: str, text: str) -> str:
    """정원이나 예산이 차서 일찍 닫았다는 문장. 이어서 추가로 모집한다는 글은 아니다."""
    if _ENDED.search(title):
        return title
    if re.search(r"추가|예비|\d\s*차", title):
        return ""
    return next((line for line in text.splitlines() if _ENDED.search(line) and not re.search(r"시\s*조기|경우|따라|추가|예비|지난|작년|\d\s*차", line)), "")


class Extraction(Model):
    notice_id: str
    kind: OfferingKind
    offerings: list[Offering] = []
    problems: list[str] = []
    cancelled: str = ""  # 활동을 취소한다는 문장
    ended: str = ""  # 모집을 일찍 닫았다는 문장


def extract(
    notice: Notice, load: Loader | None = None, model: NoticeModel | None = None, problems: Sequence[str] = ()
) -> Extraction:
    """problems에는 이미 읽어 본 자료에서 생긴 문제를 넣는다."""
    bundle = collect(notice, load, model)
    bundle.problems = [*problems, *bundle.problems]
    kind = _kind(notice, bundle)
    problems = list(bundle.problems)
    offerings = [_finish(o, notice, bundle, kind) for o in _by_rules(notice, bundle, kind)]
    if (ask := getattr(model, "extract", None)) and kind in ("program", "survey"):
        try:
            draft = ask(notice.title, notice.department, notice.posted_at, bundle.text)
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
    said = "\n".join(s.text for s in bundle.sources if s.kind != "title")
    cancelled, ended = cancellation(notice.title, said), ended_early(notice.title, said)
    _mark_cancelled(offerings, cancelled, whole=cancelled == notice.title)
    if ended and len(offerings) == 1:
        offerings[0].closed = True
    # 끝났다는 글만 있는 공지는 새 활동이 아니다. 전에 읽은 활동을 닫는 데만 쓴다.
    if ended and len(offerings) == 1 and not (offerings[0].sessions or offerings[0].apply_close_at.value):
        offerings = []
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
    return Extraction(notice_id=notice.notice_id, kind=kind, offerings=offerings, problems=problems, cancelled=cancelled, ended=ended)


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


_APPLY = re.compile(rf"(?:{_spaced('신청|접수|모집|공모|응모|조사|설문')})(?:\s*[·ㆍ]\s*[가-힣]{{2}}|\s*[(（]\s*[가-힣]{{2}}\s*[)）])?\s*(?:{_spaced('기간|기한|마감|일정|일시')})")
# 이름만으로는 신청 기한인지 알 수 없어, 위의 이름으로 찾지 못했을 때만 본다.
_APPLY_WEAK = re.compile(
    rf"(?:{_spaced('지원|제출|참가|참여|등록')})\s*(?:{_spaced('기간|기한|마감')})|(?:{_spaced('접수|신청')})(?=\s*(?:$|[:：|]|[(（]?\s*[~∼]?\s*(?:20\d\d|\d{{1,2}})\s*[./월]))"
)
_NOT_APPLY = re.compile(r"보고서|과제|소감|후기|결과|증빙|계획서|합격|등록금|취소|수강\s*(?:정정|변경)")
_HELD = re.compile(
    rf"(?:{_spaced('교육|수강|운영|행사|진행|캠프|특강|활동|프로그램|상담|강의|시험|대회|개최')})?\s*(?:{_spaced('일시|기간|일정|날짜')})"
)
# '면접 집중교육'은 활동이지만 '면접 일정'은 아니다.
_NOT_HELD = re.compile(
    r"신\s*청|접\s*수|모\s*집(?!\s*설명회)|지\s*원\s*기\s*[간한]|공\s*모|조\s*사|응\s*모|설\s*문|발\s*표|제\s*출|심\s*사|지\s*급|취\s*소|문\s*의|변\s*경|게\s*시|방학|사업\s*기간|공고|보유|합격|입상|시상|수령|등록|납부|환불|평가|선발|면\s*접(?!\s*(?:집중|교육|특강|캠프|대비|스킬|컨설팅))"
)
_NOT_HELD_HEAD = re.compile(r"발표(?!\s*불안)|결과|합격|입상|시상|수령|심사|면접(?!\s*(?:집중|교육|특강|캠프|대비|스킬|컨설팅))")
# '채용설명회 : 7월 24일(금) 13:00-14:30'처럼 행사 이름이 일시의 이름표를 대신한다.
_EVENT = re.compile(r"(?:설명회|특강|세미나|포럼|강연|상담회|박람회|캠프|워크숍)(?=\s*[:：|]\s*(?:20\d\d|\d{1,2})\s*[./월])")
_WHO = re.compile(rf"(?:{_spaced('모집|수강|지원|참가|참여|신청|교육|공모|응모|운영')})?\s*(?:{_spaced('대상|자격|요건')})(?:\s*{_spaced('요건')})?")
_HOW = re.compile(rf"(?:{_spaced('신청|접수|참여|응모|지원|제출')})\s*(?:및\s*\S+\s*)?(?:{_spaced('방법|처')})")
_URL = re.compile(r"https?://[^\s<>()\[\]\"']+")
_BULLET = re.compile(r"^\s*(?:[●○◎◆◇■□▶▷※★☆❍ㅇ❏]|\d{1,2}[.)]\s(?!\s*\d{1,2}\s*[.(])|[가-하]\.\s|붙임|문의|<)")
_POINT_WORD = re.compile(r"큰\s*사람|(?<!파워)포인트|(?<![A-Za-z])belt(?![A-Za-z])", re.I)
# '10점'과 '큰사람포인트(특강-10)'
_POINT = re.compile(r"(?<![\d.,])(\d{1,3})\s*(?:점|포인트|points?(?![a-z])|p(?![a-z]))|(?<=포인트)\s*\([^()\d]*-\s*(\d{1,2})\s*\)", re.I)
# '글자 크기 11포인트', '쿠폰 10포인트'처럼 큰사람포인트가 아닌 말을 거른다.
_GIVES = re.compile(r"큰\s*사람|belt|(?:부여|지급|적립|인정|획득)", re.I)
_LAYOUT = re.compile(r"크기|글자|글꼴|폰트|미만|사용\s*(?:불가|가능)")
_NOT_OURS = re.compile(r"쿠폰|마일리지")
_PROMISE = re.compile(r"큰\s*사람\s*(?:프로젝트\s*)?포인트.{0,15}?(?:지급|부여|제공|적립|증[정점])")
_NO_PROMISE = re.compile(r"미\s*지급|불가|않|없|부여\s*X|지연|신청\s*방법|\?")
_PRIZE = re.compile(r"입상|수상|대상\s*\d|당선|우수작|최우수")
_BELTS = re.compile(r"WHITE|YELLOW|BLUE|RED|ORANGE")
# 제목에 '모집'이 없어도 학생이 신청해서 참여하는 활동과 신청 방법이 적힌 줄
_ACTIVITY = re.compile(r"특강|강연|강좌|콘서트|설명회|상담회|대회|포럼|세미나|캠프|스쿨|워크[숍샵]|workshop|현장\s*실습|직무\s*체험|아이디어톤|해커톤|양성\s*과정|멘토링|프로그램", re.I)
_JOIN = re.compile(rf"^.{{0,14}}(?:사전\s*)?(?:{_spaced('신청|접수|모집|등록|참가')})\s*(?:{_spaced('기간|기한|마감|방법|링크')})\s*(?![가-힣])|^\W*(?:참가|참여|사전)\s*신청\s*[:：|]", re.M)
_ADMIN = re.compile(r"성적|전과|학적|등록금|학위|휴학|복학|장학|학자금|근로|교류\s*수학|예비군|응시료|교과목|수강|취소|채용\s*안내")


def _kind(notice: Notice, bundle: Bundle) -> OfferingKind:
    title = notice.title
    if re.search(r"(결과|합격자|선정자|당첨자|수상자).{0,8}(발표|안내|공고|공지)|선발\s*발표|결과\s*$", title):
        return "result"
    if re.search(r"조사|설문|강의\s*평가", title):
        return "survey"
    if re.search(r"포인트\s*마감|학기\s*수강\s*신청\s*(?:일정|안내)", title):
        return "info"
    text = bundle.text
    asks = re.search(r"모집|신청|참가|참여|접수|공모", title)
    held = _ACTIVITY.search(title)
    if _POINT_WORD.search(text) or (asks and _APPLY.search(text)) or (asks and _BELTS.search(title)):
        return "program"
    own = "\n".join(s.text for s in bundle.sources if s.kind in ("body", "poster"))
    if not _ADMIN.search(title) and _JOIN.search(text if held else own):
        return "program"
    # '행사일시'와 참여 안내가 적힌 설명회는 신청기간이 없어도 참여할 수 있는 활동이다.
    if re.search(r"설명회|박람회|상담회", title) and not re.search(r"협조|홍보", title) and not _ADMIN.search(title) and re.search(r"사전\s*(?:예약|신청|등록)|참[여가석]", own) and _held_dates(own, notice.posted_at):
        return "program"
    # 읽지 못한 포스터가 있으면 '안내'로 단정하지 않는다.
    return "program" if bundle.problems and (asks or held and thin(title, own)) else "info"


def thin(title: str, text: str) -> bool:
    """제목을 되풀이하거나 '포스터 참고'만 적혀 있어 무슨 공지인지 알 수 없는 본문."""
    text = re.sub(r"https?://\S+|\S+@\S+", "", text)
    for word in title.split():
        text = text.replace(word, "")
    return len(re.findall(r"[가-힣A-Za-z]", text)) < 25


def _after(line: str, label: re.Match) -> str:
    rest = re.sub(r"^\s*[(（][^)）]*[)）]", "", line[label.end() :]) if re.search(r"[:：|]", line) else line[label.end() :]
    return re.sub(r"^\s*[:：)）|\-]+\s*", "", rest).strip()


# 한 줄에 '일시: … 장소: … 신청 기간: …'처럼 여러 항목이 붙은 공지가 있다.
_FIELD = re.compile(rf"(?<=\S)\s*(?:[-■○]\s*)?(?<!\S)(?=(?:{_spaced('일시|장소|대상|주제|내용|강사|인원|문의|신청기간|신청방법|신청대상|모집기간|접수기간|교육기간|교육장소')})\s*[:：])")
_CLOCK_LINE = re.compile(r"^\W*(?:오전|오후|낮)?\s*\d{1,2}\s*(?:[:：]\s*\d{2}|시(?!간))")


def _labelled(text: str, label: re.Pattern, reject: re.Pattern | None = None, limit: int = 24, under: Callable[[str, str], bool] | None = None) -> list[str]:
    """'신청기간 : …'처럼 이름이 앞에 붙은 줄의 내용. 이름만 있는 줄이면 다음 줄을 이어 읽는다.

    under에는 '일시'처럼 뜻이 덜 적힌 이름(다 적혀 있으면 빈 문자열)과 그 윗제목을 넘겨 쓸지 정한다.
    """
    lines, found = _FIELD.sub("\n", text).splitlines(), []
    for index, line in enumerate(lines):
        match = label.search(line)
        if not match or match.start() > limit or tables.header(line):
            continue
        # '기간은', '일정이 변경될' 같은 문장 속 단어는 이름이 아니다.
        if re.match(r"[가-힣]", line[match.end() : match.end() + 1]):
            continue
        if reject and reject.search(line[: match.end()]) or under and not under(match.group(0) if _bare(line, match) else "", _heading(lines, index)):
            continue
        value, following = _after(line, match), lines[index + 1 : index + 3]
        if len(value) < 4:
            if following and tables.header(following[0]):
                continue
            value = "\n".join([value, *(_dated(lines, index + 1, reject) if _DATED.search(" ".join(following[:1])) else [" ".join(following)])]).strip()
        elif re.search(r"1\s*차", value):
            # '신청기간 | 1차: …' 다음 줄에 '2차: …'가 이어진다.
            for follows in lines[index + 1 : index + 10]:
                if not re.match(r"[\s(（]*[2-9]\s*차", follows) or not _DATED.search(follows):
                    break
                value = f"{value}\n{follows}"
        elif index + 1 < len(lines) and re.search(r"\d", value) and not kdate.find_clocks(value):
            # 날짜 다음 줄에 시각이나 '10시 집결'만 따로 적기도 한다.
            follows = lines[index + 1]
            if _CLOCK_LINE.match(follows) or re.search(r"집결|해산", follows) and re.search(r"\d\s*(?:시|:\d\d)", follows):
                value = f"{value} {follows}"
        found.append(value)
    return found


def _bare(line: str, match: re.Match) -> bool:
    """'- 일시'처럼 무엇의 일시인지 윗줄을 봐야 하는 이름."""
    return not re.search(r"[가-힣]", re.sub(r"일\s*시|기\s*간|일\s*정|날\s*짜|기\s*한|^\W*[가-하]\.", "", line[: match.end()]))


def _heading(lines: list[str], index: int) -> str:
    """같은 묶음의 줄을 건너뛰고 만나는 제목 줄. '- 기간'의 제목은 '■ 신청 안내'처럼 다른 기호로 시작한다."""
    mark = _MARK.match(lines[index]).group(1)
    for line in reversed(lines[max(index - 8, 0) : index]):
        if _MARK.match(line).group(1) != mark if mark else not re.search(r"[:：|]\s*\S", line):
            return line if len(line) < 60 else ""
    return ""


_MARK = re.compile(r"\s*([^\w\s(（<\[]?)")
_DATED = re.compile(r"\d{1,2}\s*[./월]\s*\d{1,2}\s*(?:일|[.(（~∼])|20\d\d\s*[.\-]\s*\d{1,2}|\d\s*:\s*\d\d|\d\s*시(?!간)")
_OTHER_STEP = re.compile(r"발\s*표|심\s*사|선\s*발|결\s*과|시\s*상|면\s*접|합\s*격|선\s*정|수\s*립")


def _dated(lines: list[str], index: int, reject: re.Pattern | None) -> list[str]:
    """index부터 날짜나 시각이 이어지는 줄. '결과 발표'처럼 다른 절차의 줄과 거기 딸린 줄은 뺀다."""
    found, other = [], False
    for line in lines[index : index + 12]:
        if not _DATED.search(line) or _WHO.search(line[:12]):
            break
        if re.search(r"[가-힣]{2,}", re.sub(r"오전|오후|부터|까지|예정", "", line)):
            other = bool((reject or _OTHER_STEP).search(line))
        if not other:
            found.append(line)
    return found


# --- 규칙으로 읽기 ---------------------------------------------------------


def _is_form(source: Source) -> bool:
    """학생이 채울 빈 양식에는 신청 정보가 없다."""
    return source.kind == "attachment" and bool(re.search(r"신청서|동의서|양식|서식|예시", source.name))


def _is_held(name: str, heading: str) -> bool:
    """'입상자 발표회' 아래의 '일시'와 '신청 안내' 아래의 '기간'은 활동하는 날이 아니다."""
    if not name:
        return True
    return not (_NOT_HELD_HEAD.search(heading) or re.search(r"신\s*청|접\s*수|모\s*집", heading) and re.search(r"기\s*[간한]", name))


def _held_dates(text: str, posted: date, label: re.Pattern = _HELD) -> list[str]:
    found = []
    for value in _labelled(text, label, _NOT_HELD, under=_is_held):
        if "\n" in value:
            value = " ".join(line for line in value.splitlines() if not _NOT_HELD.search(line))
        moments = kdate.find_moments(value, posted)
        # 상환 예시처럼 한참 지난 날짜는 이 공지의 활동일이 아니다.
        if moments and (posted - max(m.day for m in moments)).days > 365:
            continue
        # '추진 일정' 표의 '계획 수립', '심사' 같은 줄은 학생이 참여하는 날이 아니다.
        if moments and not re.search(r"수립|심사|발표|선정|제출|접수|신청", value[: moments[0].start]) or not moments and kdate.find_months(value, posted):
            found.append(value)
    return found


def _by_rules(notice: Notice, bundle: Bundle, kind: OfferingKind) -> list[Offering]:
    sources = [s for s in bundle.sources if not _is_form(s)]
    base = Offering(
        offering_id="", notice_id=notice.notice_id, program_key="", name=clean_title(notice.title), kind=kind,
    )
    base.apply_open_at, base.apply_close_at = _window(sources, notice.posted_at)
    _doubt_extension(base.apply_close_at, notice, bundle)
    base.claimed_points = _points(sources)
    base.eligibility = _eligibility(sources)
    base.apply_method, base.apply_url = _method(sources)
    base.capacity = _capacity(sources)
    base.first_come = _first_come(bundle.text)
    rounds = _rounds(base, sources, notice.posted_at)
    if rounds:
        return rounds
    for source in sources[1:]:
        blocks = _course_blocks(source.text)
        if blocks:
            return [_course(base, name, block, notice.posted_at) for name, block in blocks]
    _activity_dates(base, sources, notice)
    return [base]


def _first_come(text: str) -> bool:
    """'선착순 모집이 아님'과 선착순으로 주는 간식은 뺀다."""
    return any(
        "선착순" in part and not re.search(r"선착순[^,.]{0,12}(?:아님|아닌|아니|않)|간식|사은품|기념품|상품|쿠폰|도시락|커피|증정|굿즈", part)
        for line in text.splitlines() for part in re.split(r"(?<=[.。])\s|[|]", line)
    )


def _activity_dates(offering: Offering, sources: list[Source], notice: Notice) -> None:
    """날짜를 확실히 알려 주는 자료를 먼저 쓰고, 없으면 처음 찾은 것을 쓴다."""
    kept: Offering | None = None
    last: date | None = None
    for source in sources[1:]:
        for quote, lines, rule in _date_lines(source, notice):
            found = offering.model_copy(deep=True)
            _set_sessions(found, quote, lines, notice.posted_at)
            if rule and len(found.sessions) > 1:
                found.attendance_rule = rule
            last = max(filter(None, [last, found.activity_end]), default=None)
            if found.sessions and found.sessions_state != "check":
                kept = found
                break
            kept = kept if kept and (kept.sessions or not found.sessions) else found
        if kept and kept.sessions and kept.sessions_state != "check":
            break
    if kept:
        # 앞에 적힌 운영기간이 훨씬 길면 찾은 날짜가 전부가 아닐 수 있다.
        if kept.sessions and last and (last - max(s.date for s in kept.sessions)).days > 7:
            kept.sessions_state, kept.activity_end = "check", last
        for name in ("sessions", "sessions_state", "sessions_quote", "activity_end", "attendance_rule"):
            setattr(offering, name, getattr(kept, name))


def _date_lines(source: Source, notice: Notice):
    """활동 날짜가 적힌 줄 묶음과 참여 방식. 이름표가 붙은 줄, 표, 'N일차' 줄, 행사 이름 순서로 본다."""
    held = _held_dates(source.text, notice.posted_at)
    if held:
        yield " / ".join(dict.fromkeys(held)), held, ""
    rows, rule = _table_dates(source, notice)
    if rows:
        yield " / ".join(rows), rows, rule
    numbered = [m for m in map(_NUMBERED.match, source.text.splitlines()) if m and kdate.find_moments(m["value"], notice.posted_at)]
    if len(numbered) > 1 and not any(_NOT_HELD.search(m.group(0)) for m in numbered):
        lines = [m.group(0).strip() for m in numbered]
        yield " / ".join(lines), [m["value"] for m in numbered], "choose_one" if numbered[0]["unit"] == "차" else "all"
    named = _held_dates(source.text, notice.posted_at, _EVENT)
    if named:
        yield " / ".join(named), named, ""


_NUMBERED = re.compile(r"^(?:.{0,10}[:：])?[\W①-⑳]*제?\s*\d{1,2}\s*(?P<unit>일차|회기|차시|주차|차)(?!수)\s*[(（:：|]\s*(?P<value>.*\d\s*(?::\s*\d\d|시(?!간)).*)")


# --- 머리글이 있는 표 -------------------------------------------------------


_PROCESS = re.compile(r"^\W*(?:.{0,8}(?:접수|심사|발표|합격|제출|공고|모집|신청|선발)(?!.{0,4}(?:법|교육|특강)).{0,6}|(?:.{0,4}\s)?면접(?:\s*(?:전형|일정))?)$")


def _dated_rows(source: Source, posted: date) -> list[tuple[tables.Table, list[tables.Row]]]:
    """활동 날짜가 있는 표. 접수, 심사, 발표가 섞인 추진 일정 표는 뺀다."""
    found = []
    for table in tables.read(source.text, merged=source.kind == "poster"):
        names = [(tables.label(row), row) for row in table.rows]
        if any(_PROCESS.search(cell) for name, row in names for cell in name if not tables.closed(row.get("round"))):
            continue
        rows = [row for row in table.rows if kdate.find_moments(_when(row), posted)]
        if rows:
            found.append((table, rows))
    return found


def _when(row: tables.Row) -> str:
    return f"{row.get('when')} {row.get('time')}".strip()


def _table_dates(source: Source, notice: Notice) -> tuple[list[str], str]:
    found = _dated_rows(source, notice.posted_at)
    if not found:
        return [], ""
    first = found[0][0]
    rows = [row for table, rows in found if table.names == first.names for row in rows]
    # 제목이 '(2차)'이면 표에서도 그 차수만 이 공지의 활동이다.
    wanted = _title_rounds(notice.title)
    numbers = {id(row): re.match(r"(\d{1,2})\s*차?$", row.get("round")) for row in rows}
    matching = [row for row in rows if numbers[id(row)] and int(numbers[id(row)][1]) in wanted]
    rows = matching or rows
    head = "".join(first.names)
    apart = re.search(r"프로그램|기업|특강|차수", re.sub(r"\s", "", head)) or all(re.match(r"주제\s*\d|\d+\s*차(?!시)", row.get("round")) for row in rows)
    rounds = [row.get("round") for row in rows]
    if len(rows) > 1 and len(set(rounds)) == 1 and re.search(r"\d\s*차(?!시)", rounds[0]):
        rule = "all"  # 같은 '2차'가 날마다 적혀 있으면 그 차수의 모든 날에 참여한다.
    elif re.search(r"단계|주차|일차", " ".join([head, *rounds])):
        rule = ""
    elif apart and "회차" not in head or re.search(r"회차\s*별?\s*(?:별\s*)?신청|(?:교육|강의|특강|과정|일자|차수)별\s*(?:교육\s*|강의\s*)?(?:참여\s*)?신청", source.text):
        rule = "choose_one"
    else:
        rule = ""
    return [_when(row) for row in rows], rule


def _title_rounds(title: str) -> set[int]:
    many = re.search(r"(\d{1,2})\s*차?\s*[~∼～\-]\s*(\d{1,2})\s*차(?!원)", title)
    if many:
        return set(range(int(many[1]), int(many[2]) + 1))
    return {int(n) for n in re.findall(r"(?<!제)(?<!\d)(\d{1,2})\s*차(?![가-힣])", title)}


def _rounds(base: Offering, sources: list[Source], posted: date) -> list[Offering]:
    """차수마다 신청기간이 따로 적혀 있거나 교과목이 나뉜 표는 차수나 교과목 하나를 활동 하나로 만든다.

    다른 차수를 아직 받고 있으면 이미 끝난 차수의 지난 마감일도 맞는 날짜로 본다.
    """
    for source in sources[1:]:
        for table, rows in _dated_rows(source, posted):
            ends = [w.closes.day for row in rows for w in kdate.find_windows(row.get("apply"), posted) if w.closes]
            own = bool(ends) or any(tables.closed(row.get("apply")) for row in rows)
            if not own and not re.search(r"교과목|과목|강좌", "".join(table.names)):
                continue
            groups: dict[str, list[tables.Row]] = {}
            for row in rows:
                name, topic = tables.label(row)
                groups.setdefault(name or topic, []).append(row)
            if len(groups) > 1 and all(groups):
                return [_round(base, name, rows, source, posted, own, max(ends, default=posted) >= posted, sources) for name, rows in groups.items()]
    return []


def _round(base: Offering, name: str, rows: list[tables.Row], source: Source, posted: date, own: bool, late: bool, sources: list[Source]) -> Offering:
    offering = base.model_copy(deep=True)
    topics = {tables.label(row)[1] for row in rows} - {"", name}
    topic = topics.pop() if len(topics) == 1 else ""
    name = re.sub(r"\s+(?=[(（])", "", name)
    offering.name = f"{base.name} {name}" if own else name
    if topic and len(topic) <= 20:
        offering.name += f"({topic})"
    first = rows[0]
    seats = re.search(r"\d{1,4}", first.get("seats"))
    offering.capacity = int(seats.group(0)) if seats else None
    if first.get("who"):
        offering.eligibility = parse_eligibility(first.get("who"))
    if own:
        offering.apply_open_at, offering.apply_close_at = _periods([(window, source) for window in kdate.find_windows(first.get("apply"), posted)], posted, late)
        offering.closed = tables.closed(first.get("round")) or tables.closed(first.get("apply"))
        _doubt_round(offering.apply_close_at, name, sources, posted)
    lines = [_when(row) for row in rows]
    _set_sessions(offering, " / ".join(lines), lines, posted)
    if len(offering.sessions) > 1:
        offering.attendance_rule = "all"
    return offering


def _doubt_round(closes: Extracted[datetime], name: str, sources: list[Source], posted: date) -> None:
    """'기초과정 4차 5월 10일까지 연장'이 표 밖에 따로 적혀 있으면 표의 마감을 확정하지 않는다."""
    for line in (line for source in sources if source.kind in ("title", "body") for line in source.text.splitlines() if "연장" in line):
        numbers = re.findall(r"(\d{1,2})\s*차", line)
        mine = re.search(r"(\d{1,2})\s*차", name)
        courses = re.findall(r"[가-힣]+(?:과정|반)(?=\s*\d)", line)
        if courses and not any(course in name for course in courses):
            continue  # '기초과정 4차 연장'은 심화과정 4차와 관계없다.
        ends = {w.closes.day for w in kdate.find_windows(line, posted) if w.closes}
        if closes.value and ends and closes.value.date() not in ends and (not numbers or mine and mine[1] in numbers):
            closes.state, closes.note = "check", f"기한을 연장한다는 안내가 따로 있습니다: {line[:60]}"



def _window(sources: list[Source], posted: date) -> tuple[Extracted[datetime], Extracted[datetime]]:
    found: list[tuple[kdate.Window, Source]] = []
    for source in sources:
        if source.kind == "title":
            found += [(w, source) for w in _title_windows(source.text, posted)]
            continue
        for value, ends in _apply_values(source.text, _APPLY):
            found += [(w, source) for w in _value_windows(value, ends, posted)]
    known = {window.closes.day for window, _ in found if window.closes}
    if not any(window.closes and window.closes.clock for window, _ in found):
        # 마감일을 이미 알면 같은 날의 시각만 더 찾는다.
        others = [(w, source) for source in sources[1:] for w in _other_deadlines(source.text, sources[0].text, posted)]
        found += [(w, source) for w, source in others if not known or w.closes.clock and w.closes.day in known]
        days = {w.closes.day for w, _ in found if w.closes}
        if len(days) == 1 and not any(w.closes and w.closes.clock for w, _ in found):
            found += [(w, source) for source in sources[1:] for w in _closing_clock(source.text, next(iter(days)), posted)]
    return _periods(found, posted)


def _closing_clock(text: str, day: date, posted: date) -> list[kdate.Window]:
    """'우편은 9. 17.(목) 18:00 도착분까지', '마감일 18:00까지'처럼 따로 적힌 마감 시각."""
    found = []
    for line in text.splitlines():
        if "까지" not in line or _NOT_APPLY.search(line):
            continue
        for moment in kdate.find_moments(line, posted):
            if moment.day == day and moment.clock and re.match(r"[^.]{0,15}까지", line[moment.end :]):
                found.append(kdate.Window(None, moment, line.strip()))
        same = re.search(r"마감일?\s*(\d{1,2}\s*(?::\s*\d\d|시)).{0,10}까지", line)
        if same:
            found += [kdate.Window(None, m, line.strip()) for m in kdate.find_moments(f"{day.year}. {day.month}. {day.day}. {same[1]}", posted)]
    return found


def _title_windows(title: str, posted: date) -> list[kdate.Window]:
    windows = [w for w in kdate.find_windows(title, posted) if w.closes and w.closes.day != (w.opens and w.opens.day)]
    today = re.search(r"오늘\s*(\S*\d\S*)?\s*(?:까지\s*)?마감", title)
    if today and not windows:
        clock = kdate.find_moments(f"{posted.month}월 {posted.day}일 {today[1] or ''}", posted)
        windows = [kdate.Window(None, clock[0], today.group(0))] if clock else []
    return windows


def _apply_values(text: str, label: re.Pattern, reject: re.Pattern | None = None) -> list[tuple[str, bool]]:
    """이름표가 붙은 내용과, 이름표가 '기한'이나 '마감'이어서 날짜 하나가 곧 마감인지."""
    due = re.compile(rf"(?:{label.pattern})(?<=[한감])")
    values = [(v, True) for v in _labelled(text, due, reject)]
    seen = {v for v, _ in values}
    return values + [(v, False) for v in _labelled(text, label, reject) if v not in seen]


def _value_windows(value: str, ends: bool, posted: date) -> list[kdate.Window]:
    value = "\n".join(line for line in value.splitlines() if not _OTHER_STEP.search(line))
    windows = kdate.find_windows(value, posted)
    moments = kdate.find_moments(value, posted)
    if len(moments) == 1 and not (windows and windows[0].closes):
        clocks = kdate.find_clocks(value)
        if clocks and moments[0].clock == clocks[0].start:
            # '11. 13.(금) 10:00 ~ 16:00'은 하루 안의 시작과 끝이다.
            return [kdate.Window(moments[0], replace(moments[0], clock=clocks[0].end), value)]
        if ends and not windows:
            return [kdate.Window(None, moments[0], value)]
    return windows


def _other_deadlines(text: str, title: str, posted: date) -> list[kdate.Window]:
    """이름이 분명한 신청기간이 없을 때만 보는 '제출기한', '접수:', '11.25.(수)까지 사전신청'."""
    contest = re.search(r"공모|이벤트|챌린지|대회|콘테스트|조사", title)
    found = []
    # '전형일정' 표의 '입학원서 접수 | 7. 6.(월) ~ 7. 13.(월)'
    for table in tables.read(text):
        for row in table.rows:
            name = f"{row.get('round')} {row.get('topic')}"
            if len(name) < 40 and re.search(r"접수|신청", name) and not _OTHER_STEP.search(name) and not _NOT_APPLY.search(name):
                found += kdate.find_windows(row.get("when"), posted)
        # 신청기간 열이 있어도 모든 줄의 마감이 같으면 이 공지의 마감이다.
        column = [w for row in table.rows for w in kdate.find_windows(row.get("apply"), posted) if w.closes]
        if len({w.closes.day for w in column}) == 1:
            found += column
    for value, ends in _apply_values(text, _APPLY_WEAK, _NOT_APPLY):
        found += [w for w in _value_windows(value, ends, posted) if ends or not w.opens or not w.closes or w.opens.day != w.closes.day]
    headed = lambda name, heading: bool(name) and bool(re.search(r"신\s*청|접\s*수|모\s*집", heading))
    for value in _labelled(text, re.compile(r"기\s*[간한]"), _NOT_APPLY, under=headed):
        found += _value_windows(value, False, posted)
    if not contest:
        joined = {v for v in _labelled(text, re.compile(r"참\s*[여가]\s*기\s*간"))}
        found = [w for w in found if not any(w.text in v for v in joined)]
    if "합격" in text:
        joined = {v for v in _labelled(text, re.compile(r"등\s*록\s*기\s*[간한]"))}
        found = [w for w in found if not any(w.text in v for v in joined)]
    # 몇 달짜리 지원기간은 신청하는 기간이 아니다.
    found = [w for w in found if w.closes and (not w.opens or (w.closes.day - w.opens.day).days <= 60)]
    for line in text.splitlines() if not found else ():
        for window in kdate.find_windows(line, posted):
            tail = line[line.find(window.text) + len(window.text) :]
            if window.closes and not _NOT_APPLY.search(line) and re.match(r"\s*(?:까지\s*(?:\S+\s*)?(?:신청|접수|지원|응모)|(?:신청|접수|모집)\s*마감)", tail):
                found.append(window)
    return found


def _doubt_extension(closes: Extracted[datetime], notice: Notice, bundle: Bundle) -> None:
    """기한을 연장했다는데 읽지 못한 자료가 있으면 옛 마감일일 수 있다."""
    titled = {w.closes.day for w in _title_windows(notice.title, notice.posted_at)}
    if "연장" in notice.title and closes.confirmed and bundle.problems and closes.value.date() not in titled:
        closes.state, closes.note = "check", "기간을 연장했다는 공지인데 읽지 못한 자료가 있습니다. 옛 마감일일 수 있습니다."


def _periods(found: list[tuple[kdate.Window, Source]], posted: date, late: bool = False) -> tuple[Extracted[datetime], Extracted[datetime]]:
    opens, closes = Extracted[datetime](), Extracted[datetime]()
    endings = [(w.closes, w, s) for w, s in found if w.closes]
    if endings:
        closes = _pick(endings, posted, end=True, late=late)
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


def _pick(items, posted: date, end: bool, late: bool = False) -> Extracted[datetime]:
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
    elif end and moment.day < posted and not late:
        result.state, result.note = "check", "마감일이 게시일보다 빠릅니다."
    elif end and moment.clock is None:
        result.note = "마감 시각이 적혀 있지 않아 그날 끝으로 봤습니다."
    return result


def _clauses(line: str) -> list[str]:
    """쉼표나 빗금으로 이은 내용을 나눈다. 괄호 안은 붙여 두고, 마일리지나 쿠폰 이야기만 떼어 낸다."""
    parts = re.split(r"[,，;/](?![^()（）]*[)）])|(?<=부여)\s", line)
    return [
        clause for part in parts
        for clause in (re.split(r"[,，;/]", part) if _NOT_OURS.search(part) else [part]) if not _NOT_OURS.search(clause)
    ]


def _point_clauses(text: str) -> list[tuple[str, float]]:
    """참여나 이수로 받는 점수만 찾는다. 입상 점수는 뺀다."""
    found = []
    for line in text.splitlines():
        labelled = any(re.search(pattern, line) for pattern, _ in _load("aliases.json")["label_rules"])
        if not _POINT_WORD.search(line) or _LAYOUT.search(line) or not (_GIVES.search(line) or labelled):
            continue
        # 여러 대학이 함께 하는 행사에서 다른 대학의 점수는 뺀다.
        if re.search(r"[(（][^)）]*대(?:학교)?[)）]", line) and "전북대" not in line:
            continue
        listed = re.search(r"포인트[^:：]{0,20}(?:부여|지급)\s*[:：]", line)  # '포인트 부여 : 활동 30점, 박람회 10점'
        for clause in _clauses(line):
            if _PRIZE.search(clause):
                continue
            for match in _POINT.finditer(clause):
                near = listed or _POINT_WORD.search(clause) or re.search("포인트|point", match.group(0), re.I)
                value = int(match.group(1) or match.group(2))
                if near and 1 <= value <= 90:
                    found.append((clause.strip(), float(value)))
    return found


def _promise(source: Source) -> str:
    """점수는 없이 큰사람포인트를 준다고만 적은 줄."""
    lines = (line.strip() for line in source.text.splitlines())
    return next((x for x in lines if _PROMISE.search(x) and not _NO_PROMISE.search(x) and not _POINT.search(x)), "")


def _other_reward(text: str, promise: str, clause: str) -> bool:
    """준다는 줄 뒤에 우수자 선발이나 파견 이야기가 나오고 그 아래에 점수가 있으면 다른 혜택이다."""
    between = text[text.find(promise) + len(promise) : max(text.find(clause), 0)]
    return bool(re.search(r"우수|파견|선발", between))


def _points(sources: list[Source], usual: float | None = None) -> Extracted[float]:
    """usual은 매뉴얼에 정해진 점수다. 여러 점수가 적혀 있으면 이 점수가 적힌 곳을 쓴다."""
    found = [(clause, value, s) for s in sources for clause, value in _point_clauses(s.text)]
    promised = next(((line, s) for s in sources if (line := _promise(s))), None)
    if promised and all(s is promised[1] and _other_reward(s.text, promised[0], clause) for clause, _, s in found):
        note = f"큰사람포인트를 주지만 몇 점인지 적혀 있지 않습니다. 확인해 주세요: {promised[0][:60]}"
        if found:
            note = f"이 활동으로 몇 점을 받는지 분명하지 않습니다: {promised[0][:40]} / {found[0][0][:40]}"
        return Extracted[float](quote=promised[0], source=promised[1].name, state="check", note=note)
    if not found:
        return Extracted[float]()
    clause, value, source = next((f for f in found if f[1] == usual), found[0])
    result = Extracted[float](value=value, quote=clause, source=source.name, state="stated")
    values = sorted({v for _, v, _ in found})
    if len(values) > 1:
        result.state = "check"
        result.note = f"점수가 여러 개로 적혀 있습니다({', '.join(f'{v:g}' for v in values)}점)."
    elif "차등" in clause or "최대" in clause:
        result.state, result.note = "check", f"{'최대 ' if '최대' in clause else ''}{value:g}점이며 받을 점수는 달라질 수 있습니다."
    else:
        line = next((x for x in source.text.splitlines() if clause in x), "")
        others = {float(m.group(1) or m.group(2)) for c in line.split(",") if not _PRIZE.search(c) for m in _POINT.finditer(c)} - {value}
        if others:
            result.note = f"참여 방식에 따라 점수가 다릅니다: {line[:80]}"
    return result


# 신청하는 학생이 아니라 심사, 시상, 기관을 가리키는 '대상'
_NOT_WHO = re.compile(r"심사|시상|지급|기관|안내|발송|본선|결선|평가|선정|제외|제한|비\s*대상|가점|서류|증빙|조정|교육봉사|고등학생|각\s*종")
_PERSON = re.compile(
    r"학생|재학|휴학|학부생|학년(?!도)|대학원생|신입생|누\W?구\W?나|청년|구성원|사용자|등록\s*학기|수강[자생]|이수자|소지자|전공자|희망자|학번|제한\s*없음|국민|[가-힣]\s*자(?![가-힣])"
)
_NEXT_LABEL = re.compile(
    rf"^\W*(?:[가-힣]\.\s*|\d{{1,2}}[.)]\s*)?[(（]?(?:{_spaced('신청|모집|접수|참가|참여|지원|응모|운영|교육|공모|체험|활동|선발|대회|팀|제출')})?\s*"
    rf"(?:{_spaced('기간|기한|기업|일시|일정|일자|방법|인원|장소|주제|내용|혜택|절차|기준|분야|서류|구성')})(?!\s*중\s|[가-힣]*(?:에|을|를|은|는|이|가|의)\s)"
)
_OUT = r"제외|불가(?!능)|할\s*수\s*없|(?<!인원)(?<!인원 )제한(?!\s*없)"
_OUT_HEAD = re.compile(r"(?:신청|참여|지원|참가|선발)?\s*(?:제외|제한|불가)\s*대상\s*(?:[|:：•]|$)|^\W*(?:신청|참여|지원|참가)\s*(?:제외|제한)\s*(?:[|:：]|$)", re.M)
_OUT_HEAD_LINE = re.compile(r"^\W*(?:[가-힣]\.\s*|\d{1,2}[.)]\s*)?(?:신청|참여|지원|참가|모집|선발)?\s*(?:제외|제한|불가)\s*대상자?\s*(?=[|:：]|$)", re.M)
_ALL_GRADES = re.compile(r"전\s*학년|학년\s*(?:무관|제한\s*없)")
_LEAVE = re.compile(r"휴[)）/]?\s*학\s*[생자]|휴학\s*[,·]|복학")
# 벨트를 준비하는 학부생이면 따로 확인할 것이 없는 말
_FORMER = r"(?:졸업(?:예정|유예)?|수료|편입|유학|휴학)[생자]?"
_HARMLESS = re.compile(
    rf"{_FORMER}(?:\s*(?:및|·|,|과)\s*{_FORMER})*\s*(?:도\s*)?(?:모두\s*)?(?:신청\s*|참여\s*)?(?:포함|가능)"
    r"|(?<=학생)\s*(?:및|,|·|과|/)\s*(?:휴학생\s*(?:및|,|·)\s*)?졸업생|·\s*졸업생|※?\s*졸업생은.*|(?:전공|학과|학년|성적)\s*무관"
    r"|전북대(?:학교)?|(?:우리|본|소속|전국|국내)\s*대학(?:교)?"
)
_PRIORITY = re.compile(r"우선|많[은을]\s*경우|많으면|초과\s*(?:시|할)")
_SPECIAL = re.compile(
    r"학과|전공|단과대|단대|계열|이공계|인문계|[가-힣]{2,}대학(?!생|교)|[의치약]대|대학원|외국인|유학생|장애인?(?!\s*자립|\s*인식)|여학생|남학생|신입생|편입|졸업|취업\s*(?:중|상태)|미취업"
    r"|학점|성적|평점|TOEIC|토익|어학|이수|수료|수강|학위|사업단|선발(?:된|자|\s*인원)|우수\s*(?:학생|자)|소지자|추천(?:을|\s*받)|허가를|거주|차상위|학번|모집\s*단위"
    r"|잔여\s*(?:정규\s*)?학기|남은|계획이\s*없|사업자|창업자|보유|우선|많[은을]\s*경우|만\s*\d+\s*세"
    r"|프로그램\s*참여(?!를\s*희망)|평가\s*참여|참여한|신청(?:된|한|\)된)|학년\s*\d\s*학기"
)


# 대상을 적은 줄에서 이미 값으로 읽었거나 누구에게나 맞는 말. 이 밖의 낱말이 남으면 학생에게 확인을 청한다.
_PLAIN = re.compile(
    r"^.*누구나.*$|^.*(?:교내|대학|전북대\S*)\s*구성원.*$|[(（]?(?:[가-힣]+대(?:학교)?\s*,\s*)*전북대(?:학교)?(?:\s*,\s*[가-힣]+대(?:학교)?)+[)）]?|\S+[이가]\s*필요한|^\W*[가-힣]{2,8}\s*[-–]\s*(?=[1-4]\s*[,·~]|재학)"
    r"|[(（][^()（）]*(?:포함|가능|무관|선착순|전북대|구성원|제한\s*없음|재직자|등록\s*학기|차수별|초\S*고등부|국적\s*무관|\d\s*[명인])[^()（）]*[)）]|^\W*(?:아래|다음|세부|기타)?\s*(?:신청|지원|참가|참여|모집|교육)?\s*(?:대\s*상|자\s*격|요\s*건)\s*(?=[:：(（|]|$)"
    r"|^[^.:：※*\n]*?관심\s*(?:이\s*)?(?:있는|있으신|있고)|\S*\s*(?:프로그램|채용|취업|교육)?\s*(?:참여|지원|취업)[를을]\s*(?:희망|원)하는|.*우대\s*(?:\(.*\))?\s*$"
    r"|(?:등록\s*(?:학기\s*)?)?[\d~∼～\-]+\s*학기(?:\s*(?:이상|이내|기준))?|20\d\d\s*(?:학?년도?)?|[1-4,·ㆍ~∼～\-\s]*학년|\d+\s*(?:여\s*)?(?:명|팀|인|개\s*팀)"
)
_PLAIN_WORD = re.compile(
    r"(?:대학원|대학교|대학|학부|재학|휴학|복학|졸업|수료|수강|편입|유학|신입|재적|학교|본교|교내|교외|우리|국내|전국|전체|소속|현재|일반|모든|모두|정규|전북대학교|전북대|전|각|및|또는|혹은|등|중|총|약|단"
    r"|대한민국|국민|시민|도민|지역주민|주민|구성원|교직원|교수|교원|직원|청년|학생|학우|학년|참여|참가|신청|지원|이수|희망|원|사용|모집|선발|응모|인원|정원|선착순|마감|기관|기준|예정|유예|과정|개인|팀|단체|누구|누구나|나|대상|자격|요건|성인|사용자|신청일|공고일|등록|소재|국적|가진|소지|공통|단위|참고|안내|사항|세부|차수별|회차별|선발계획"
    r"|제한|없음|무관|가능|포함|해당|이상|이하|이내|내외|최대|최소|정도|있는|하는|인)+(?:들|생|자|인|하는|하시는|한|된|에서|이면|이라면|이거나|합니다|함|으로|로|의|에|을|를|은|는|이|가|과|와|도|만|나)*"
)


def _unread(line: str) -> bool:
    """값으로 읽지 못한 낱말이 남아 있는가."""
    words = re.findall(r"[가-힣A-Za-z]{2,}", _PLAIN.sub(" ", _HARMLESS.sub(" ", line)))
    return any(not _PLAIN_WORD.fullmatch(word) for word in words)


def _who_blocks(text: str) -> list[str]:
    """'모집대상'과 거기에 딸린 조건, 제외 대상을 한 덩어리로 읽는다."""
    # PDF에서는 글머리표가 따로 떨어진 줄이 되기도 한다.
    lines = re.sub(r"^([ \t]*[□○◦❍▪·•-])[ \t]*\n(?=\s*\S)", r"\1 ", text, flags=re.M).splitlines()
    blocks, used = [], -1
    for index, line in enumerate(lines):
        label = _WHO.search(line)
        if index <= used or not label or label.start() > 24 or _NOT_WHO.search(line[: label.end()]):
            continue
        if re.match(r"[가-힣]", line[label.end() : label.end() + 1]):
            continue
        value = _after(line, label)
        if re.match(r"[가-힣]+(?:에게|을|를)\s", value):  # '… 모집 대상 신입생에게 기회를 …' 같은 문장
            value = line.strip()
        if re.match(r"\W*(?:본선|결선|안내|전달|발송)", value):
            continue
        block = [value] if len(value) >= 4 or _PERSON.search(value) else []
        listing = not block  # '모집대상' 아래에 조건을 줄마다 적은 경우
        for following in lines[index + 1 : index + 10]:
            if _NEXT_LABEL.search(following):
                break
            listing |= bool(block and re.search(r"아래|다음", block[-1]))
            under = re.match(r"\s*[․‧∙·]\s*(?=\S)", following) and not re.match(r"\s*[․‧∙·]", line) and _PERSON.search(following)
            attached = under or re.match(r"\s*[(（※*]", following) or _OUT_HEAD.search(following) or block and re.search(r"(?:[자고]나|및|또는|,)\s*$", block[-1])
            item = listing and re.match(r"\s*(?:\d{1,2}\)|[-•·․◦○❍▪]|[①-⑩]|[가-하]\.)", following)
            if block and not attached and not item:
                break
            listing |= bool(_OUT_HEAD.search(following))
            block.append(following.strip())
            used = index + len(block)
        if any(_PERSON.search(part) for part in block):
            blocks.append((not re.search(r"[모수지참신공응]", label.group(0)), "\n".join(block)))
    # '모집대상'처럼 신청하는 사람임이 분명한 이름을 그냥 '대상'보다 먼저 쓴다.
    blocks = [block for _, block in sorted(blocks, key=lambda b: b[0])]
    apart = _OUT_HEAD_LINE.search("\n".join(lines))
    if blocks and apart and not _OUT_HEAD.search(blocks[0]):  # '■ 제외대상'이 떨어져 적힌 경우
        rest = "\n".join(lines)[apart.start() :].splitlines()
        end = next((i for i, line in enumerate(rest[1:7], 1) if not line.strip() or _NEXT_LABEL.search(line) or re.match(r"\s*[■□◆▶○❍●]", line)), min(len(rest), 7))
        blocks[0] += "\n제외 대상: " + " ".join([rest[0][apart.end() - apart.start() :].strip(" :：|"), *(x.strip() for x in rest[1:end])])
    return blocks


def _grade_lines(text: str) -> list[str]:
    """표 머리글 때문에 이름 바로 옆에 대상이 없을 때 학년이 적힌 줄을 찾는다."""
    lines = text.splitlines()
    if len({line.strip() for line in lines if re.fullmatch(r"\s*[1-4]\s*학년\s*", line)}) > 1:
        return []  # 학년별로 나눈 안내표는 신청 대상이 아니다.
    return [
        f"{line}\n{after}" if re.match(r"\s*[(（]", after) else line for line, after in zip(lines, [*lines[1:], ""])
        if len(line) < 60 and "□" not in line[1:] and re.search(r"[1-4]\s*학년\s*(?:학부생|재학생|이상|대상|$)", line)
    ]


def _eligibility(sources: list[Source]) -> Eligibility:
    for read in (_who_blocks, _grade_lines):
        found = [parse_eligibility(blocks[0]) for s in sources[1:] if (blocks := read(s.text))]
        if found:
            # 포스터에는 없고 붙임에만 적힌 제외 대상도 알려준다.
            first, same = found[0], [e for e in found if e.grades == found[0].grades]
            first.exclude_extra_semester = any(e.exclude_extra_semester for e in same)
            first.exclude_graduating = any(e.exclude_graduating for e in same)
            for line in "\n".join(s.text for s in sources[1:]).splitlines():
                if first.grades and not first.if_short and not _grades(line) <= set(first.grades) and re.search(r"학년.{0,50}(?:신청|참여|지원)\s*가능", line):
                    first.if_short = line.strip(" -•·○✓※*")[:120]
            # 추가 모집 제목에 '1,2학년도 신청 가능'이라고 넓혀 적기도 한다.
            wider = re.search(r"([1-4](?:\s*[,·~]\s*[1-4])*\s*학년)도?\s*(?:신청|참여|지원)\s*가능", sources[0].text)
            if first.grades and wider:
                first.grades = sorted({*first.grades, *_grades(wider[1])})
            return first
    return Eligibility()


def _grades(text: str) -> set[int]:
    grades: set[int] = set()
    for match in re.finditer(r"([1-4](?:\s*(?:학년)?\s*[,·ㆍ/~∼～\-]\s*[1-4])*)\s*학년(?!도)\s*(이상|부터)?", text):
        numbers = [int(n) for n in re.findall(r"[1-4]", match.group(1))]
        if match.group(2):
            grades.update(range(min(numbers), 5))
        elif re.search(r"[~∼～\-]", match.group(1)):
            grades.update(range(min(numbers), max(numbers) + 1))
        else:
            grades.update(numbers)
    return grades


def _split_excluded(text: str) -> tuple[str, str]:
    """신청할 수 있는 사람과 없는 사람을 나눈다. 예: '재학생(휴학생 제외)', '제외 대상 | 휴학생'"""
    out: list[str] = []

    def take(match: re.Match) -> str:
        whole = match.group(0)
        among = re.match(r"\W*([가-힣 ]{0,8}(?:재학생|학생|학부생))\s*중\s", whole)
        if among:
            whole = whole[among.end() :]
        parts = whole.split(",")
        kept = [p for p in parts if re.search(r"가능", p) and not re.search(_OUT, p)]
        out.append(",".join(p for p in parts if p not in kept))
        return " " + "\n".join(([among[1]] if among else []) + kept)

    text = re.sub(rf"[(（][^()（）]*(?:{_OUT})[^()（）]*[)）]", take, text)
    head = _OUT_HEAD.search(text)
    if head:
        out.append(text[head.end() :])
        text = text[: head.start()]
    text = re.sub(rf"(?:※|\*|\||(?<!\S)단,|(?<=학생)\s중\s|(?<=학생),|^)[^※*|\n]*?(?:{_OUT})[^※*|\n]*", take, text, flags=re.M)
    return re.sub(r"[(（]\s*[)）]", "", text), " / ".join(" ".join(part.split()).strip(" ()（）※*|") for part in out if part.strip())


def parse_eligibility(text: str) -> Eligibility:
    """줄마다 조건 하나로 읽는다. 값으로 읽지 못한 조건은 other에 그대로 남겨 학생에게 보여준다."""
    quote = " / ".join(line.strip() for line in text.splitlines() if line.strip())
    short = re.search(r"[^(（)）※\n]*미달\s*시[^)）※\n]*", text)
    rest, excluded = _split_excluded(re.sub(r"졸업\s*불가(?!자)", "", text.replace(short.group(0), "") if short else text))
    lines = [line for line in rest.splitlines() if re.search(r"[가-힣]", line)]
    people = [_grades(line) for line in lines if re.search(r"학생\s*(?:[*(（※]|$)", line)]
    # '신청자가 많으면 3, 4학년 우선'은 뽑는 순서일 뿐 다른 학년도 신청할 수 있다.
    found = [g for line in lines if not _PRIORITY.search(line) and (g := _grades(line))]
    # '1) 전공: 2학년 이상 2) 융합: 1학년'처럼 갈래마다 다르면 학년으로 제외하지 않는다.
    mixed = len({tuple(g) for g in found}) > 1 or bool(found) and len(people) > 1 and set() in people
    mixed |= bool(re.search(r"(?:전공|학과)\s*[(（][^)）]*학년[^)）]*[)）]\s*,", rest))
    grades = set() if mixed or _ALL_GRADES.search(rest) else set().union(*found)
    if not grades and "신입생" in rest and not re.search(r"재학생|편입|대학원|모든", rest):
        grades = {1}
    out_grades = re.finditer(r"[1-4,·~\- ]*학년(?!\s*\d\s*학기)\s*(?:학생|재학생)?\s*(?:은|는)?\s*(?:제외|참여|신청|지원)", excluded)
    if gone := {g for match in out_grades for g in _grades(match.group(0))}:
        grades = (grades or {1, 2, 3, 4}) - gone
    span = re.search(r"(?<![\d\-])([1-8])\s*[~∼～\-]\s*([3-9])\s*학기", rest)
    least = re.search(r"([1-9])\s*학기\s*이상(?!\s*남)", rest)
    if least and re.search(r"잔여|졸업까지", rest[max(0, least.start() - 15) : least.start()]):
        least = None
    enrolled = re.search(r"재\s*학\s*생|재학\s*중", rest) and not _LEAVE.search(rest) or re.search(r"휴\s*학", excluded)

    # '대학원생 포함'은 학부생에게 조건이 아니지만 '대학원생 대상'은 조건이다.
    undergraduate = re.search(r"재\W*휴?\W*학생|학부|대학생|학년", re.sub(r"대학원\s*재학생", "", rest))
    skip = (r"대학원\s*재학생|대학원생?|" if undergraduate else "") + (r"참여\s*대학|" if "전북대" in rest else "") + r"$^"
    plain = lambda line: _HARMLESS.sub("", re.sub(skip, "", line))
    side = lambda line: re.match(r"\s*[※*]", line) and re.search(r"참고|참조|첨부|작성|소개|심사\s*후|추천할\s*수|잔여\s*좌석", line)
    other = [quote[:200]] if mixed else [
        line.strip(" -•·․◦○❍▪※*|:□✓\uf06d")[:120] for line in rest.splitlines() if (_SPECIAL.search(plain(line)) or _unread(re.sub(skip, "", line))) and not side(line)
    ]
    left = re.sub(r"휴\s*/?\s*학|초과\s*(?:학기|이수)|(?<!기)(?<!기 )수료|(?:조기\s*)?졸업|대학원|4\s*학년\s*2\s*학기|재학생|예정|유예|편입생?\s*(?:및\s*유학생\s*)?포함", "", excluded)
    if grades and 1 not in grades:
        left = re.sub(r"\d+\s*학번", "", left)
    if _SPECIAL.search(left) or re.search(r"참여자|수혜|재직|취업|창업자|소속", left):
        other.append(f"제외 대상: {excluded[:120]}" if re.search(_OUT, excluded[:120]) or not re.search(r"[어여]야\s*함", excluded) else excluded[:120])
    last_term = re.search(r"4\s*학년\s*2\s*학기", excluded)
    return Eligibility(
        found=True, grades=sorted(grades), if_short=short.group(0).strip(" ,") if short and grades else "",
        min_registered_semesters=int((least or span).group(1)) if least or span and span.group(1) != "1" else None,
        max_registered_semesters=7 if last_term else int(span.group(2)) if span else None,
        enrollment="enrolled" if enrolled else None,
        exclude_extra_semester=bool(re.search(r"초과\s*(?:학기|이수)", excluded)),
        exclude_graduating=bool(re.search(r"졸업(?!\s*(?:학점|요건))|(?<!기)(?<!기 )수료", excluded)) and not re.search(r"졸업\s*자?\s*예정", rest),
        other=list(dict.fromkeys(other))[:5], quote=quote[:300],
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
            if re.search(r"대\s*상|인\s*원|정\s*원|모\s*집", line[:30]) and not re.search(r"대기|심사|시상|상장|상금|증서|결선|\d\s*인\s*1\s*팀|팀\s*당|조\s*당", line):
                found = re.search(r"(?<!\d)([1-9]\d{0,3})\s*명(?!\s*이상)", line)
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
    if len(sessions) > 1:
        offering.attendance_rule = _choice(quote)


def _choice(text: str) -> str:
    """1차, 2차처럼 골라 듣는 시간인지, 1일차, 2일차처럼 모두 참여하는 시간인지."""
    if re.search(r"\d\s*(?:일차|회기|차시|박|일간)|매주|집결|합숙|총\s*\d+\s*[일회]", text):
        return "all"
    if len(set(re.findall(r"(?<!\d)(\d{1,2})\s*차(?![시가-힣])", text))) > 1 or re.search(r"혹은|또는|중\s*(?:1일|하루|택)", text):
        return "choose_one"
    return "unknown"


_REST = re.compile(r"점심|중식|석식|휴식|오찬|등록|접수")


def parse_sessions(lines: list[str], posted: date) -> tuple[list[Session], str, date | None]:
    """활동 날짜 목록과 확실한 정도, 마지막 날을 돌려준다."""
    sessions: list[Session] = []
    last: date | None = None
    state = "stated"
    read = [_line_sessions(line, posted) for line in lines]
    exact = any(s.start for found, _, _ in read for s in found)
    for found, sure, end in read:
        if sure is None:
            continue
        # 다른 줄에 날마다 시각이 적혀 있으면 '17일~24일'에서 어림한 날은 쓰지 않는다.
        if sure == "inferred" and exact and not any(s.start for s in found):
            found, sure = [], "stated" if all(end >= s.date for f, _, _ in read for s in f if s.start) else "check"
        sessions += found
        state = min(state, sure, key=("check", "inferred", "stated").index)
        last = max(filter(None, [last, end]), default=None)
    unique = {(s.date, s.start, s.end): s for s in sessions}
    # 같은 날이 시각과 함께 한 번 더 적혀 있으면 시각이 있는 쪽만, 끝까지 적혀 있으면 그쪽만 남긴다.
    timed = {s.date for s in unique.values() if s.start or s.end}
    whole = {(s.date, s.start) for s in unique.values() if s.end}
    kept = [s for s in unique.values() if (s.start or s.end or s.date not in timed) and (s.end or (s.date, s.start) not in whole)]
    return sorted(kept, key=lambda s: (s.date, s.start or time(0))), state if lines else "missing", last


def _line_sessions(line: str, posted: date) -> tuple[list[Session], str | None, date | None]:
    """한 줄의 (활동 날짜, 확실한 정도, 마지막 날). 날짜가 없으면 확실한 정도가 None."""
    clocks = [c for c in kdate.find_clocks(line) if not _REST.search(line[c.until : c.until + 8])]
    # '1. 12.(화) 14:00~16:00'의 물결표는 기간이 아니라 시간이다.
    plain = line
    for clock in kdate.find_clocks(line):
        plain = plain[: clock.at] + " " * (clock.until - clock.at) + plain[clock.until :]
    moments = kdate.find_moments(plain, posted)
    if not moments:
        months = kdate.find_months(plain, posted)
        return [], "check" if months else None, months and months[1]
    state = "stated" if all(m.weekday_ok for m in moments) else "check"
    spans = _spans(plain, moments)
    if spans is None:
        # '~ 2월 28일까지'처럼 한쪽만 알면 언제 활동하는지 정할 수 없다.
        windows = [w for w in kdate.find_windows(plain, posted) if w.closes]
        return [], "check", windows[-1].closes.day if windows else None
    weekly = kdate.weekly_days(line)
    sessions: list[Session] = []
    for number, (first, final) in enumerate(spans):
        until = spans[number + 1][0].start if number + 1 < len(spans) else len(line)
        mine = [c for c in clocks if first.start <= c.at < until]
        if not mine and len(spans) > 1 and all(c.at > spans[-1][0].start for c in clocks):
            mine = clocks  # '3.20.(금) / 3.27.(금) 13:00-17:00'은 모든 날의 시간이다.
        elif not mine and number == 0:
            mine = [c for c in clocks if c.at < first.start]
        stay = re.search(r"\d\s*박(?![가-힣])", line)
        days, sure = _days(first.day, final.day, list(range(7)) if stay and not weekly else weekly)
        state = min(state, sure, key=("check", "inferred", "stated").index)
        if mine:
            sessions += [Session(date=d, start=c.start, end=c.end) for d in days for c in mine]
            # '매주 금요일 10:00~12:00, 13:00~15:00'은 어느 반인지에 따라 시간이 다르다.
            state = "check" if weekly and len(mine) > 1 else state
        else:
            sessions += _whole_days(days, first, final, line)
    end = max(m.day for m in moments)
    count = re.search(r"총\s*(\d{1,2})\s*(?:일|회기?|차시|차)(?![가-힣])|\(\s*(\d{1,2})\s*일간\s*\)", line)
    if count and sessions:
        if int(count[1] or count[2]) not in (len({s.date for s in sessions}), len(sessions)):
            state = "check"
        elif state == "inferred":
            state = "stated"
    return sessions, state, end


def _spans(text: str, moments: list[kdate.Moment]) -> list[tuple[kdate.Moment, kdate.Moment]] | None:
    """날짜를 (첫날, 끝날)로 묶는다. 끝이나 시작이 없는 기간이 있으면 None."""
    found, index = [], 0
    while index < len(moments):
        first = moments[index]
        following = moments[index + 1] if index + 1 < len(moments) else None
        between = text[first.end : following.start] if following else ""
        between = "~" if re.fullmatch(r"\s*[-–]\s*", between) and following.day > first.day else between
        if following and re.fullmatch(rf"[\s,]*(?:부터\s*{kdate.WAVE}?|{kdate.WAVE})\s*", between):
            found.append((first, following))
            index += 2
            continue
        # 시작 시각만 적은 '12:30 ~'은 하루짜리 활동이다.
        if not first.clock and re.match(r"\s*(?:부터|[~∼～])", text[first.end :]) or re.search(r"[~∼～]\s*$|이후\s*$", text[: first.start]) or re.match(r"\s*까지", text[first.end :]):
            return None
        found.append((first, first))
        index += 1
    return found


def _days(first: date, last: date, weekly: list[int]) -> tuple[list[date], str]:
    if first == last:
        return [first], "stated"
    if weekly:
        days = kdate.days_between(first, last, weekly)
    elif (last - first).days <= 7:
        days = kdate.days_between(first, last)
        if len(days) > 3:
            return [d for d in days if d.weekday() < 5], "inferred"
    else:
        days = []
    # 긴 기간만 있고 요일을 모르면 어느 날에 있는지 알 수 없다.
    return days, "stated" if days else "check"


def _whole_days(days: list[date], first: kdate.Moment, last: kdate.Moment, line: str) -> list[Session]:
    """시간대가 없는 날. 시작 시각은 첫날에, 끝 시각은 끝날에만 붙인다."""
    sessions = [Session(date=d) for d in days]
    if first is last:
        if first.clock:
            leaves = re.match(r"\s*(?:해산|종료|까지)", line[first.end :])
            sessions[0].start, sessions[0].end = (None, first.clock) if leaves else (first.clock, None)
    elif sessions:
        sessions[0].start = first.clock
        sessions[-1].end = last.clock
    return sessions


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
        numbers = [v for _, v in _point_clauses(draft.points.quote)]
        if not numbers and not _PRIZE.search(draft.points.quote):
            numbers = [float(n) for n in re.findall(r"\d+", draft.points.quote)]
        try:
            claimed = float(re.sub(r"[^\d.]", "", draft.points.value))
        except ValueError:
            claimed = None
        ok = claimed is not None and claimed in numbers and source_of(draft.points.quote)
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
    offering.closed = offering.closed or _closed_title(notice.title)
    offering.belt_tags = sorted(set(_BELTS.findall(notice.title.upper()))) if re.search(r"belt|벨트|필수|선택", notice.title, re.I) else []
    offering.activity_code, offering.code_basis = classify(notice, offering)
    points, fixed = offering.claimed_points, activity_points(offering.activity_code)
    sure = offering.code_basis in ("stated", "rule")
    if fixed and points.value is not None and points.state == "check" and offering.extracted_by == "rules":
        points = offering.claimed_points = _points([s for s in bundle.sources if not _is_form(s)], fixed)
        if sure and points.value == fixed and "여러" in points.note:
            points.state = "stated"
    if points.value is None and sure:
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
    limited = _FOR_FOREIGN.search(notice.title)
    if limited and not _WITH_FOREIGN.search(notice.title) and not any("유학생" in o or "외국인" in o for o in offering.eligibility.other):
        offering.eligibility.other.append("외국인 유학생 대상")
    offering.warnings = _warnings(offering, bundle)
    offering.to_confirm = _to_confirm(offering, bundle)
    return offering


# 대상 칸 없이 제목에만 적기도 한다. 유학생을 돕는 활동은 누구나 할 수 있다.
_FOR_FOREIGN = re.compile(r"외국인|유학생")
_WITH_FOREIGN = re.compile(r"멘토|튜터|버디|도우미|서포터|교류|내국인|재학생")


def _closed_title(title: str) -> bool:
    """앞이나 뒤에 붙은 '[마감]'과 '조기 마감 안내'. 추가 모집을 알리는 공지는 뺀다."""
    mark = r"[(\[（]\s*(?:모집\s*|접수\s*|신청\s*)?(?:조기\s*)?마감(?:됨)?\s*[)\]）]"
    if re.match(rf"\s*{mark}", title) or re.search(rf"{mark}\s*$", title):
        return True
    return bool(re.search(r"조기\s*(?:마감|종료)", title)) and not re.search(r"(?:추가|예비).{0,8}(?:모집|신청)", title)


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


_PAPER = r"(?:신청서|지원서|동의서|계획서|보고서|확인서|서약서|증명서|추천서|소개서|의견서|설계서|제안서|기획서|이력서|원서|성적표|포트폴리오|사본|신분증|명단|엑셀\s*파일|증빙\s*(?:서류|자료)|내역서|활동\s*내역)"
_DOCUMENT = re.compile(r"(?<![가-힣A-Za-z0-9])(?:[가-힣A-Za-z0-9]{1,20}[·ㆍ ]{0,2}){0,2}?[가-힣A-Za-z0-9]{0,20}?(?:신청서|동의서|계획서|보고서|확인서|서약서|증명서|추천서|성적표|통장\s*사본)(?!류)")
_LIST = re.compile(r"^\W*(?:\d[.)]|[가-하]\.)?[\s(]*(?:제\s*출|구\s*비|접\s*수)\s*서\s*류(?!\s*(?:미비|양식|제출|를|가|는|및))")
_LIST_NOISE = re.compile(r"^(?:.{0,4}|\W*서식.{0,6}|.*(?:번호|제\s*출\s*서\s*류|신청서류|참고내용).{0,8}|[(（].*[)）])$")
_LATER = re.compile(r"종료|수료|이수\s*[후증]|(?:참여|이용|시청)\s*(?:후|및)|시상|선정(?:된|자)|결과|포인트\s*신청|\d\s*단계|소감문|정산")


def _paper(text: str) -> str:
    """'① 참가 신청서 1부(서식 1)' → '참가 신청서'. 서류 이름이 아니면 빈 문자열."""
    text = re.sub(r"[(（\[【<][^)）\]】>]*[)）\]】>]", "", text)
    text = re.sub(r"^(?:[\W①-⑳ㆍ]|\d{1,2}[.)]|붙임의|[가-하]\.\s)+", "", text)
    match = re.match(rf"(.{{0,40}}{_PAPER})(?=\s*(?:\d+\s*[부매장]|각|외|양식|서식|작성|$|[,.·:/]))", text)
    return match.group(1).strip() if match and not re.search(r"[을를]\s|바랍|하여|따라", match.group(1)) else ""


def _document_list(text: str) -> list[str]:
    """'제출서류' 아래에 한 줄씩, 또는 쉼표와 번호로 이어 적은 서류 이름."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        head = _LIST.match(line)
        if not head:
            continue
        names: list[str] = []
        for number, row in enumerate([line[head.end() :], *lines[index + 1 : index + 40]]):
            found = [name for piece in re.split(r"[,，;](?![^(（]*[)）])|(?=[①-⑳])", row) if (name := _paper(piece))]
            names += found
            if number and not found and not _LIST_NOISE.match(row.strip()) and not re.match(r"\s*[※*-]", row):
                break
        if names:
            return names
    return []


def _documents(notice: Notice, bundle: Bundle) -> list[RequiredDocument]:
    found: dict[str, RequiredDocument] = {}

    def add(name: str, later: object = None) -> None:
        later = later or re.search(r"결과\s*보고서|(?:참여|참석|이수|수료)\s*확인서|정산", name)
        found.setdefault(squash(name), RequiredDocument(name=name, phase="after_apply" if later else "at_apply"))

    listed = next((names for s in bundle.sources[1:] if not _is_form(s) and (names := _document_list(s.text))), [])
    for name in listed:
        add(name)
    for source in bundle.sources:
        if source.kind not in ("body", "poster"):
            continue
        for line in source.text.splitlines():
            later = _LATER.search(line)
            if not re.search(r"제출|작성|서류|붙임|첨부|양식|서식", line):
                continue
            for match in _DOCUMENT.finditer(line):
                name = re.sub(r"^(?:및|의|후|붙임|첨부|제출|서류|작성|또는|를|을|하여|시|안내문|양식\d?|\d*학?기|\d+|\S+(?:에|로|의|된|한|후))(?:[\s,·ㆍ]+(?:및\s+)?|(?=\s))", "", match.group(0)).strip(" ,·ㆍ")
                name = re.sub(r"^(?:후|및)\s+", "", name)
                name = re.sub(r"^.*(?:하여|통한|\s의|[^\s]고|\s[시후])\s+", "", name)
                if re.search(r"강의|수업|운영", name) or len(name) < 3:
                    continue
                if listed and any(set(re.findall(_PAPER, name)) <= set(re.findall(_PAPER, doc.name)) for doc in found.values()):
                    continue
                add(name, later)
    for attachment in notice.attachments:
        stem = re.sub(r"\.[A-Za-z]+$", "", attachment.name)
        if re.search(r"신청서|동의서|서약서|지원서|양식|서식", stem) and not re.search(r"작성\s*예시|강의", stem):
            name = re.sub(r"^(?:붙임|첨부|서식)?\s*\d{0,2}[.)\]\s-]+(?=\D|20)|_", " ", stem).strip()
            kinds = set(re.findall(_PAPER, name))
            if listed and all(any(k in d.name for d in found.values()) for k in kinds):
                continue
            if not any(squash(d.name) in squash(name) for d in found.values()):
                add(name)
    names = list(found)
    fixed = set(map(squash, listed))  # '성적증명서'와 '공인 어학성적 증명서'가 따로 적힌 목록은 그대로 둔다.
    return [doc for key, doc in found.items() if key in fixed or not any(key != n and key in n for n in names)][:10]


def _attendance(offering: Offering, bundle: Bundle) -> str:
    if offering.activity_code in ("CONTEST_JOIN", "SURVEY"):
        return "none"
    # 증빙서류나 공모분야를 고르라는 '택1'은 참여 방식이 아니다.
    lines = [line for s in bundle.sources if not _is_form(s) for line in s.text.splitlines()]
    picks = r"(?<![가-힣])택\s?1(?!\d)|택일|중\s*(?:하나|1개|1일|택일)를?\s*선택"
    if any(re.search(r"원하는\s*(?:날짜|회차|시간)", x) or re.search(picks, x) and re.search(r"회차|차수|날짜|일시|일정|시간|요일|분반", x) for x in lines):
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


# 앞머리 괄호는 부서나 말머리라서 이름에서 뺀다. 채용 행사는 어느 회사인지가 활동을 가르므로 회사 이름을 남긴다.
_NOT_FIRM = re.compile(r"BELT|벨트|(?:과|부|처|팀|단|센터|본부|대학교?|대학원)$|사업단|센터|모집|안내|공지|마감|연장|홍보|필수|선택|채용|취업|탐방|대상|D\s*-|\d", re.I)
_WHEN = r"[~～∼\-]\s*'?(?:\d{2,4}\s*[.년]\s*)?\d{1,2}\s*[./월]\s*\d{1,2}"
_TITLE_NOISE = re.compile(
    rf"D\s*-\s*(?:\d+|day)\b!*|[★☆◆■●▶*​]+|//.*$|/\s*큰사람\s*포인트.*$"
    rf"|[(（]\s*(?:신청\s*)?(?:{_WHEN}|[^()（）]*(?:기한|기간)\s*연장|추가\s*모집|마지막\s*차수)(?:[^()（）]|[(（][^()（）]*[)）])*[)）]?"
    r"|(?:(?:신청|접수|모집|운영)\s*)?(?:기한|기간)\s*(?:재)?연장|\d+\s*명\s*추가\s*모집|재\s*안내|_\s*(?:졸업생|휴학생|전\s*학년)도?\s*(?:참여|신청)\s*가능"
    r"|(?<=안내|모집|공고)\s*[(（](?![^)）]*(?:\d\s*[차기회월./]|특강))[^()（）]*[)）]\s*$", re.I)


def clean_title(title: str) -> str:
    name = _TITLE_NOISE.sub(" ", title)
    while (head := re.match(r"^\s*(?:\[([^\]]*)\]|【([^】]*)】|\(([^)]*)\))\s*(?=\S)", name)) and (
        not re.search(r"채용\s*(?:설명회|상담회)|인턴", name) or _NOT_FIRM.search((head[1] or head[2] or head[3] or "안내").strip())
    ):
        name = name[head.end() :]
    name = re.sub(r"[(（](?![^)）]*\d\s*[차기회])[^()（）]*(?:포인트|까지|접수|신청|간식|제공|마감|무료)[^()（）]*(?:\([^()]*\)[^()]*)?[)）]", "", name)
    name = re.sub(r"[(（]\s*[)）]", "", name)
    name = re.sub(r"\s+", " ", name).strip(" -:·_")
    tail = r"\s*(?:(?:참여자?|참가자?|참가\s*학생|수강생|교육생)\s*)?(?:추가\s*(?:인원\s*)?)?(?:모집|선발|참여|참가|(?:사전\s*)?신청|운영|개최|연장|이수\s*방법)?\s*(?:재?안내|공고|공지|요청|모집|알림)$"
    name = re.sub(tail, "", name).strip(" -:·_") or name
    return re.sub(r"\s*(?:일정|개최|운영|참여)?\s*및$|(?<=회)\s*일정$", "", name) or name


def words(name: str) -> str:
    """재공지마다 달라지는 '재안내', '추가모집', '조기 종료' 같은 말을 뺀 이름."""
    return re.sub(
        r"재\s*안내|재\s*공지|추가\s*(?:인원\s*)?(?:모집|신청|접수)|조기\s*(?:종료|마감)|취소|폐강|연기|변경|정정|안내|모집|신청|참여자?|수강생|교육생|선발|연장|공고|알림|요청"
        r"|(?<!\S)(?:일정|시행|접수|개최|및)(?!\S)", "", name)


def program_key(notice: Notice, part: str) -> str:
    """재공지에서도 같은 값이 나오도록 만든다. 연도, 학기, 차수가 다르면 다른 값이다."""
    stem = re.sub(r"[^0-9A-Za-z가-힣]", "", words(clean_title(notice.title)))
    part = re.sub(r"[^0-9A-Za-z가-힣]", "", part)
    office = re.sub(r"\s", "", notice.department)
    return hashlib.sha256(f"{office}|{stem}|{part}".encode()).hexdigest()[:16]
