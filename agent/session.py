"""화면 하나가 쓰는 비서. 버튼, 질문, 내 정보, 일정, 엑셀을 받아 저장하고 새 화면 자료를 돌려준다.

학생이 한 명일 때의 본보기다. 담당 B의 서버에서는 사용자마다 자료를 불러와 같은 함수를 부르면 된다.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .ask import _GOING, EXAMPLES, Answer, Go, answer
from .contracts import EventEntry, JumpSnapshot, Model, Offering, Student
from .jump_excel import Excel, merge_files, snapshot_of
from .match import DAYS, say_day
from .profile import QUESTIONS
from .remember import Drop, bare, need_time, remember, to_drop
from .runner import on_mark, on_select
from .screen import Screen, Sheet, after_select, build, josa
from .tasks import my_days
from .tools import MemoryServices

_ACTIONS = ("applied", "attended", "claimed", "approved", "missed", "undo")
_MAX_FILES, _MAX_SIZE = 12, 5_000_000
_FIELDS = {*(q.field for q in QUESTIONS), "preference"}


class Reply(Model):
    """버튼이나 입력의 결과. lines를 비서의 말로 보여준다."""

    lines: list[str] = []
    sheet: Sheet | None = None  # 활동을 고른 뒤의 다음 순서
    answer: Answer | None = None
    undo: Go | None = None
    screen: Screen


class Session:
    def __init__(
        self, label: str, student: Student, snapshot: JumpSnapshot, offerings: Sequence[Offering], services: MemoryServices, now: datetime,
        checked: int = 0, keep: Callable[[Student, list[Excel] | None], None] | None = None, point_deadline: datetime | None = None,
        files: Sequence[Excel] = (),
    ) -> None:
        """offerings에는 latest를 거친 활동을, checked에는 확인한 공지 수를 넣는다.

        keep은 내 정보나 엑셀이 바뀔 때 저장하는 함수다. 없으면 저장하지 않고 엑셀도 받지 않는다.
        files에는 snapshot을 만든 엑셀을 넣는다. 다음에 한 종류만 올려도 나머지를 그대로 쓴다.
        """
        self.label, self.student, self.snapshot, self.now = label, student, snapshot, now
        self.offerings, self.services, self.checked, self.keep, self.point_deadline = list(offerings), services, checked, keep, point_deadline
        self.files = list(files)
        self.previous: JumpSnapshot | None = None
        self._before: Student | None = None  # 방금 기억한 것을 되돌릴 때 쓴다.

    def screen(self) -> Screen:
        return build(self.label, self.student, self.snapshot, self.offerings, self.services, self.now, self.checked, self.previous, self.point_deadline)

    # 활동 버튼

    def act(self, action: str, offering_id: str, start: datetime | str | None = None) -> Reply:
        """start는 고른 날짜 줄의 start. 누를 수 없는 때면 ValueError를 낸다. 그 말을 학생에게 그대로 보여준다."""
        offering = next((o for o in self.offerings if o.offering_id == offering_id), None)
        if offering is None:
            raise ValueError("활동을 찾지 못했어요. 화면을 새로 고쳐 주세요.")
        back = lambda label, value: Go(label=label, kind="undo", value=value)
        if action == "select":
            try:
                start = datetime.fromisoformat(start) if isinstance(start, str) else start
            except ValueError:
                raise ValueError("날짜를 다시 확인해 주세요.") from None
            run = on_select(self.student, self.snapshot, offering, self.services, self.now, known=self.offerings, start=start)
            if run.outcome == "closed":
                raise ValueError(run.summary)
            self._forgive(offering)
            return Reply(lines=["할 일에 넣어 뒀어요. 아직 신청된 것은 아니에요."], sheet=after_select(my_days([offering], self.services.list_tasks(self.student.student_id))[0], self.now), undo=back("할 일에서 빼기", f"missed:{offering_id}"), screen=self.screen())
        if action == "dismiss":
            group = {o.program_key for o in self.offerings if o.notice_id == offering.notice_id} - {g.program_key for g in self.screen().going}
            self._save(dismissed=[*self.student.dismissed, *sorted(group - set(self.student.dismissed))])
            return Reply(lines=["이 활동은 더 알리지 않을게요."], undo=back("되돌리기", f"restore:{offering_id}"), screen=self.screen())
        if action == "restore":
            self._forgive(offering)
            return Reply(lines=["다시 알려 드릴게요."], screen=self.screen())
        if action not in _ACTIONS:
            raise ValueError("모르는 버튼이에요.")
        said, _ = on_mark(self.student, self.snapshot, offering, action, self.services, self.now, known=self.offerings)
        return Reply(lines=said.lines, undo=back("되돌리기", f"undo:{offering_id}") if action != "undo" else None, screen=self.screen())

    def _forgive(self, offering: Offering) -> None:
        group = {o.program_key for o in self.offerings if o.notice_id == offering.notice_id}
        if group & set(self.student.dismissed):
            self._save(dismissed=[k for k in self.student.dismissed if k not in group])

    # 대화

    def ask(self, text: str) -> Reply:
        """기억할 말이면 기억하고, 질문이면 답한다."""
        text = bare(text[:300]) or text.strip()[:300]
        if re.search(r"^(방금|아까).*(취소|되돌|지워|빼)|^(되돌려|취소(해|할래)?$|취소해?\s*줘|원래대로)", text):
            return self._take_back()
        if text:
            before, old = self.student, None
            try:
                if gone := to_drop(text, self.student, self.now):
                    return self._drop(gone)
                found = remember(text, self.student, self.now)
                asked = None if found else need_time(text, self.now)
                if found and (found.student.events, found.student.timetable) != (before.events, before.timetable):
                    old = self.screen()
                if found:
                    self._save(**{k: getattr(found.student, k) for k in ("events", "timetable", "preference", "grade", "target_belt")})
            except ValueError as error:
                return Reply(answer=Answer(lines=[str(error)], known=False), screen=self.screen())
            if found:
                changed = before != self.student
                self._before = before if changed else self._before
                buttons, view = [Go(label="되돌리기", kind="undo", value="memory")] if changed else [], self.screen()
                clashes = _new_clashes(old, view) if old else []
                return Reply(answer=Answer(lines=[*found.lines, *clashes], buttons=[*buttons, *([_GOING] if clashes else [])], more=["나에 대해 뭘 기억하고 있어?"]), screen=view)
            if asked:
                return Reply(answer=Answer(lines=asked.lines, buttons=[Go(label=k, kind="ask", value=v) for k, v in asked.choices.items()]), screen=self.screen())
        view = self.screen()
        return Reply(answer=answer(text, view), screen=view)

    def _take_back(self) -> Reply:
        """'방금 거 취소'. 대화로 기억한 것만 되돌린다."""
        if self._before is not None:
            done = self.forget()
            return Reply(answer=Answer(lines=done.lines), screen=done.screen)
        view = self.screen()
        more = ["고른 활동은 활동 화면에서 되돌릴 수 있어요."] if view.going else []
        return Reply(answer=Answer(lines=["되돌릴 것이 없어요.", *more], buttons=[_GOING] if view.going else []), screen=view)

    def _drop(self, gone: Drop) -> Reply:
        """말로 지워 달라고 한 일정. 하나뿐이면 지우고, 여럿이거나 분명하지 않으면 고르게 한다."""
        rows = [(kind, n, getattr(self.student, kind)[n]) for kind, n in gone.rows]
        view = self.screen()
        if gone.sure and len(rows) == 1:
            kind, n, _ = rows[0]
            done = self.drop_event(n) if kind == "events" else self.drop_event(weekly=n)
            return Reply(answer=Answer(lines=done.lines, buttons=[done.undo]), screen=done.screen)
        if not rows:
            names = list(dict.fromkeys(e.title for e in view.entries if e.kind == "belt" and e.day == gone.day))
            if names:
                return Reply(answer=Answer(lines=[f"그날에는 고르신 활동 '{names[0]}'{josa(names[0], '이').removeprefix(names[0])} 있어요.", "고른 활동에서 빼실 수 있어요."], buttons=[_GOING]), screen=view)
            return Reply(answer=Answer(lines=[f"{say_day(gone.day)}에서 지울 일정을 찾지 못했어요." if gone.day else "지울 일정을 찾지 못했어요."], buttons=[Go(label="일정 보기", kind="view", value="cal")]), screen=view)
        buttons = []
        for kind, _, e in rows[:6]:
            when = f"{e.start.month}월 {e.start.day}일" if kind == "events" else f"매주 {'월화수목금토일'[DAYS.index(e.day)]}요일"
            label = e.label or ("일정" if kind == "events" else "수업")
            buttons.append(Go(label=f"{when} {e.start:%H:%M} {label}", kind="ask", value=f"{when} {e.start:%H:%M} {label} 일정 지워줘"))
        return Reply(answer=Answer(lines=["어떤 일정을 지울까요?" if len(rows) > 1 else "이 일정을 지울까요?"], buttons=buttons), screen=view)

    def forget(self) -> Reply:
        """방금 기억한 것을 되돌린다."""
        if self._before is None:
            raise ValueError("되돌릴 것이 없어요.")
        before, self._before = self._before, None
        self._save(**{k: getattr(before, k) for k in ("events", "timetable", "preference", "grade", "target_belt")})
        return Reply(lines=["되돌렸어요."], screen=self.screen())

    # 내 정보와 일정

    def edit(self, values: dict) -> Reply:
        """처음 시작할 때 묻는 것과 취향만 고칠 수 있다."""
        known = {k: v for k, v in values.items() if k in _FIELDS}
        self._save(**check_profile({**self.student.model_dump(), **known}, known))
        return Reply(lines=["저장했어요. 바뀐 정보로 다시 골라 드릴게요."], screen=self.screen())

    def add_event(self, values: dict) -> Reply:
        try:
            event = EventEntry(**{k: values.get(k) for k in ("start", "end", "label")})
        except ValidationError:
            raise ValueError("날짜와 시각을 다시 확인해 주세요.") from None
        if event.end <= event.start:
            raise ValueError("끝나는 시각이 시작보다 늦어야 해요.")
        event.label = event.label.strip()[:20] or "내 일정"
        old = self.screen()
        self._save(events=sorted([*self.student.events, event], key=lambda e: e.start))
        view = self.screen()
        return Reply(lines=[f"'{event.label}' 일정을 넣었어요. 겹치는 날짜는 권하지 않을게요.", *_new_clashes(old, view)], screen=view)

    def drop_event(self, number: int | None = None, weekly: int | None = None) -> Reply:
        field, at = ("events", number) if number is not None else ("timetable", weekly)
        rows = list(getattr(self.student, field))
        if at is None or not 0 <= at < len(rows):
            raise ValueError("일정을 찾지 못했어요. 화면을 새로 고쳐 주세요.")
        gone, self._before = rows.pop(at), self.student
        self._save(**{field: rows})
        return Reply(lines=[f"'{gone.label or '일정'}' 일정을 지웠어요."], undo=Go(label="되돌리기", kind="undo", value="memory"), screen=self.screen())

    def load_excel(self, files: list[bytes]) -> Reply:
        """JUMP 엑셀을 새로 받는다. 같은 종류만 바꾸고, 읽을 수 없으면 아무것도 바꾸지 않는다."""
        if self.keep is None:
            raise ValueError("가상 학생에게는 엑셀을 넣을 수 없어요. 먼저 내 정보로 시작해 주세요.")
        if not files or len(files) > _MAX_FILES or any(len(f) > _MAX_SIZE for f in files):
            raise ValueError(f"엑셀은 한 번에 {_MAX_FILES}개까지, 하나에 5MB까지 넣을 수 있어요.")
        merged = merge_files(self.files, [Excel(f, self.now) for f in files])
        fresh = snapshot_of(merged, self.student.current_belt)
        self.previous, self.snapshot = (self.snapshot if self.snapshot.belt_items or self.snapshot.has_points else None), fresh
        self.files = merged
        self.keep(self.student, merged)
        view = self.screen()
        news = [f"{c.label}: {_CHANGED[c.kind]}" for c in view.changes if c.kind in _CHANGED][:4]
        lacks = "포인트 승인내역" if not fresh.points_loaded else "벨트 이수현황" if not fresh.belt_items else ""
        ask = [f"{lacks} 엑셀도 올려 주시면 더 정확해져요."] if lacks else []
        return Reply(lines=["엑셀을 확인했어요.", *news, f"{view.belt_headline}.", *ask], screen=view)

    def _save(self, **values) -> None:
        self.student = self.student.model_copy(update=values)
        if self.keep:
            self.keep(self.student, None)


def _new_clashes(old: Screen, new: Screen) -> list[str]:
    """방금 넣은 일정 때문에 고른 활동과 겹치게 됐으면 활동마다 한 줄."""
    before = {g.program_key: g.note for g in old.going}
    return [f"고르신 '{g.name}' 활동이 {g.note} 어느 쪽에 갈지 정해 주세요." for g in new.going if g.note and g.note != before.get(g.program_key)]


_CHANGED = {"approved": "포인트가 승인됐어요", "rejected": "반려됐어요. JUMP에서 까닭을 확인해 주세요", "reflected": "이수현황에 반영됐어요"}
_BELTS = ("NONE", "WHITE", "YELLOW", "BLUE", "RED", "ORANGE")


def check_profile(values: dict, given: dict) -> dict:
    """화면에서 받은 내 정보를 확인한다. 고친 항목만 돌려준다."""
    try:
        student = Student(**values)
    except ValidationError as error:
        names = {q.field: q.text for q in QUESTIONS}
        wrong = [names.get(str(e["loc"][0]), "취향") for e in error.errors()]
        raise ValueError(f"다시 확인해 주세요: {', '.join(dict.fromkeys(wrong))}") from None
    if _BELTS.index(student.target_belt) <= _BELTS.index(student.current_belt) and student.current_belt != "ORANGE":
        raise ValueError("목표는 지금 가진 벨트보다 높은 벨트로 골라 주세요.")
    if student.grade is not None and not 1 <= student.grade <= 6 or student.registered_semesters is not None and not 1 <= student.registered_semesters <= 20:
        raise ValueError("학년과 학기 수를 다시 확인해 주세요.")
    return {k: getattr(student, k) for k in given}


def save_excel(folder: Path, files: Sequence[Excel]) -> list[str]:
    """이 컴퓨터의 local/ 폴더에만 둔다. 앞에 저장한 것은 지우고 files로 바꾼다."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("jump-*.xlsx"):
        old.unlink()
    paths = []
    for number, file in enumerate(files, 1):
        path = folder / f"jump-{number}.xlsx"
        path.write_bytes(file.data)
        os.utime(path, (file.at.timestamp(),) * 2)  # 다시 켜도 언제 올린 자료인지 알 수 있게 한다.
        paths.append(str(path))
    return paths


__all__ = ["EXAMPLES", "Reply", "Session", "check_profile", "save_excel"]
