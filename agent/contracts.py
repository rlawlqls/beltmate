"""A와 B가 주고받는 데이터 형식.

시각은 모두 한국 시간이며 시간대 표시 없이 저장한다.
시간대가 붙은 값이 들어오면 한국 시간으로 바꾼다.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

KST = timezone(timedelta(hours=9))


def _to_kst(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(KST).replace(tzinfo=None)


KstDatetime = Annotated[datetime, AfterValidator(_to_kst)]

Belt = Literal["WHITE", "YELLOW", "BLUE", "RED", "ORANGE"]
CurrentBelt = Literal["NONE", "WHITE", "YELLOW", "BLUE", "RED", "ORANGE"]
Weekday = Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
Check = Literal["pass", "fail", "unknown"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- 공지 (B → A) ---------------------------------------------------------


class NoticeImage(Model):
    url: str
    text: str | None = None


class Attachment(Model):
    name: str
    url: str
    text: str | None = None
    size: str = ""  # 공지에 적힌 크기. 같은 이름으로 파일을 바꿔 올렸는지 본다.


class Notice(Model):
    notice_id: str
    source: Literal["jbnu_notice", "career"] = "jbnu_notice"
    url: str
    title: str
    department: str = ""
    posted_at: date
    body_text: str = ""
    body_status: Literal["full", "attachment_only", "image_only", "login_required"] = "full"
    images: list[NoticeImage] = []
    attachments: list[Attachment] = []
    content_hash: str = ""
    fetched_at: KstDatetime | None = None


# --- 학생 (B → A) ---------------------------------------------------------


class TimetableEntry(Model):
    day: Weekday
    start: time
    end: time
    label: str = ""
    valid_from: date
    valid_to: date


class EventEntry(Model):
    start: KstDatetime
    end: KstDatetime
    label: str = ""


class Preference(Model):
    """학생이 알려 준 취향. 회차를 고를 때만 쓰고, 이것 때문에 활동을 빼지는 않는다."""

    avoid_days: list[Weekday] = []
    like_time: Literal["morning", "afternoon", "evening"] | None = None


class Student(Model):
    student_id: str
    grade: int | None = None
    registered_semesters: int | None = None
    enrollment: Literal["enrolled", "leave"] | None = None
    # 처음 시작할 때 한 번 입력받는다(agent/profile.py). None이면 아직 답하지 않은 것이다.
    college: str = ""
    majors: list[str] = []  # 복수전공까지
    extra_semester: bool | None = None
    graduating: bool | None = None  # 졸업예정(마지막 학기), 졸업유예, 수료
    international: bool | None = None
    current_belt: CurrentBelt = "NONE"
    target_belt: Belt
    timetable: list[TimetableEntry] = []
    events: list[EventEntry] = []
    preference: Preference = Preference()
    dismissed: list[str] = []  # 관심 없다고 한 활동의 program_key. 다시 알리지 않는다.


# --- JUMP 자료 (B → A) ----------------------------------------------------

PointStatus = Literal["submitted", "approved", "rejected", "unknown"]


class PointRecord(Model):
    point_id: str
    category: str
    subcategory: str = ""
    program_name: str = ""
    offering_id: str | None = None
    activity_code: str | None = None
    points: float
    status: PointStatus
    status_text: str = ""
    submitted_at: date | None = None
    decided_at: date | None = None
    reject_reason: str | None = None


class BeltItemDetail(Model):
    name: str
    met: bool | None = None
    earned: float | None = None
    required: str | None = None
    short: str | None = None


class BeltItem(Model):
    belt: Belt
    section: Literal["required", "elective", "total"]
    name: str
    reflected: bool | None = None
    required: str | None = None
    short: str | None = None
    details: list[BeltItemDetail] = []


# 학생이 버튼으로 표시한 단계: 골랐음, 신청했어요, 다녀왔어요, 포인트 신청했어요, 포인트 들어왔어요
MarkStage = Literal["chosen", "applied", "attended", "claimed", "approved"]


class Mark(Model):
    """버튼으로 표시했고 아직 JUMP 엑셀로 확인되지 않은 활동. marks.py의 carry가 할 일에서 만든다."""

    program_key: str
    offering_id: str
    name: str
    stage: MarkStage
    activity_code: str = "UNKNOWN"
    sure: bool = False  # 어느 항목인지 확실한지
    points: float | None = None  # 확실하지 않으면 비워 둔다
    counted: bool = False  # 승인 대기나 승인으로 셀지
    point_id: str | None = None  # 이 활동의 JUMP 기록. 승인 전이면 있을 수 있다.
    day: date | None = None  # 활동이 끝난 날


class JumpSnapshot(Model):
    synced_at: KstDatetime
    origin: Literal["excel", "manual", "sample"] = "excel"
    current_belt: CurrentBelt | None = None
    total_points: float | None = None
    total_is_estimate: bool = False
    book_count: int | None = None
    points: list[PointRecord] = []
    points_loaded: bool = False  # 승인내역을 읽었는지. 읽었는데 비어 있는 것과 안 올린 것을 구분한다.
    belt_items: list[BeltItem] = []
    # 아래 둘은 계산할 때만 채운다. 저장하지 않아도 된다.
    marks: list[Mark] = []
    marks_to_confirm: list[str] = []

    @property
    def has_points(self) -> bool:
        return self.points_loaded or bool(self.points)


# --- 이수 현황 (A → B) ----------------------------------------------------


class Progress(Model):
    have: float
    need: float
    short: float
    unit: str


class StatusItem(Model):
    item_id: str
    name: str
    kind: Literal["required"] = "required"
    status: Literal["done", "waiting", "missing", "unknown"]
    progress: Progress
    options: list[BeltItemDetail] = []
    how: str = ""
    self_service: bool = False
    note: str = ""
    offering_ids: list[str] = []
    task_keys: list[str] = []


class ElectiveStatus(Model):
    earned: float
    min: float
    need: float
    breakdown: list[BeltItemDetail] = []


class TotalStatus(Model):
    earned: float | None
    min: float
    need: float | None


class StatusSummary(Model):
    required_done: int
    required_total: int


class PendingActivity(Model):
    name: str
    stage: MarkStage
    points: float | None = None
    counted: bool = False
    kind: Literal["required", "elective", "total"] = "total"
    item_id: str | None = None
    program_key: str | None = None
    offering_id: str | None = None


class Pending(Model):
    """아직 JUMP 엑셀로 확인되지 않은 점수. 확인된 점수와 더하지 않고 따로 보여준다."""

    activities: list[PendingActivity] = []
    waiting_elective: float = 0  # 승인을 기다리는 점수
    waiting_total: float = 0
    approved_elective: float = 0  # 학생이 들어왔다고 표시한 점수
    approved_total: float = 0
    elective_left: float = 0  # 모두 승인되면 남는 점수
    total_left: float | None = None
    ready: bool = False  # 표시한 대로면 벨트를 다 채웠는지. 엑셀로 확인하기 전에는 신청해도 된다고 말하지 않는다.


class RequirementStatus(Model):
    student_id: str
    belt: Belt
    target_belt: Belt
    blocked_by: list[Belt] = []
    summary: StatusSummary
    items: list[StatusItem]
    elective: ElectiveStatus
    total: TotalStatus
    complete: bool
    data_origin: Literal["excel", "calculated"]
    synced_at: KstDatetime
    to_confirm: list[str] = []
    pending: Pending | None = None

    @property
    def elective_open(self) -> float:
        """새 활동으로 채워야 할 선택 점수. 학생이 들어왔다고 표시한 점수는 뺀다."""
        return max(self.elective.need - (self.pending.approved_elective if self.pending else 0), 0)

    @property
    def total_open(self) -> float | None:
        return None if self.total.need is None else max(self.total.need - (self.pending.approved_total if self.pending else 0), 0)


# --- 공지에서 뽑은 활동 ---------------------------------------------------

T = TypeVar("T")
FieldState = Literal["stated", "inferred", "missing", "check"]


class Extracted(Model, Generic[T]):
    """근거가 있는 값. state가 `check`면 값이 있어도 확정으로 쓰지 않는다."""

    value: T | None = None
    quote: str = ""
    state: FieldState = "missing"
    source: str = ""
    note: str = ""

    @property
    def confirmed(self) -> bool:
        return self.value is not None and self.state in ("stated", "inferred")


class Session(Model):
    date: date
    start: time | None = None
    end: time | None = None


class Eligibility(Model):
    found: bool = False
    grades: list[int] = []
    if_short: str = ""  # 인원이 모자라면 다른 학년도 받는다는 문장
    min_registered_semesters: int | None = None
    max_registered_semesters: int | None = None
    enrollment: Literal["enrolled", "leave"] | None = None
    exclude_extra_semester: bool = False
    exclude_graduating: bool = False
    other: list[str] = []
    quote: str = ""


class RequiredDocument(Model):
    name: str
    phase: Literal["at_apply", "after_apply"] = "at_apply"
    due_at: KstDatetime | None = None


OfferingKind = Literal["program", "survey", "info", "result"]
CodeBasis = Literal["stated", "rule", "history", "guess", "none"]


class Offering(Model):
    offering_id: str
    notice_id: str
    program_key: str
    name: str
    kind: OfferingKind = "program"
    belt_tags: list[str] = []
    activity_code: str = "UNKNOWN"
    code_basis: CodeBasis = "none"
    claimed_points: Extracted[float] = Extracted[float]()
    apply_open_at: Extracted[KstDatetime] = Extracted[KstDatetime]()
    apply_close_at: Extracted[KstDatetime] = Extracted[KstDatetime]()
    closed: bool = False
    cancelled: bool = False
    first_come: bool = False
    capacity: int | None = None
    sessions: list[Session] = []
    sessions_state: FieldState = "missing"
    sessions_quote: str = ""
    activity_end: date | None = None
    organizer: str = ""
    total_hours: float | None = None
    attendance_rule: Literal["all", "choose_one", "none", "unknown"] = "unknown"
    eligibility: Eligibility = Eligibility()
    apply_method: str = ""
    apply_url: str | None = None
    documents: list[RequiredDocument] = []
    point_entry: Literal["org", "student", "unknown"] = "unknown"
    point_timing: str = ""
    warnings: list[str] = []
    to_confirm: list[str] = []
    unread: bool = False
    posted_at: date | None = None
    source_url: str = ""
    extracted_by: Literal["rules", "llm", "manual"] = "rules"
    # 아래 셋은 공지끼리 이을 때 채운다. 받은 그대로 저장한다.
    repost: bool = False  # 제목에 연장, 변경, 추가 모집, 재안내처럼 앞선 공지를 잇는 말이 있는지
    old_names: list[str] = []  # 앞선 공지에서 쓴 이름
    old_notices: list[str] = []  # 이 활동을 알린 앞선 공지 번호


# --- 판단 결과 (A → B) ----------------------------------------------------

Verdict = Literal["RECOMMEND", "CHECK_NEEDED", "REFERENCE", "NOT_FIT", "CLOSED"]


class Fill(Model):
    belt: Belt
    kind: Literal["required", "elective", "total"]
    points: float = 0
    item_id: str | None = None
    label: str = ""


# 이 활동이 학생에게 어떤 뜻인지. 화면의 이름표로 쓴다.
# required: 꼭 필요한 필수, elective: 선택 점수, total: 포인트(총점) 채우기, later: 다음 벨트에 필요,
# done: 이미 채운 필수 항목, taken: 이미 들은 활동, none: 필요 없음, unknown: 확인 필요
Role = Literal["required", "elective", "total", "later", "done", "taken", "none", "unknown"]


class MatchChecks(Model):
    requirement: Check
    eligibility: Check
    schedule: Check
    deadline: Check


class MatchResult(Model):
    student_id: str
    offering_id: str
    name: str
    verdict: Verdict
    fills: Fill | None = None
    role: Role = "unknown"
    taken: list[str] = []  # 전에 들은 기록. 예: "2025. 4. 2. 승인, 20점"
    checks: MatchChecks
    reasons: list[str] = []
    warnings: list[str] = []
    to_confirm: list[str] = []
    apply_open_at: KstDatetime | None = None
    apply_close_at: KstDatetime | None = None
    source_url: str = ""
    computed_at: KstDatetime


# --- 할 일 (A → B) --------------------------------------------------------

TaskType = Literal[
    "apply",
    "prepare_doc",
    "attend",
    "submit_doc",
    "request_point",
    "check_point",
    "fix_reject",
    "ask_office",
]


class Task(Model):
    task_key: str
    student_id: str
    offering_id: str | None = None
    program_key: str | None = None
    type: TaskType
    title: str
    open_at: KstDatetime | None = None
    due_at: KstDatetime | None = None
    status: Literal["todo", "done", "cancelled"] = "todo"
    reason: str = ""
    priority: int = 5
    source_url: str = ""
    done_at: KstDatetime | None = None  # 버튼을 누른 때. 그 뒤에 받은 엑셀인지 견준다.
    picked_at: KstDatetime | None = None  # 여러 날 중 하루만 가는 활동에서 고른 날. 참여 할 일에만 적는다.


ButtonAction = Literal["select", "dismiss", "open_notice", "applied", "attended", "claimed", "approved", "missed", "undo", "restore"]


class Button(Model):
    label: str
    action: ButtonAction
    offering_id: str | None = None
    start: KstDatetime | None = None  # 하루만 가는 활동에서 이 버튼이 고르는 날


class CheckIn(Model):
    """고른 활동의 지금 단계와 비서가 묻는 말."""

    program_key: str
    offering_id: str
    name: str
    stage: MarkStage
    ask: bool  # 지금 답이 필요한지
    text: str
    note: str = ""  # 내 일정과 겹치면 그 말
    points: float | None = None  # 공지에서 확인한 점수
    buttons: list[Button] = []
    source_url: str = ""


class CalendarEvent(Model):
    event_key: str
    student_id: str
    title: str
    start: KstDatetime
    end: KstDatetime
    source_url: str = ""


class Notification(Model):
    """같은 notify_key는 한 번만 보낸다. 보낸 알림의 covers에 있는 키도 보낸 것으로 친다."""

    notify_key: str
    covers: list[str] = []  # 이 알림이 함께 알린 활동별 마감과 신청 시작
    student_id: str
    level: Literal["now", "digest"]  # now: 바로, digest: 하루 한 번 모아서
    title: str
    body: str = ""
    url: str = ""


# --- 공지 변경 (A → B) ----------------------------------------------------

ChangeKind = Literal[
    "cancelled", "closed",
    "deadline_earlier", "deadline_later", "deadline_set", "deadline_unsure", "opens",
    "sessions", "sessions_set", "sessions_unsure",
    "documents_added", "eligibility", "points",
]


class FieldChange(Model):
    kind: ChangeKind
    before: str = ""
    after: str = ""
    text: str  # 학생에게 보여줄 문장


class OfferingChange(Model):
    program_key: str
    offering_id: str
    name: str
    fields: list[FieldChange]


# --- 에이전트 실행 기록 (A → B) -------------------------------------------


class AgentStep(Model):
    """도구를 한 번 쓴 기록. chosen_by는 이 행동을 누가 정했는지다."""

    number: int
    tool: str
    chosen_by: Literal["model", "rules", "code"]
    why: str = ""
    input: dict[str, str | int] = {}
    result: str = ""
    ok: bool = True
    took_ms: int = 0


class AgentRun(Model):
    run_id: str
    event: Literal["notice.created", "notice.changed", "task.selected", "task.marked", "jump.synced", "time.checked"]
    subject: str
    started_at: KstDatetime
    outcome: Literal["ready", "check_needed", "not_activity", "closed", "no_change"] = "check_needed"
    summary: str = ""
    steps: list[AgentStep] = []
    offerings: list[Offering] = []
    changes: list[OfferingChange] = []
    problems: list[str] = []  # 읽지 못한 자료
    notified: list[str] = []
    task_keys: list[str] = []
    event_keys: list[str] = []
    model: str | None = None  # 실제로 답을 받은 모델. 규칙으로만 처리했으면 None
    input_tokens: int = 0
    output_tokens: int = 0
    took_ms: int = 0
