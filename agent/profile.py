"""처음 시작할 때 한 번 입력받는 내 정보. 공지의 신청 조건을 이 정보로 판단해 매번 되묻지 않는다.

큰사람벨트는 학부생이 준비하므로 대학원생인지는 묻지 않는다.
학점이나 어학 점수처럼 민감하거나 드물게 나오는 조건은 받지 않고, 그 조건이 있는 공지에서만 확인을 청한다.
"""

from __future__ import annotations

import re
from typing import Literal

from .contracts import Model, Student


class Question(Model):
    """첫 화면에 보여줄 질문 하나. field는 Student의 항목 이름이다."""

    field: str
    text: str
    why: str
    kind: Literal["choice", "number", "text", "yes_no"]
    choices: dict[str, str] = {}  # 저장할 값: 보여줄 말
    required: bool = False


_BELTS = {b: b for b in ("WHITE", "YELLOW", "BLUE", "RED", "ORANGE")}
QUESTIONS = [
    Question(field="current_belt", text="지금 가지고 있는 벨트", why="다음에 채울 항목을 정해요.", kind="choice", choices={"NONE": "없음", **_BELTS}, required=True),
    Question(field="target_belt", text="목표 벨트", why="목표까지 남은 항목을 계산해요.", kind="choice", choices=_BELTS, required=True),
    Question(field="grade", text="학년", why="학년이 정해진 활동을 가려내요.", kind="choice", choices={str(n): f"{n}학년" for n in range(1, 5)}, required=True),
    Question(field="registered_semesters", text="지금까지 등록한 학기 수(이번 학기 포함)", why="'5학기 이상' 같은 조건을 확인해요.", kind="number"),
    Question(field="enrollment", text="학적", why="재학생만 신청할 수 있는 활동이 많아요.", kind="choice", choices={"enrolled": "재학", "leave": "휴학"}, required=True),
    Question(field="college", text="단과대학", why="단과대학이 정해진 활동을 가려내요.", kind="text"),
    Question(field="majors", text="학과나 전공(복수전공은 쉼표로)", why="학과가 정해진 활동을 가려내요.", kind="text"),
    Question(field="extra_semester", text="초과학기인가요?", why="초과학기 학생을 제외하는 활동이 있어요.", kind="yes_no"),
    Question(field="graduating", text="졸업예정(마지막 학기)이거나 졸업유예·수료 상태인가요?", why="졸업예정자를 제외하는 활동이 있어요.", kind="yes_no"),
    Question(field="international", text="외국인 유학생인가요?", why="유학생만 신청할 수 있는 활동이 있어요.", kind="yes_no"),
]


def unanswered(student: Student) -> list[Question]:
    """아직 답하지 않은 질문. 공지에서 필요할 때 다시 물어볼 수 있다."""
    return [q for q in QUESTIONS if getattr(student, q.field) in (None, "", [])]


# --- 신청 조건 -----------------------------------------------------------------

Answer = Literal["pass", "fail"]
_OUT = r"\s*(?:은|는)?\s*(?:모두\s*)?(?:(?:신청|지원|참여)\s*)?(?:제외|불가(?:능)?)"
_ONLY = r"\s*(?:대상|만|(?:신청|지원|참여)\s*가능)"
_WHO = re.compile(r"학생|졸업|수료|대학원|유학")
_IN = r"\s*(?:소속)?\s*(?:학부\s*)?(?:재학생|학부생|학생|전공자|전공생)?\s*(?:만)?\s*(?:대상|(?:신청|지원|참여)\s*가능)?"
_UNIT = r"[가-힣A-Za-z·]{1,20}?(?:대학|대|학과|학부|전공)"


