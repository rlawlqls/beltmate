"""가상 학생 자료를 JUMP 엑셀과 같은 모양으로 만든다. 실제 학생 자료는 쓰지 않는다."""

import io
import zipfile
from datetime import date, datetime
from xml.sax.saxutils import escape

from agent.contracts import JumpSnapshot, Notice, PointRecord, Student
from agent.jump_excel import build_snapshot

NOW = datetime(2026, 12, 30, 15, 0)
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def xlsx(rows: list[list]) -> bytes:
    lines = []
    for number, row in enumerate(rows, 1):
        cells = "".join(
            f'<c r="{chr(65 + i)}{number}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>'
            for i, value in enumerate(row)
            if value not in (None, "")
        )
        lines.append(f'<row r="{number}">{cells}</row>')
    sheet = f'<worksheet xmlns="{_NS}"><sheetData>{"".join(lines)}</sheetData></worksheet>'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as book:
        book.writestr("xl/worksheets/sheet1.xml", sheet)
    return out.getvalue()


def belt_xlsx(required: list[tuple], elective: tuple | None, total: tuple) -> bytes:
    """required: (항목명, 이수 여부, [(세부항목, 기준, 부족, 충족)])
    elective: (항목명, 기준, 부족, [(활동, 점수)]), total: (기준, 부족)"""
    rows = [
        ["No.", "벨트항목구분", "벨트항목", "", "세부항목"],
        ["", "", "항목명", "이수여부", "세부항목명", "필수선택", "이수기준", "미이수내용", "이수여부"],
    ]
    word = {True: "이수", False: "미이수"}
    for name, done, details in required:
        for detail, need, short, met in details:
            rows.append(["1", "벨트필수항목", name, word[done], detail, "", need, short, word[met]])
    if elective:
        name, need, short, breakdown = elective
        for activity, points in breakdown:
            rows.append(["1", "벨트선택항목", name, "", activity, f"{points}점", "", "", "취득" if points else "미취득"])
        rows.append(["1", "벨트선택항목", name, word[not short], name, "", need, short, word[not short]])
    need, short = total
    rows.append(["1", "포인트합계", f"필수항목 포함 {need} 이상 취득", word[not short], "대학영역 제외 포인트 총합", "", need, short, word[not short]])
    return xlsx(rows)


def points_xlsx(records: list[tuple]) -> bytes:
    """(항목, 세부항목, 프로그램명, 신청일자, 점수, 승인구분, 승인일자)"""
    header = ["No.", "항목", "세부항목", "프로그램명", "신청일자", "신청점수", "승인구분", "승인일자"]
    return xlsx([header] + [[str(i), *record] for i, record in enumerate(records, 1)])


def blue_xlsx(elective_short: str = "180점", total_short: str = "", field_done: bool = True) -> bytes:
    """필수는 모두 채우고 선택 점수만 모자란 가상 학생 나의 BLUE 이수현황."""
    one = lambda name, done=True: [(name, "1건", "" if done else "1건", done)]
    earned = 300 - int(elective_short.removesuffix("점") or 0)
    return belt_xlsx(
        [
            ("경력계획서", True, one("3학년 경력계획서")),
            ("취업진로지원과 상담 1회", True, one("취업진로지원과 상담 1회")),
            ("독서감상문 3권(JBNU 권장도서 중)", True, [("독서감상문 3권", "9건", "", True)]),
            ("외국어수준 4등급 이상", True, [("TOEIC 4등급 (700 이상)", "1건", "1건", False), ("OPIc 4등급 (IM 2)", "1건", "", True)]),
            ("입사지원서 작성법 집중 교육 1회", True, one("입사지원서 작성법 집중 교육")),
            ("NCS/기업직무적성검사 1회(정답률 40% 이상)", True, one("NCS/기업직무적성검사")),
            ("AI 면접/면접기초교육 中 1회", True, one("면접 기초교육(8시간 이상)")),
            ("기업탐방/인턴십/현장실습 중 1회", field_done, one("기업탐방/인턴십/현장실습 중 1회", field_done)),
        ],
        ("선택 항목 중 300점 취득", "300점", elective_short, [("직무역량 심화교육", earned), ("취업교과목", 0)]),
        ("1100점", total_short),
    )


def white_xlsx(total_short: str = "120점") -> bytes:
    """총점이 모자란 가상 학생 가의 WHITE 이수현황."""
    return belt_xlsx(
        [
            ("대학생활계획서", True, [("1학년 대학생활계획서", "1건", "", True)]),
            ("인성검사, 적성검사 中 택 1", False, [("성격검사(MBTI, LCSI)", "1건", "1건", False), ("진로탐색검사", "1건", "1건", False)]),
            ("독서감상문 3권(JBNU 권장도서 중)", False, [("독서감상문 3권", "3건", "2건", False)]),
            ("외국어수준 2등급 이상", True, [("TOEIC 2등급 (500 이상)", "1건", "", True)]),
        ],
        None,
        ("200점", total_short),
    )


def student_a(**changes) -> Student:
    """가: 1학년, 목표 WHITE, 총점 부족."""
    base = dict(student_id="ga", grade=1, registered_semesters=2, enrollment="enrolled", current_belt="NONE", target_belt="WHITE")
    return Student(**{**base, **changes})


def student_b(**changes) -> Student:
    """나: 3학년 6학기, 목표 BLUE, 선택 점수만 부족."""
    base = dict(student_id="na", grade=3, registered_semesters=6, enrollment="enrolled", current_belt="YELLOW", target_belt="BLUE")
    return Student(**{**base, **changes})


def snapshot_a() -> JumpSnapshot:
    return build_snapshot([white_xlsx()], NOW, "NONE")


def snapshot_b(**changes) -> JumpSnapshot:
    return build_snapshot([blue_xlsx(**changes)], NOW, "YELLOW")


def notices() -> dict[str, "Notice"]:
    """공개된 교내공지에서 담당자 정보와 긴 설명을 뺀 예시."""
    import json
    from pathlib import Path

    from agent.contracts import Notice

    path = Path(__file__).parent.parent / "examples" / "notices" / "notices.json"
    return {row["notice_id"]: Notice(**row) for row in json.loads(path.read_text(encoding="utf-8"))}


ROUNDS = ["1. 7.(목) 14:00~16:00", "1. 8.(금) 10:00~12:00", "1. 9.(토) 14:00~16:00"]


def rounds_notice(title="면접 심화교육 참여자 모집 안내", times=ROUNDS, target="모집대상: 재학생\n", key="s1", points="큰사람포인트 30점\n", **changes) -> Notice:
    """차수마다 활동이 하나씩 생기는 가상 공지."""
    rows = "\n".join(f"{i}차 | 12. 29.(화) ~ 1. 5.(화) 17:00 | {t}" for i, t in enumerate(times, 1))
    base = dict(notice_id=key, url=f"https://example.com/{key}", title=title, department="취업진로지원과", posted_at=date(2026, 12, 29),
                body_text=f"{target}{points}차수 | 신청기간 | 교육일시\n{rows}")
    return Notice(**{**base, **changes})


def record(name, submitted="2026-07-14", status="approved", **changes) -> PointRecord:
    """전에 받은 포인트 기록."""
    return PointRecord(**{**dict(point_id=name + submitted, category="취업지원프로그램", program_name=name, points=30, status=status,
                                 submitted_at=submitted, decided_at=submitted), **changes})
