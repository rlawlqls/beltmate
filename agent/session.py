"""화면 하나가 쓰는 비서. 버튼, 질문, 내 정보, 일정, 엑셀을 받아 저장하고 새 화면 자료를 돌려준다.

학생이 한 명일 때의 본보기다. 담당 B의 서버에서는 사용자마다 자료를 불러와 같은 함수를 부르면 된다.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .ask import EXAMPLES, Answer, Go, answer
from .contracts import EventEntry, JumpSnapshot, Model, Offering, Student
from .jump_excel import build_snapshot
from .profile import QUESTIONS
from .remember import remember
from .runner import on_mark, on_select
from .screen import Screen, Sheet, after_select, build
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
        checked: int = 0, keep: Callable[[Student, list[bytes] | None], None] | None = None, point_deadline: datetime | None = None,
    ) -> None:
        """offerings에는 latest를 거친 활동을, checked에는 확인한 공지 수를 넣는다.

        keep은 내 정보나 엑셀이 바뀔 때 저장하는 함수다. 없으면 저장하지 않고 엑셀도 받지 않는다.
        """
        self.label, self.student, self.snapshot, self.now = label, student, snapshot, now
        self.offerings, self.services, self.checked, self.keep, self.point_deadline = list(offerings), services, checked, keep, point_deadline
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
            group = {o.program_key for o in self.offerings if o.notice_id == offering.notice_id}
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
        text = text.strip()[:300]
        if text:
            before = self.student
            try:
                found = remember(text, self.student, self.now)
                if found:
                    self._save(**{k: getattr(found.student, k) for k in ("events", "timetable", "preference", "grade", "target_belt")})
            except ValueError as error:
                return Reply(answer=Answer(lines=[str(error)], known=False), screen=self.screen())
            if found:
                changed = before != self.student
                self._before = before if changed else self._before
                buttons = [Go(label="되돌리기", kind="undo", value="memory")] if changed else []
                return Reply(answer=Answer(lines=found.lines, buttons=buttons, more=["나에 대해 뭘 기억하고 있어?"]), screen=self.screen())
        view = self.screen()
        return Reply(answer=answer(text, view), screen=view)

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
        self._save(events=sorted([*self.student.events, event], key=lambda e: e.start))
        return Reply(lines=[f"'{event.label}' 일정을 넣었어요. 겹치는 날짜는 권하지 않을게요."], screen=self.screen())

    def drop_event(self, number: int | None = None, weekly: int | None = None) -> Reply:
        field, at = ("events", number) if number is not None else ("timetable", weekly)
        rows = list(getattr(self.student, field))
        if at is None or not 0 <= at < len(rows):
            raise ValueError("일정을 찾지 못했어요. 화면을 새로 고쳐 주세요.")
        gone, self._before = rows.pop(at), self.student
        self._save(**{field: rows})
        return Reply(lines=[f"'{gone.label or '일정'}' 일정을 지웠어요."], undo=Go(label="되돌리기", kind="undo", value="memory"), screen=self.screen())

    def load_excel(self, files: list[bytes]) -> Reply:
        """JUMP 엑셀을 새로 받는다. 읽을 수 없으면 아무것도 바꾸지 않는다."""
        if self.keep is None:
            raise ValueError("가상 학생에게는 엑셀을 넣을 수 없어요. 먼저 내 정보로 시작해 주세요.")
        if not files or len(files) > _MAX_FILES or any(len(f) > _MAX_SIZE for f in files):
            raise ValueError(f"엑셀은 한 번에 {_MAX_FILES}개까지, 하나에 5MB까지 넣을 수 있어요.")
        fresh = build_snapshot(files, self.now, self.student.current_belt)
        self.previous, self.snapshot = (self.snapshot if self.snapshot.belt_items or self.snapshot.has_points else None), fresh
        self.keep(self.student, files)
        view = self.screen()
        news = [f"{c.label}: {_CHANGED[c.kind]}" for c in view.changes if c.kind in _CHANGED][:4]
        return Reply(lines=["엑셀을 확인했어요.", *news, f"{view.belt_headline}."], screen=view)

    def _save(self, **values) -> None:
        self.student = self.student.model_copy(update=values)
        if self.keep:
            self.keep(self.student, None)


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


def save_excel(folder: Path, files: list[bytes]) -> list[str]:
    """이 컴퓨터의 local/ 폴더에만 둔다. 새로 받으면 앞의 것을 지운다."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("jump-*.xlsx"):
        old.unlink()
    paths = []
    for number, data in enumerate(files, 1):
        path = folder / f"jump-{number}.xlsx"
        path.write_bytes(data)
        paths.append(str(path))
    return paths


__all__ = ["EXAMPLES", "Reply", "Session", "check_profile", "save_excel"]