def settle(student: Student, condition: str) -> tuple[Answer | None, str]:
    """조건 한 줄을 내 정보로 판단한다. (결과, 아직 모르는 부분). 분명한 것만 판단하고 나머지는 학생에게 묻는다."""
    head = re.match(r"\s*제외\s*대상\s*[:：]?\s*", condition)
    parts = [p.strip(" .-") for p in re.split(r"\s*[,/•·、]\s*|\s+및\s+", condition[head.end() :] if head else condition) if p.strip(" .-")]
    units = [_unit(p) for p in parts]
    if not head and parts and all(units):  # '공과대학, 자연과학대학 재학생'은 하나만 맞아도 된다.
        answers = [_belongs(student, u) for u in units]
        if True in answers:
            return "pass", ""
        return ("fail", condition) if all(a is False for a in answers) else (None, condition)
    # '초과학기, 휴학생 제외'는 앞의 말까지 모두 제외한다는 뜻이다.
    last = len(parts) if head else max((i + 1 for i, p in enumerate(parts) if re.search(_OUT + "$", p)), default=0)
    left, wanted = [], []
    for index, part in enumerate(parts):
        word = re.sub(r"\s|^\d{1,2}[.)]|^현재", "", re.sub(_OUT + "$|" + _ONLY + "$", "", part))
        mine, said = _mine(student, word), bool(head) or bool(re.search(_OUT + "$", part))
        if not said and index < last and not re.search(r"초과|휴학|졸업|수료|대학원", word):
            # '재학생, 휴학생 제외'의 재학생은 제외가 아니라 대상이다.
            left += [] if mine and "재학생" in word else [part]
        elif index >= last:
            wanted.append((part, mine))
        elif mine:
            return "fail", part if said else f"{part} 제외"
        elif mine is None:
            left.append(part)
    # '재학생, 졸업생'처럼 대상을 여럿 적으면 하나만 맞아도 된다.
    if wanted and not any(mine for _, mine in wanted):
        if all(mine is False for _, mine in wanted):
            return "fail", ", ".join(p for p, _ in wanted)
        left += [p for p, _ in wanted]
    elif any(mine is None and not _WHO.search(p) for p, mine in wanted):
        left += [p for p, mine in wanted if mine is None]
    if not left:
        return "pass", ""
    if len(left) == len(parts):
        return None, condition
    return None, ("제외 대상: " if head else "") + ", ".join(left)


def _mine(student: Student, word: str) -> bool | None:
    """그 말이 나를 가리키는지. 짧고 분명한 말만 판단하고, 다른 말이 섞여 있으면 None이다."""
    checks = {
        r"초과학기(?:학생|자|생)?": student.extra_semester if student.extra_semester is not None else _over(student),
        r"휴학(?:생|자)?": None if student.enrollment is None else student.enrollment == "leave",
        r"(?:학부)?재학생": None if student.enrollment is None else student.enrollment == "enrolled",
        r"(?:일반)?대학원(?:생|재학생)?": False,
        r"외국인(?:유학생|학생)?|유학생": student.international,
        # 졸업예정, 유예, 수료 가운데 무엇인지는 따로 받지 않으므로 해당하면 확인을 청한다.
        r"(?:조기)?졸업(?:예정|유예)?(?:생|자|학생)?|수료(?:생|자)?|마지막학기(?:자|생)?": False if student.graduating is False else None,
    }
    return next((mine for pattern, mine in checks.items() if re.fullmatch(pattern, word)), None)


def _over(student: Student) -> bool | None:
    """건축학과처럼 5년제도 있어 8학기를 넘었다고 초과학기로 단정하지 않는다."""
    return False if student.registered_semesters and student.registered_semesters <= 8 else None


def _unit(part: str) -> str | None:
    found = re.fullmatch(rf"({_UNIT}){_IN}", part)
    # '우리 대학'이나 '이공계 전공'은 정해진 학과의 이름이 아니다.
    if not found or re.search(r"^(?:우리|본|소속|전북|국내|해외|국립|전국|모든|전체|참여|관련|해당|타|각)|계열?(?:전공|학과)$|^(?:복수|부|주|비|다)전공$", found[1]):
        return None
    return found[1]


def _belongs(student: Student, unit: str) -> bool | None:
    if re.search(r"대학?$", unit):
        return _same_college(student.college, unit) if student.college else None
    if not student.majors:
        return None
    stem = lambda name: re.sub(r"\s|(?:학과|학부|전공|과|부)$", "", name)
    return any(stem(m) == stem(unit) for m in student.majors)


def _same_college(mine: str, other: str) -> bool:
    """'농생대'와 '농업생명과학대학'처럼 줄인 이름도 같은 곳으로 본다."""
    short, long = sorted((re.sub(r"\s|과?대학?$", "", n) for n in (mine, other)), key=len)
    if len(short) < 2:
        return short == long
    letters = iter(long)
    return all(letter in letters for letter in short)
