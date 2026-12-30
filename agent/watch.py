"""⑨ 공지 변경 추적. 이미 읽은 공지를 때에 맞춰 다시 확인한다.

- 원래 글이 고쳐졌으면 on_change에 넘긴다.
- 같은 활동이 새 글로 다시 올라왔으면 on_notice에 넘긴다. 학교 공지는 이쪽이 훨씬 많다.

공지를 열거나 글을 견주는 데는 AI를 쓰지 않는다. 바뀐 공지에서도 새로 올라온 파일만 다시 읽는다.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path

from .changes import URGENT
from .contracts import AgentRun, KstDatetime, Model, Notice, Notification, Offering
from .fetch import FetchError, allowed, load
from .llm import NoticeModel
from .notice_page import Listed, fingerprint, notice_url, open_board, open_notice
from .pipeline import same_title
from .runner import People, on_change, on_notice
from .sources import MAX_ATTACHMENTS, Loader, read_material
from .tasks import activity_end, by_program
from .tools import Services

OFTEN, SELDOM, SOON = timedelta(hours=1), timedelta(hours=6), timedelta(minutes=10)
MAX_TRIES = 3  # 바뀐 파일을 읽지 못하면 이만큼 다시 해 본 뒤 읽은 데까지로 판단한다.
GONE = timedelta(days=1)  # 이만큼 계속 열리지 않으면 고른 학생에게 알린다.
MAX_PAGES = 15  # 게시판을 한 번에 이만큼까지만 넘겨 본다. 두 주쯤 된다.
_AFTER = timedelta(days=3)  # 신청이 끝난 뒤에 마감을 늘리는 공지도 있다.


class Watched(Model):
    """추적하는 공지 하나. 이대로 저장했다가 다음에 다시 넣는다."""

    notice: Notice  # 마지막으로 읽은 내용
    offerings: list[Offering] = []
    problems: list[str] = []  # 전부터 읽지 못한 자료
    checked_at: KstDatetime | None = None
    looked_at: KstDatetime | None = None  # 새 글로 다시 올라왔는지 게시판에서 본 때
    failed_since: KstDatetime | None = None  # 언제부터 열리지 않는지
    tries: int = 0  # 파일을 읽지 못해 다시 해 본 횟수


class Checked(Model):
    items: list[Watched]  # 저장할 값. 새 글로 다시 올라온 공지는 뒤에 붙는다.
    runs: list[AgentRun] = []  # 바뀐 공지의 기록. 이전 값과 바뀐 값은 runs[].changes에 있다.
    opened: int = 0
    found: list[str] = []  # 새 글로 다시 올라온 공지 번호
    waiting: list[str] = []  # 파일을 읽지 못해 다시 해 볼 공지
    failed: dict[str, str] = {}  # 열지 못한 공지 번호나 "게시판" → 까닭


def track(notice: Notice, offerings: Sequence[Offering], now: datetime, problems: Sequence[str] = ()) -> Watched | None:
    """on_notice로 처음 읽은 공지를 추적 목록에 넣을 값. 로그인해야 보이는 공지처럼 다시 열 수 없으면 None."""
    if notice.source != "jbnu_notice" or notice.body_status == "login_required" or not allowed(notice.url):
        return None
    mine = [o for o in offerings if o.notice_id == notice.notice_id]
    # 읽지 못한 파일이 있으면 내용이 바뀌지 않아도 곧 다시 읽어 본다.
    return Watched(notice=notice, offerings=mine, checked_at=now, tries=1 if problems else 0)


# --- 언제 다시 열지 ---------------------------------------------------------------


def next_check(item: Watched, chosen: set[str], now: datetime) -> datetime | None:
    """다음에 열 때. 더 볼 필요가 없으면 None. chosen은 학생들이 고른 program_key."""
    live = [o for o in item.offerings if not o.cancelled]
    if item.offerings and not live:
        return None
    ends = [_until(o, item.notice, o.program_key in chosen) for o in live] or [_posted(item.notice) + timedelta(days=14)]
    if max(ends) < now:
        return None
    if item.checked_at is None:
        return now
    if item.tries:
        return item.checked_at + SOON
    near = any(o.apply_close_at.confirmed and timedelta(0) <= o.apply_close_at.value - now <= URGENT for o in live)
    return item.checked_at + (OFTEN if near or any(o.program_key in chosen for o in live) else SELDOM)


def _until(offering: Offering, notice: Notice, chosen: bool) -> datetime:
    """고른 활동은 끝날 때까지, 고르지 않은 활동은 신청이 끝나고 며칠 뒤까지 본다."""
    closes, end = offering.apply_close_at, activity_end(offering)
    closed = closes.value + _AFTER if closes.confirmed else None
    if chosen:
        return max([t for t in (end, closed) if t], default=_posted(notice) + timedelta(days=90))
    return closed or end or _posted(notice) + timedelta(days=30)


def _posted(notice: Notice) -> datetime:
    return datetime.combine(notice.posted_at, datetime.min.time())


# --- 다시 열어 견주기 --------------------------------------------------------------


def check_notices(
    items: Sequence[Watched],
    people: People,
    services: Services,
    now: datetime,
    load: Loader = load,
    model: NoticeModel | None = None,
    known: Sequence[Offering] = (),
    force: bool = False,
    sleep: Callable[[float], None] = time.sleep,
) -> Checked:
    """때가 된 공지를 다시 열고, 같은 활동이 새 글로 올라왔는지 게시판도 본다.

    10분마다 불러도 되고, 공지마다 1시간이나 6시간에 한 번만 연다.

    known에는 추적하지 않는 활동까지 저장한 활동을 모두 넣는다. force면 때가 되지 않았어도 연다.
    """
    result = Checked(items=list(items))
    chosen = {key for s, _ in people for key in by_program(services.list_tasks(s.student_id))}
    old = _replaced(items)
    due = [
        n for n, item in enumerate(items)
        if n not in old and (at := next_check(item, chosen, now)) and (force or at <= now)
    ]
    pages: dict[int, Notice] = {}
    for turn, n in enumerate(due):
        if turn:
            sleep(1)  # 학교 서버에 한꺼번에 몰리지 않게 한다.
        try:
            pages[n] = open_notice(items[n].notice.url, now, load)
        except FetchError as error:
            result.failed[items[n].notice.notice_id] = str(error)
    result.opened = len(pages)
    down = len(due) > 1 and not pages  # 하나도 열리지 않으면 학교 홈페이지 문제로 본다.
    for n in due:
        item = items[n]
        if n not in pages:
            if not down:
                result.items[n] = _unopened(item, people, services, now)
            continue
        fresh, before = pages[n], item.notice
        item = item.model_copy(update={"checked_at": now, "failed_since": None})
        same = fingerprint(fresh) == fingerprint(before)
        if same and not item.tries:
            result.items[n] = item
            continue
        fresh, problems = _read(fresh, before, load, model)
        if set(problems) - set(item.problems) and item.tries + 1 < MAX_TRIES:
            # 잠시 읽지 못한 것을 활동이 없어진 것으로 보지 않도록 다음에 다시 한다.
            result.items[n] = item.model_copy(update={"tries": item.tries + 1})
            result.waiting.append(before.notice_id)
            continue
        run = on_change(fresh, item.offerings, people, services, now, load, model, _all(known, result.items))
        run.problems = list(dict.fromkeys([*problems, *run.problems]))
        if not same or run.outcome != "no_change":
            result.runs.append(run)
        result.items[n] = item.model_copy(update={
            "notice": fresh, "offerings": _keep(item.offerings, run) if problems else run.offerings, "problems": run.problems, "tries": 0,
        })
    if due and not down:
        _look(result, due, people, services, now, load, model, known, sleep)
    return result


def _all(known: Sequence[Offering], items: Sequence[Watched]) -> list[Offering]:
    return list({o.offering_id: o for o in [*known, *(o for i in items for o in i.offerings)]}.values())


# --- 새 글로 다시 올라온 공지 --------------------------------------------------------


def _replaced(items: Sequence[Watched]) -> set[int]:
    """같은 활동을 새 글이 이어받은 공지. 옛 글을 다시 읽어 옛 날짜로 되돌리지 않게 뺀다."""
    keys = [{o.program_key for o in i.offerings} for i in items]
    order = [int(i.notice.notice_id) if i.notice.notice_id.isdigit() else 0 for i in items]
    return {
        n for n, mine in enumerate(keys)
        if mine and any(order[m] > order[n] and mine <= other for m, other in enumerate(keys))
    }


def _look(result: Checked, due: list[int], people, services, now, load, model, known, sleep) -> None:
    """제목이 비슷한 새 글만 연다. 같은 활동인지, 새 차수인지는 on_notice가 정한다."""
    mine = [result.items[n] for n in due]
    try:
        rows = _board(min(i.looked_at.date() if i.looked_at else i.notice.posted_at for i in mine), load, sleep)
    except FetchError as error:
        result.failed["게시판"] = str(error)
        return
    have, missed = {i.notice.notice_id for i in result.items}, False
    for row in sorted(rows, key=lambda r: int(r.notice_id)):
        if row.notice_id in have or not any(int(row.notice_id) > int(i.notice.notice_id) and same_title(i.notice.title, row.title) for i in mine):
            continue
        sleep(1)
        try:
            notice = open_notice(notice_url(row.notice_id), now, load)
        except FetchError as error:
            result.failed[row.notice_id], missed = str(error), True
            continue
        run = on_notice(notice, people, services, now, load, model, _all(known, result.items))
        result.runs.append(run)
        result.found.append(row.notice_id)
        result.items.append(track(notice, run.offerings, now, run.problems))
    if not missed:
        for n in due:
            result.items[n] = result.items[n].model_copy(update={"looked_at": now})


def _board(since: date, load: Loader, sleep: Callable[[float], None]) -> list[Listed]:
    rows: dict[str, Listed] = {}
    for page in range(1, MAX_PAGES + 1):
        sleep(1)
        found = open_board(page, load)
        rows |= {r.notice_id: r for r in found}
        if found[-1].posted_at < since:
            break
    return list(rows.values())


def _read(fresh: Notice, before: Notice, load: Loader, model: NoticeModel | None) -> tuple[Notice, list[str]]:
    """새로 올라온 포스터와 첨부만 읽는다. 전과 같은 파일은 읽어 둔 글을 쓴다."""
    had = {i.url: i.text for i in before.images} | {(a.url, a.size): a.text for a in before.attachments}
    problems: list[str] = []
    seen: set[str] = set()

    def text(name: str, url: str, key) -> str:
        if had.get(key) is not None:
            return had[key]
        found, wrong = read_material(name, url, load, model, seen)
        problems.extend(wrong)
        return found

    many = len(fresh.images) > 1
    images = [i.model_copy(update={"text": text(f"포스터 {n}" if many else "포스터", i.url, i.url)}) for n, i in enumerate(fresh.images, 1)]
    files = [
        a.model_copy(update={"text": text(a.name, a.url, (a.url, a.size))}) if n < MAX_ATTACHMENTS else a
        for n, a in enumerate(fresh.attachments)
    ]
    return fresh.model_copy(update={"images": images, "attachments": files}), problems


def _keep(before: Sequence[Offering], run: AgentRun) -> list[Offering]:
    """읽지 못한 자료가 있으면, 바뀐 것을 찾은 활동만 새 값으로 바꾼다."""
    old, changed = {o.offering_id: o for o in before}, {c.offering_id for c in run.changes}
    return [
        o if o.offering_id in changed or o.offering_id not in old else old[o.offering_id].model_copy(update={"to_confirm": o.to_confirm})
        for o in run.offerings
    ]


def _unopened(item: Watched, people: People, services: Services, now: datetime) -> Watched:
    """열리지 않는다고 취소로 보지 않는다. 하루 넘게 열리지 않으면 고른 학생에게 확인을 부탁한다."""
    since = item.failed_since or now
    if now - since >= GONE:
        for student, _ in people:
            mine = by_program(services.list_tasks(student.student_id))
            names = [
                o.name for o in item.offerings
                if o.program_key in mine and not ((end := activity_end(o)) and end < now)
            ]
            if names:
                services.send_notification(Notification(
                    notify_key=f"{student.student_id}:{item.notice.notice_id}:unopened:{since:%Y%m%d%H}", student_id=student.student_id, level="now",
                    title=f"공지가 열리지 않음: {names[0]}{f' 외 {len(names) - 1}개' if len(names) > 1 else ''}", url=item.notice.url,
                    body="공지가 하루 넘게 열리지 않습니다. 지워졌을 수 있으니 주관 부서에 확인해 주세요. 할 일과 일정은 그대로 두었습니다.",
                ))
    return item.model_copy(update={"checked_at": now, "failed_since": since})


# --- 이 컴퓨터에 저장하기 -----------------------------------------------------------


def read_watched(path: Path) -> list[Watched]:
    try:
        return [Watched(**row) for row in json.loads(path.read_text(encoding="utf-8"))]
    except FileNotFoundError:
        return []
    except (ValueError, TypeError) as error:
        raise ValueError(f"추적하는 공지를 읽지 못했습니다. {path}를 지우고 다시 시작해 주세요.") from error


def write_watched(items: Sequence[Watched], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    spare = path.with_suffix(".tmp")  # 쓰다가 멈춰도 앞의 파일이 남게 한다.
    spare.write_text(json.dumps([i.model_dump(mode="json") for i in items], ensure_ascii=False, indent=1), encoding="utf-8")
    spare.replace(path)
