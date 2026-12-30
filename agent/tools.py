"""에이전트가 쓰는 도구 (M6).

모델은 무엇을 읽고 찾을지만 고른다. 점수, 날짜, 자격, 추천 여부는 도구 안의 코드가 정한다.
모델이 저장이나 알림을 직접 부르는 도구는 없다. 조사가 끝나면 runner가 코드로 처리한다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal, Protocol

from pydantic import ValidationError

from .contracts import CalendarEvent, JumpSnapshot, MatchResult, Model, Notice, Notification, Offering, Student
from .extract import Extraction, clean_title, extract, thin
from .llm import NoticeModel, ToolSpec
from .match import judge
from .requirements import requirement_status
from .sources import MAX_ATTACHMENTS, Loader, read_material
from .tasks import MemoryStore, TaskStore

SHOWN = 6000  # 모델에게 한 번에 보여주는 글자 수. 추출은 전체 글로 한다.
SEARCH_DAYS = 30


class Services(TaskStore, Protocol):
    """담당 B가 구현한다."""

    def search_notices(self, query: str, since: date) -> list[Notice]: ...

    def upsert_calendar_event(self, event: CalendarEvent) -> None: ...

    def delete_calendar_event(self, event_key: str) -> None:
        """없는 event_key면 아무것도 하지 않는다."""

    def send_notification(self, notification: Notification) -> bool:
        """이미 보낸 notify_key거나, 보낸 알림의 covers에 있던 키면 보내지 않고 False."""


class MemoryServices(MemoryStore):
    """테스트와 시연에 쓴다."""

    def __init__(self, notices: list[Notice] = ()) -> None:
        super().__init__()
        self.notices = list(notices)
        self.events: dict[str, CalendarEvent] = {}
        self.sent: dict[str, Notification] = {}
        self.covered: set[str] = set()

    def search_notices(self, query: str, since: date) -> list[Notice]:
        scored = [(alike(query, n.title), n) for n in self.notices if n.posted_at >= since]
        return [n for score, n in sorted(scored, key=lambda x: (-x[0], -x[1].posted_at.toordinal())) if score >= 0.3]

    def upsert_calendar_event(self, event: CalendarEvent) -> None:
        self.events[event.event_key] = event

    def delete_calendar_event(self, event_key: str) -> None:
        self.events.pop(event_key, None)

    def send_notification(self, notification: Notification) -> bool:
        if notification.notify_key in self.sent or notification.notify_key in self.covered:
            return False
        self.sent[notification.notify_key] = notification
        self.covered.update(notification.covers)
        return True


def alike(query: str, title: str) -> float:
    """query의 두 글자 묶음이 title에 얼마나 들어 있는지. 0~1."""
    pairs = lambda text: {text[i:i + 2] for i in range(len(text) - 1)}
    want, have = (pairs(re.sub(r"[^0-9A-Za-z가-힣]", "", t)) for t in (query, title))
    return len(want & have) / len(want) if want else 0.0


# --- 도구 입력 -------------------------------------------------------------


class _Why(Model):
    why: str


class _Read(_Why):
    number: int


class _Search(_Why):
    query: str


class _Open(_Why):
    notice_id: str


class _Finish(_Why):
    result: Literal["done", "not_activity"]


_TOOLS: dict[str, tuple[type[_Why], str]] = {
    "read_poster": (_Read, "포스터 이미지 하나를 읽어 글로 돌려준다. number는 목록에 적힌 번호다."),
    "read_attachment": (_Read, "첨부파일 하나를 읽어 글로 돌려준다. number는 목록에 적힌 번호다."),
    "search_notices": (
        _Search,
        "최근 교내공지를 제목으로 찾는다. 지금 공지에 내용이 없거나 로그인이 필요할 때 같은 프로그램의 공지를 찾는 데 쓴다. "
        "query에는 프로그램 이름의 핵심 낱말을 넣는다.",
    ),
    "open_notice": (
        _Open,
        "search_notices로 찾은 공지로 옮겨 간다. 이후의 도구는 옮겨 간 공지를 대상으로 한다. "
        "같은 프로그램이 확실할 때만 쓴다.",
    ),
    "extract_notice": (
        _Why,
        "지금까지 읽은 글에서 신청 기간, 점수, 대상, 일정을 뽑고 검증한다. 찾지 못한 항목과 읽지 않은 자료도 알려준다. "
        "새 자료를 읽은 뒤에는 다시 불러야 반영된다.",
    ),
    "check_students": (
        _Why,
        "뽑은 결과를 학생들의 남은 요건, 자격, 일정과 비교한다. 추천·확인 필요·제외 인원과, 무엇을 몰라서 판단하지 못했는지를 알려준다.",
    ),
    "finish": (
        _Finish,
        "조사를 끝낸다. 학생이 참여할 수 있는 활동이나 조사면 done, 결과 발표나 행정 안내처럼 참여할 것이 없으면 not_activity. "
        "저장과 알림은 이 다음에 프로그램이 처리한다.",
    ),
}
SPECS = [ToolSpec(name, text, args.model_json_schema()) for name, (args, text) in _TOOLS.items()]


# --- 도구 ------------------------------------------------------------------


class Refused(Exception):
    """도구를 쓸 수 없는 까닭. 모델에게 그대로 알려준다."""


@dataclass
class Material:
    kind: Literal["poster", "attachment"]
    number: int
    name: str
    url: str
    given: str | None  # 전에 읽어 둔 글
    text: str | None = None  # 이번 실행에서 연 글


class Desk:
    """공지 하나를 조사하는 동안의 상태와 도구."""

    def __init__(
        self, notice: Notice, people: list[tuple[Student, JumpSnapshot]], services: Services, now: datetime,
        load: Loader | None = None, model: NoticeModel | None = None, followed: Collection[str] = (),
    ) -> None:
        """followed는 학생이 이미 고른 활동의 program_key. 재공지면 바뀐 서류까지 끝까지 읽는다."""
        self.followed = followed
        self.people, self.services, self.now, self.load, self.model = people, services, now, load, model
        self.found: dict[str, Notice] = {}
        self.searched = self.moved = self.done = False
        self._sit(notice)

    def _sit(self, notice: Notice) -> None:
        self.notice = notice
        self.materials = [
            Material("poster", i, "포스터" if len(notice.images) == 1 else f"포스터 {i}", m.url, m.text)
            for i, m in enumerate(notice.images, 1)
        ] + [Material("attachment", i, m.name, m.url, m.text) for i, m in enumerate(notice.attachments, 1)]
        self.problems: list[str] = []
        self.extraction: Extraction | None = None
        self.checked: list[MatchResult] | None = None
        self._seen: set[str] = set()

    @property
    def unread(self) -> list[Material]:
        return [m for m in self.materials if m.text is None]

    @property
    def blank(self) -> bool:
        """제목 말고는 읽은 글이 없다. '포스터 참고'처럼 알맹이 없는 본문도 여기에 든다."""
        body = self.notice.body_text.strip()
        return (not body or bool(self.materials) and thin(self.notice.title, body)) and not any(m.text and m.text.strip() for m in self.materials)

    def use(self, name: str, values: dict) -> tuple[str, dict, str, str, bool]:
        """(모델에게 줄 결과, 확인한 입력, 까닭, 기록용 요약, 성공 여부)"""
        if name not in _TOOLS:
            return "없는 도구입니다.", {}, "", "없는 도구입니다.", False
        try:
            args = _TOOLS[name][0].model_validate(values)
        except ValidationError:
            return "입력 형식이 맞지 않습니다.", {}, "", "입력 형식이 맞지 않습니다.", False
        given = args.model_dump(exclude={"why"})
        try:
            content, summary = getattr(self, f"_{name}")(**given)
        except Refused as error:
            return str(error), given, args.why, str(error), False
        return content, given, args.why, summary, True

    def describe(self) -> str:
        """지금 공지의 겉모습. 학생 정보는 넣지 않는다."""
        n = self.notice
        lines = [f"공지 번호: {n.notice_id}", f"제목: {n.title}", f"부서: {n.department}", f"게시일: {n.posted_at}"]
        if n.body_status == "login_required":
            lines.append("상태: 로그인해야 본문을 볼 수 있음")
        for kind, label in (("poster", "포스터"), ("attachment", "첨부")):
            names = [f"{m.number}. {m.name}" for m in self.materials if m.kind == kind]
            if names:
                lines.append(f"{label}(아직 읽지 않음): " + " / ".join(names))
        return "\n".join(lines) + f"\n\n<공지>\n{_cut(n.body_text.strip()) or '(본문 없음)'}\n</공지>"

    # 읽기

    def _read(self, kind: str, number: int) -> tuple[str, str]:
        item = next((m for m in self.materials if (m.kind, m.number) == (kind, number)), None)
        if item is None:
            raise Refused("그 번호의 자료가 없습니다.")
        if item.text is not None:
            raise Refused("이미 읽은 자료입니다.")
        problems: list[str] = []
        if item.given is not None:
            item.text = item.given
        elif self.load is None:
            item.text, problems = "", [f"{item.name}: 파일을 내려받을 수 없습니다."]
        else:
            before = len(self._seen)
            item.text, problems = read_material(item.name, item.url, self.load, self.model, self._seen)
            if not item.text and not problems and len(self._seen) == before:
                return "이미 읽은 자료와 같은 파일입니다.", f"{item.name}: 이미 읽은 자료와 같음"
        self.problems += problems
        if not item.text.strip():
            if not problems:
                self.problems.append(f"{item.name}: 읽을 수 있는 글이 없습니다.")
            raise Refused(problems[0] if problems else self.problems[-1])
        self.extraction = self.checked = None
        note = f"\n\n{problems[0]}" if problems else ""
        return f"<공지>\n{_cut(item.text)}\n</공지>{note}", f"{item.name}: {len(item.text)}자를 읽음"

    def _read_poster(self, number: int) -> tuple[str, str]:
        return self._read("poster", number)

    def _read_attachment(self, number: int) -> tuple[str, str]:
        return self._read("attachment", number)

    # 다른 공지 찾기

    def _search_notices(self, query: str) -> tuple[str, str]:
        self.searched = True
        try:
            hits = self.services.search_notices(query, self.notice.posted_at - timedelta(days=SEARCH_DAYS))
        except Exception as error:  # B의 검색이 멈춰도 읽은 데까지는 처리한다.
            raise Refused(f"공지를 검색하지 못했습니다({type(error).__name__}).") from error
        hits = [n for n in hits if n.notice_id != self.notice.notice_id][:5]
        self.found.update({n.notice_id: n for n in hits})
        if not hits:
            return "찾은 공지가 없습니다.", "찾은 공지 없음"
        rows = [
            {"notice_id": n.notice_id, "title": n.title, "department": n.department, "posted_at": str(n.posted_at),
             "body": "로그인 필요" if n.body_status == "login_required" else "있음" if n.body_text.strip() else "없음"}
            for n in hits
        ]
        return _json(rows), f"{len(hits)}건 찾음: {hits[0].title}" + (" 외" if len(hits) > 1 else "")

    def _open_notice(self, notice_id: str) -> tuple[str, str]:
        if notice_id not in self.found:
            raise Refused("search_notices로 찾은 공지만 열 수 있습니다.")
        self._sit(self.found[notice_id])
        self.moved = True
        return self.describe(), f"공지 {notice_id}로 옮김"

    # 뽑기와 비교

    def _extract_notice(self) -> tuple[str, str]:
        texts = {(m.kind, m.number): m.text for m in self.materials}
        # 5개까지만 추출에 쓰므로 읽은 첨부를 앞에 둔다.
        files = [a.model_copy(update={"text": texts["attachment", i]}) for i, a in enumerate(self.notice.attachments, 1)]
        notice = self.notice.model_copy(update={
            "images": [m.model_copy(update={"text": texts["poster", i]}) for i, m in enumerate(self.notice.images, 1)],
            "attachments": sorted(files, key=lambda a: not a.text),
        })
        self.extraction, self.checked = extract(notice, model=self.model, problems=self.problems), None
        offerings = self.extraction.offerings
        rows = [
            {
                "name": o.name, "apply_close_at": _value(o.apply_close_at), "points": _value(o.claimed_points),
                "eligibility": o.eligibility.quote or None, "sessions": len(o.sessions), "belt_tags": o.belt_tags,
                "missing": missing(o),
            }
            for o in offerings
        ]
        view = {"kind": self.extraction.kind, "offerings": rows, "unread": [f"{m.kind} {m.number}: {m.name}" for m in self.unread]}
        lacks = sorted({name for o in offerings for name in missing(o)})
        summary = f"활동 {len(offerings)}개" + (f" · 모르는 것: {', '.join(lacks)}" if lacks else " · 핵심 정보 모두 확인") if offerings else "참여할 활동 없음"
        return _json(view), summary

    def _check_students(self) -> tuple[str, str]:
        if self.extraction is None:
            raise Refused("먼저 extract_notice로 정보를 뽑아야 합니다.")
        self.checked = [
            judge(student, snapshot, status, offering, self.now)
            for student, snapshot in self.people
            for status in [requirement_status(student, snapshot)]
            for offering in self.extraction.offerings
        ]
        rows, parts = [], []
        for offering in self.extraction.offerings:
            results = [m for m in self.checked if m.offering_id == offering.offering_id]
            counts = Counter("정보 부족" if self._undecided(m, offering) else _LABEL[m.verdict] for m in results)
            unknown = Counter(
                _CHECK[name] for m in results if m.verdict == "CHECK_NEEDED"
                for name, value in m.checks if value == "unknown"
            )
            rows.append({"name": offering.name, "students": counts, "could_not_judge": unknown})
            parts.append(f"{offering.name} {', '.join(f'{k} {v}명' for k, v in counts.items()) or '학생 없음'}")
        return _json(rows), " / ".join(parts) or "비교할 활동 없음"

    def _finish(self, result: str) -> tuple[str, str]:
        if self.extraction is None:
            raise Refused("extract_notice로 확인한 뒤에 끝낼 수 있습니다.")
        offerings = self.extraction.offerings
        if (not offerings or result == "not_activity") and self.blank and self.unread:
            raise Refused("아직 아무 자료도 읽지 않아 활동인지 알 수 없습니다.")
        if result == "not_activity":
            if any(o.claimed_points.value is not None or o.belt_tags for o in offerings):
                raise Refused("큰사람포인트나 벨트가 적힌 활동이라 건너뛸 수 없습니다.")
            self.extraction = self.extraction.model_copy(update={"offerings": []})
        elif offerings and self.checked is None:
            raise Refused("check_students로 학생과 비교한 뒤에 끝낼 수 있습니다.")
        elif self.worth_reading():
            names = ", ".join(m.name for m in self.unread[:MAX_ATTACHMENTS])
            why = "학생이 고른 활동의 재공지라 바뀐 내용을 모두 봐야 합니다" if not any(map(missing, offerings)) else "아직 모르는 정보가 있습니다"
            raise Refused(f"{why}. 읽지 않은 자료: {names}")
        self.done = True
        return "끝냈습니다.", "조사 끝"

    def worth_reading(self) -> bool:
        """더 읽으면 판단이 달라질 수 있는지. 아무에게도 맞지 않는 활동이면 더 읽지 않는다."""
        if not self.unread or not self.extraction:
            return False
        if any(o.program_key in self.followed for o in self.extraction.offerings):
            return True
        unsure = {o.offering_id: o for o in self.extraction.offerings if missing(o)}
        if not self.people:
            return bool(unsure)
        return any(
            m.verdict not in ("NOT_FIT", "CLOSED") or self._undecided(m, unsure[m.offering_id])
            for m in self.checked or [] if m.offering_id in unsure
        )

    def _undecided(self, match: MatchResult, offering: Offering) -> bool:
        """제외됐지만 포인트 안내가 아직 읽지 않은 자료에 있을 수 있는 경우."""
        checks = match.checks
        return (
            bool(self.unread) and match.verdict == "NOT_FIT" and "fail" not in (checks.eligibility, checks.schedule)
            and offering.activity_code == "UNKNOWN" and offering.claimed_points.value is None
        )


_LABEL = {"RECOMMEND": "추천", "CHECK_NEEDED": "확인 필요", "REFERENCE": "참고", "NOT_FIT": "제외", "CLOSED": "마감"}
_CHECK = {"requirement": "인정되는 항목이나 점수", "eligibility": "신청 대상", "schedule": "활동 일정", "deadline": "신청 마감"}


def missing(offering: Offering) -> list[str]:
    """추천하려면 있어야 하는데 확정하지 못한 정보."""
    if offering.cancelled:
        return []
    survey = offering.kind == "survey"
    found = {
        "신청 마감": offering.apply_close_at.confirmed or offering.closed,
        "큰사람포인트": offering.claimed_points.confirmed,
        "신청 대상": offering.eligibility.found or survey,
        "활동 일정": bool(offering.sessions) and offering.sessions_state != "check"
        or offering.attendance_rule == "none" or survey,
    }
    return [name for name, ok in found.items() if not ok]


def _value(item) -> dict | None:
    if item.value is None:
        return None
    return {"value": str(item.value), "confirmed": item.confirmed, "note": item.note}


def _cut(text: str) -> str:
    return text if len(text) <= SHOWN else f"{text[:SHOWN]}\n(뒤 {len(text) - SHOWN}자는 줄였습니다. 추출할 때는 전체를 씁니다.)"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


# --- 규칙으로 다음 도구 고르기 -----------------------------------------------


_FORM = re.compile(r"신청서|양식|서식|동의서|서약서|지원서")  # 안내문보다 나중에 읽는다.


def next_by_rule(desk: Desk) -> tuple[str, dict]:
    """AI 모델이 없거나 멈췄을 때 쓰는 정해진 순서."""
    empty = not desk.notice.body_text.strip()
    if empty and not desk.materials and not desk.moved:
        title = clean_title(desk.notice.title)
        if not desk.searched:
            return "search_notices", {"query": title, "why": "본문과 자료가 없어 같은 프로그램의 공지를 찾습니다."}
        best = max(desk.found.values(), key=lambda n: alike(title, n.title), default=None)
        if best and alike(title, best.title) >= 0.6:
            return "open_notice", {"notice_id": best.notice_id, "why": "제목이 거의 같은 공지입니다."}
    untouched = empty and len(desk.unread) == len(desk.materials)
    # 활동처럼 보이지 않아도 첨부에만 안내가 있을 수 있다.
    hidden = desk.extraction is not None and not desk.extraction.offerings and desk.extraction.kind != "result"
    if desk.unread and (untouched or hidden or desk.checked is not None and desk.worth_reading()):
        item = min(desk.unread, key=lambda m: bool(_FORM.search(m.name)))
        lacks = sorted({name for o in desk.extraction.offerings for name in missing(o)}) if desk.extraction else []
        why = "본문이 비어 있습니다." if untouched else f"{', '.join(lacks)} 정보를 찾지 못했습니다." if lacks else "활동 안내가 다른 자료에 있는지 확인합니다." if hidden else "학생이 고른 활동의 재공지라 바뀐 내용을 모두 확인합니다."
        return f"read_{item.kind}", {"number": item.number, "why": why}
    if desk.extraction is None:
        return "extract_notice", {"why": "읽은 글에서 신청 정보를 뽑습니다."}
    if desk.extraction.offerings and desk.checked is None:
        return "check_students", {"why": "도움이 되는 학생이 있는지 확인합니다."}
    return "finish", {"result": "done", "why": "더 읽어도 판단이 달라지지 않습니다." if desk.unread else "읽을 수 있는 자료를 모두 확인했습니다."}
