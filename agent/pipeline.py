"""①~⑥을 잇는다. 담당 B의 서버는 이 파일의 latest, overview, read_notices, select와 runner.py의 함수를 부른다."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from functools import lru_cache
from os.path import commonprefix

from .contracts import CheckIn, JumpSnapshot, MatchResult, Model, Notice, Offering, RequirementStatus, Student, Task
from .extract import Extraction, clean_title, extract, program_key, words
from .llm import NoticeModel
from .marks import carry, check_ins
from .match import judge, match
from .next_action import Change, NextActions, ask_applied, compare, following, looks_older, next_actions, resolved, to_settle
from .requirements import requirement_status
from .rules import belt_rule
from .sources import Loader
from .tasks import TaskStore, by_program, checked, finish_tasks, my_days, on_day, pick_day, save, tasks_for_selection


class Overview(Model):
    """학생 화면 하나에 필요한 결과."""

    status: RequirementStatus
    matches: list[MatchResult]
    actions: NextActions
    changes: list[Change] = []
    check_ins: list[CheckIn] = []  # 고른 활동마다 지금 단계와 누를 버튼. 답이 필요한 것부터.
    warnings: list[str] = []  # 올린 자료에 대한 주의. 화면 맨 위에 보여준다.


def read_notices(notices: list[Notice], load: Loader | None = None, model: NoticeModel | None = None) -> list[Extraction]:
    """② 공지 하나는 모든 학생에게 한 번만 읽는다."""
    return [read(notice, load, model) for notice in notices]


def read(notice: Notice, load: Loader | None = None, model: NoticeModel | None = None) -> Extraction:
    result = extract(notice, load, model)
    mark_repost(notice, result.offerings)
    return result


_REPOST = re.compile(r"연장|변경|정정|연기|추가\s*(?:인원\s*)?(?:모집|신청|접수)|재\s*(?:공지|안내|모집)")
# 제목은 그대로 두고 첨부 이름에만 적기도 한다. '일정 변경 신청서' 같은 서식은 넣지 않는다.
_REPOST_FILE = re.compile(r"(?:기한|기간)\s*(?:재\s*)?연장|정정|추가\s*모집|재\s*(?:공지|안내|모집)")


def mark_repost(notice: Notice, offerings: list[Offering]) -> None:
    again = bool(_REPOST.search(notice.title)) or any(_REPOST_FILE.search(a.name) for a in notice.attachments)
    for offering in offerings:
        offering.repost = again


# --- 같은 활동 잇기 --------------------------------------------------------------


def latest(offerings: list[Offering]) -> list[Offering]:
    """같은 프로그램을 여러 번 공지했으면 가장 최근에 올라온 공지만 남긴다. 화면과 select에는 이 결과를 쓴다.

    제목이 조금 달라도 부서와 활동 시간, 점수가 같고 이름이 비슷하면 같은 프로그램이다.
    먼저 올라온 공지의 program_key를 이어받아 이미 만든 할 일과 연결이 끊기지 않게 한다.
    새 날짜로 다시 모집하는 공지는 새 회차라서 다른 program_key를 준다.
    회차를 가리려면 지난 공지의 활동도 함께 넣어야 한다.
    """
    rows = list({o.offering_id: o for o in offerings}.values())
    while len(kept := _newest(rows)) < len(rows):  # 하나로 합치고 나서야 이어지는 공지도 있다.
        rows = kept
    return kept


def _newest(rows: list[Offering]) -> list[Offering]:
    count = Counter(o.notice_id for o in rows)
    keys: dict[str, set[str]] = defaultdict(set)
    for o in rows:
        keys[o.notice_id].add(o.program_key)
    newest: dict[str, Offering] = {}
    first: dict[str, str] = {}  # 새 회차의 값 → 첫 회차의 값
    index: dict[object, dict[str, None]] = defaultdict(dict)  # 이름, 시간, 첫 회차의 값 → 견줄 활동의 값
    for offering in sorted(rows, key=order):
        key, found = offering.program_key, []
        near = [offering.program_key, offering.program_key.removesuffix(_round("", offering.notice_id))]
        for other in {k: None for clue in [*_clues(offering), *near] for k in index.get(clue, ())}:
            old, root = newest[other], first.get(other, other)
            if old.notice_id == offering.notice_id:
                continue
            exact = other == key or root in near
            # 이미 이어 둔 활동은 다시 견주지 않고, 이 공지의 다른 활동이 이어받을 자리는 건드리지 않는다.
            free = not offering.old_notices and not keys[offering.notice_id] & {other, root}
            if exact or free and _same(old, offering, count):
                found.append((bool(_days(old) & _days(offering)), order(old), exact, other, root))
        update = {}
        if found:
            *_, key, root = max(found)
            if _new_round(newest[key], offering):
                key = _round(root, offering.notice_id) if offering.program_key in newest else offering.program_key
                first[key] = root
            else:
                update = history(newest[key], offering)
        newest[key] = offering.model_copy(update={"program_key": key, **update})
        for clue in (*_clues(offering), first.get(key, key), key):
            index[clue][key] = None
    return list(newest.values())


def history(old: Offering, new: Offering) -> dict[str, list[str]]:
    """앞선 공지의 이름과 번호. JUMP에는 처음 이름으로 올라가기도 한다."""
    names = dict.fromkeys([*old.old_names, old.name, *new.old_names])
    notices = dict.fromkeys([*old.old_notices, old.notice_id, *new.old_notices])
    return {"old_names": [n for n in names if n != new.name], "old_notices": [n for n in notices if n != new.notice_id]}


def sibling(offering: Offering, chosen: Sequence[Offering]) -> Offering | None:
    """이미 고른 활동 가운데 같은 교육의 다른 차수. 기초와 심화처럼 이름이 다르면 다른 활동이다."""
    notices = {offering.notice_id, *offering.old_notices}
    return next((
        o for o in chosen if o.program_key != offering.program_key and o.activity_code == offering.activity_code
        and _base(o.name) == _base(offering.name) and notices & {o.notice_id, *o.old_notices}
    ), None)


def find(notice: Notice, offerings: list[Offering]) -> tuple[list[Offering], list[Offering]]:
    """취소나 조기 종료만 알리는 공지가 가리키는 활동. (확실한 활동, 이것일 수도 있는 활동). 이미 끝난 활동은 뺀다."""
    title, exact = clean_title(notice.title), program_key(notice, "")
    want, dated = _base(title), _name(title)[:2]
    shared: dict[str, str] = {}  # 공지마다 활동 이름의 같은 앞부분. '면접 집중교육 기초', '면접 집중교육 심화' → '면접 집중교육'
    for o in offerings:
        shared[o.notice_id] = commonprefix([shared.get(o.notice_id, _base(o.name)), _base(o.name)])
    current = [
        o for o in latest(offerings) if o.organizer == notice.department and order(o)[0] <= notice.posted_at
        and not ((end := _last_day(o)) and end < notice.posted_at)
        and not any(x and y and x != y for x, y in zip(dated, _name(o.name)))
    ]
    if len(want) < 4:
        return [o for o in current if o.program_key == exact], []
    for same in (
        lambda o: o.program_key == exact or _base(o.name) == want,
        lambda o: shared[o.notice_id] == want,
    ):
        if hits := sorted(filter(same, current), key=order):
            return named(notice, hits)
    return [], [o for o in current if want in _base(o.name)]


_STOP = re.compile(r"취소|폐강|조기\s*(?:종료|마감)|마감\s*(?:되|됐|합니다|하였|했)")
_ROUNDS = re.compile(
    r"(?<![\d.])((?:제?\s*\d{1,2}\s*차?\s*[,·~∼～\-]\s*)*제?\s*\d{1,2})\s*"
    r"(?:(?:회차|차수|차)(?!\s*산업|전지|원|선|시|량|적|세계|례|이)|(?:기|회|과정|분반|반)(?![가-힣]))"
)
_ALL_ROUNDS = re.compile(r"(?<![가-힣])(?:전체?|모든)\s*(?:차수|회차|기수|과정)|(?:차수|회차)\s*(?:전체|모두)")


def named(notice: Notice, offerings: list[Offering]) -> tuple[list[Offering], list[Offering]]:
    """이름이 같은 활동 가운데 공지가 적은 차수. (확실한 활동, 확실하지 않은 활동). 차수가 여럿인데 적지 않았으면 고르지 않는다."""
    said = " ".join(s for s in re.split(r"(?<=[가-힣])[.!]\s*|\n", notice.body_text) if _STOP.search(s))
    text = next((t for t in (notice.title, said) if _numbers(t) or _ALL_ROUNDS.search(t)), "")
    if re.search(r"제외|않|정상", text or said):
        return [], offerings
    if numbers := frozenset().union(*_numbers(text)):
        # '모집(4~10차) 2차'는 2차이고, '모집(1~10차)'처럼 여러 차수를 묶은 활동은 한 차수만 취소됐을 수 있다.
        own = lambda o: (_numbers(o.name) or [frozenset()])[-1]
        sure = [o for o in offerings if own(o) and own(o) <= numbers]
        partly = [o for o in offerings if o not in sure and own(o) & numbers]
        if len({_base(o.name) for o in sure}) > 1:  # 기초 4차와 심화 4차
            return [], sure + partly
        return sure, partly if sure or partly else [o for o in offerings if not own(o)]
    return (offerings, []) if text or len(offerings) == 1 else ([], offerings)


@lru_cache(maxsize=4096)
def _numbers(text: str) -> list[frozenset[int]]:
    """차수가 적힌 자리마다 하나. 예: '1~3차, 5차 교육(6차)' → {1, 2, 3, 5}, {6}"""
    found = []
    for match in _ROUNDS.finditer(text):
        parts = [[int(n) for n in re.findall(r"\d+", part)] for part in re.split(r"[,·]", match[1])]
        found.append(frozenset(n for part in parts for n in range(min(part), max(part) + 1)))
    return found


def order(offering: Offering) -> tuple:
    """올라온 순서."""
    digits = "".join(c for c in offering.notice_id if c.isdigit())
    return offering.posted_at or date.min, int(digits or 0), offering.notice_id


def _clues(offering: Offering) -> list[tuple]:
    """_same이 참이려면 이 가운데 하나는 같아야 한다. 견줄 활동을 빨리 찾는 데 쓴다."""
    clues = [(offering.organizer, _name(offering.name)[3])]
    if times := _hours(offering):
        clues.append((offering.organizer, *times))
    return clues


def _same(old: Offering, new: Offering, count: Counter) -> bool:
    """program_key는 다르지만 같은 프로그램을 다시 올린 공지인가."""
    if old.organizer != new.organizer:
        return False
    a, b = _name(old.name), _name(new.name)
    # '2026년 하반기'처럼 한쪽에만 적힌 말은 괜찮지만, 둘 다 적혔는데 다르면 다른 활동이다.
    if any(x and y and x != y for x, y in zip(a[:3], b[:3])):
        return False
    if a[3] == b[3] and len(a[3]) >= 4 and count[old.notice_id] <= 1 and count[new.notice_id] <= 1:
        return True
    if not (times := _hours(old)) or times != _hours(new):
        return False
    if (old.activity_code, old.claimed_points.value) != (new.activity_code, new.claimed_points.value):
        return False
    pairs, others = ({text[i : i + 2] for i in range(len(text) - 1)} for text in (a[3], b[3]))
    return a[4] <= b[4] or b[4] <= a[4] or 2 * len(pairs & others) >= 0.8 * (len(pairs) + len(others))


_YEAR_TERM = r"(?<!\d)20\d\d(?!\d)\s*(?:학\s*년도|년도|년)?|[12]\s*학기|[상하]반기"


@lru_cache(maxsize=4096)
def _name(name: str) -> tuple:
    """이름에서 연도, 학기, 차수를 떼어 따로 둔다."""
    years = frozenset(re.findall(r"(?<!\d)20\d\d(?!\d)", name))
    terms = frozenset("1" if t[0] in "1상" else "2" for t in re.findall(r"[12]\s*학기|[상하]반기", name))
    rounds = frozenset(re.findall(r"(\d+)\s*[차기회](?![가-힣])", name))
    rest = words(re.sub(_YEAR_TERM, " ", name))
    parts = frozenset(re.findall(r"[0-9A-Za-z가-힣]+", rest))
    return years, terms, rounds, re.sub(r"[^0-9A-Za-z가-힣]", "", rest), parts


@lru_cache(maxsize=4096)
def _base(name: str) -> str:
    """연도, 학기, 차수를 뺀 이름."""
    rest = _ALL_ROUNDS.sub(" ", _ROUNDS.sub(" ", re.sub(_YEAR_TERM, " ", name)))
    return re.sub(r"[^0-9A-Za-z가-힣]|과정", "", words(rest))


def same_title(a: str, b: str) -> bool:
    """같은 활동을 다시 알리는 글일 수 있는지. 열어 볼 글을 고를 때만 쓴다."""
    a, b = _base(clean_title(a)), _base(clean_title(b))
    pairs = lambda text: {text[i:i + 2] for i in range(len(text) - 1)}
    return a == b or 100 * len(pairs(a) & pairs(b)) >= 65 * max(len(pairs(a)), len(pairs(b)), 1)


def _hours(offering: Offering) -> list[tuple]:
    timed = offering.sessions and all(s.start for s in offering.sessions)
    return [(s.date, s.start, s.end) for s in offering.sessions] if timed else []


def _days(offering: Offering) -> set[date]:
    return set() if offering.sessions_state == "check" else {s.date for s in offering.sessions}


def _last_day(offering: Offering) -> date | None:
    if offering.sessions_state == "check":
        return None
    return max([*_days(offering), *filter(None, [offering.activity_end])], default=None)


def _new_round(old: Offering, new: Offering) -> bool:
    if new.cancelled or not new.posted_at:
        return False
    end, after = _last_day(old), _last_day(new)
    if old.cancelled:
        return bool(after and after != end)
    a, b = old.apply_close_at, new.apply_close_at
    if end is None and old.sessions_state != "check" and a.confirmed:
        # 마감 직후에 다시 올린 공지는 기간 연장일 수 있다.
        end = a.value.date() + timedelta(days=7)
        after = after or (b.value.date() if b.confirmed else None)
    if end and after and end < new.posted_at and end < after:
        return True
    # 이번 달 활동을 하기 전에 다음 달 모집이 올라오기도 한다.
    return a.confirmed and b.confirmed and a.value < b.value and moved(old, new)


def moved(old: Offering, new: Offering) -> bool:
    """앞 공지의 신청이 끝난 뒤 다른 날짜로 다시 올렸고, 제목으로는 연장이나 변경인지 알 수 없는가."""
    before, days, closed = _days(old), _days(new), old.apply_close_at
    if new.repost or new.cancelled or old.notice_id == new.notice_id or not (before and days) or before & days:
        return False
    if closed.confirmed and closed.value.date() >= new.posted_at:
        return False
    opens = new.apply_open_at
    return min(days) > max(before) or closed.confirmed and opens.confirmed and opens.value > closed.value


def _round(key: str, notice_id: str) -> str:
    """새 회차의 값. 같은 공지로 다시 계산해도 같다."""
    return f"{key}-{notice_id}"


# --- 학생 화면 -------------------------------------------------------------------


def overview(
    student: Student,
    snapshot: JumpSnapshot,
    offerings: list[Offering],
    store: TaskStore,
    now: datetime,
    previous: JumpSnapshot | None = None,
    point_deadline: datetime | None = None,
) -> Overview:
    """①③⑥ 자료가 바뀔 때마다 다시 부른다. 여러 번 불러도 할 일이 늘지 않는다."""
    tasks = store.list_tasks(student.student_id)
    current = my_days(latest(offerings), tasks)
    confirmed = requirement_status(student, snapshot.model_copy(update={"marks": [], "marks_to_confirm": []}))
    snapshot = carry(snapshot, current, tasks)
    status = requirement_status(student, snapshot)
    follow, mine = following(tasks, current, snapshot, now), by_program(tasks)
    matches = match(student, snapshot, current, now, follow.chosen)
    joined = [o for o in follow.joined if o.program_key in follow.links or not checked(mine[o.program_key])]
    by_id = {o.offering_id: o for o in current}
    for result in matches:
        if result.verdict in ("RECOMMEND", "CHECK_NEEDED") and (other := sibling(by_id[result.offering_id], follow.chosen)):
            result.to_confirm.append(f"같은 교육의 다른 차수를 이미 골랐습니다: {other.name}")
    settle = to_settle(snapshot, follow.joined, follow.links, now, point_deadline, bool(status.pending and status.pending.ready))
    # JUMP에 반영됐는지는 표시한 점수를 뺀 결과로 확인한다.
    actions = next_actions(student, snapshot, confirmed, joined, now, point_deadline, follow.links, settle)
    actions.to_confirm = [ask_applied(o) for o in follow.unsure]
    older = previous is not None and looks_older(previous, snapshot)
    _store(store, student, snapshot, confirmed, actions, tasks, {o.program_key for o in current}, older)
    _link(status, matches, current, store.list_tasks(student.student_id))
    return Overview(
        status=status, matches=matches, actions=actions, changes=compare(previous, snapshot) if previous else [],
        check_ins=check_ins(snapshot, current, store.list_tasks(student.student_id), now),
        warnings=[_OLDER] if older else [],
    )


_OLDER = "이전보다 오래된 엑셀일 수 있습니다. JUMP에서 새로 받은 파일인지 확인해 주세요."


def _store(store: TaskStore, student, snapshot, status, actions: NextActions, tasks: list[Task], programs: set[str], older: bool) -> None:
    """새 할 일을 저장하고 해결된 할 일을 닫는다. actions에는 아직 남은 할 일만 둔다."""
    if older:  # 오래된 자료일 수 있으면 할 일을 새로 만들거나 닫지 않는다.
        known = {t.task_key for t in tasks}
        actions.tasks = [t for t in actions.tasks if t.task_key in known]
    else:
        new_keys = {t.task_key for t in actions.tasks}
        finished = [t for t in tasks if t.status == "todo" and t.task_key in actions.finished_task_keys]
        finish_tasks(store, finished + resolved(student, snapshot, status, tasks, new_keys, programs))
    save(store, actions.tasks)
    todo = {t.task_key for t in store.list_tasks(student.student_id) if t.status == "todo"}
    actions.tasks = [t for t in actions.tasks if t.task_key in todo]


def select(
    student: Student, snapshot: JumpSnapshot, offering: Offering, store: TaskStore, now: datetime, start: datetime | None = None,
) -> dict[str, list[str]]:
    """④⑤ 학생이 활동을 고르면 할 일을 만든다. 신청 자체는 학생이 한다. start는 하루만 가는 활동에서 고른 날(`Option.start`)."""
    picked = pick_day(offering, start, now)
    result = judge(student, snapshot, requirement_status(student, snapshot), on_day(offering, picked), now)
    return save(store, tasks_for_selection(student, offering, result, now, picked))


def _link(status: RequirementStatus, matches: list[MatchResult], offerings: list[Offering], tasks: list[Task]) -> None:
    """남은 필수 항목마다 신청할 수 있는 활동과 진행 중인 할 일을 붙인다."""
    codes = {spec["id"]: spec["codes"] for spec in belt_rule(status.belt)["required"]}
    by_id = {o.offering_id: o for o in offerings}
    for item in status.items:
        if item.status == "done":
            continue
        item.offering_ids = [
            m.offering_id for m in matches
            if m.verdict in ("RECOMMEND", "CHECK_NEEDED") and by_id[m.offering_id].activity_code in codes[item.item_id]
        ]
        keys = {o.program_key for o in offerings if o.activity_code in codes[item.item_id]}
        item.task_keys = [
            t.task_key for t in tasks if t.status == "todo" and (t.program_key in keys or f":{item.item_id}:" in t.task_key)
        ]
