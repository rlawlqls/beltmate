"""'칸 | 칸 | 칸'으로 적힌 표에서 머리글을 보고 차수, 일시, 신청기간을 찾는다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 앞에 있는 것부터 맞춰 본다. '신청기간'은 일시가 아니라 신청기간이다.
_COLUMNS = {
    "apply": r".{0,6}?(?:신청|모집|접수)(?:및접수)?(?:기간|기한|일정|일시|마감일?)",
    "time": r"(?:운영|수업|교육|강의|진행)?시간",
    "when": r".{0,6}?(?:일시|일정|일자|날짜|교육일|운영일|기간)(?:[/·및](?:일시|장소|시간))?",
    "round": r"차수|회차|구분|단계|순번|연번|번호|no",
    "course": r"과정",
    "topic": r"(?:특강|강의|교육|프로그램)?주제|프로그램명?|(?:교과목|과목|강좌|강의|과정|행사)명?|교과목명|(?:탐방|참여|멘토링)?기업명?|기업/기관명",
    "seats": r".{0,4}?(?:인원|정원)수?",
    "who": r".{0,4}?(?:대상|자격)",
    "place": r".{0,4}?장소",
}
_CLOSED = re.compile(r"(?:모집|접수|신청)?\s*(?:마감|완료|종료)(?!\s*(?:일|시|전|후))")


@dataclass
class Row:
    cells: dict[str, str]
    text: str

    def get(self, column: str) -> str:
        return self.cells.get(column, "")


@dataclass
class Table:
    names: list[str]
    columns: list[str]
    rows: list[Row] = field(default_factory=list)


def split(line: str) -> list[str]:
    return [cell.strip() for cell in line.split("|")]


def _column(cell: str) -> str:
    name = re.sub(r"[(（][^)）]*[)）]|[^가-힣A-Za-z/·]", "", cell).lower()
    return next((kind for kind, pattern in _COLUMNS.items() if re.fullmatch(pattern, name)), "")


def header(line: str) -> list[str]:
    """머리글 줄이면 칸마다 열의 뜻, 아니면 빈 목록."""
    if "|" not in line or re.search(r"\d", line):
        return []
    columns = [_column(cell) for cell in split(line)]
    return columns if len({c for c in columns if c}) >= 2 else []


def read(text: str, merged: bool = False) -> list[Table]:
    """머리글이 있는 표를 모두 읽는다.

    merged이면 빈칸을 윗줄과 합친 칸으로 본다. 포스터를 옮긴 글은 합친 칸이 비어 있다.
    """
    tables: list[Table] = []
    table: Table | None = None
    above: list[str] = []
    for line in text.splitlines():
        columns = header(line)
        if columns:
            table, above = Table(split(line), columns), []
            tables.append(table)
            continue
        cells = split(line)
        if table is None or not max(2, len(table.columns) - 1) <= len(cells) <= len(table.columns):
            table = None
            continue
        cells += [""] * (len(table.columns) - len(cells))
        if merged and above:
            cells = [cell or before for cell, before in zip(cells, above)]
        above = cells
        named: dict[str, str] = {}
        for column, cell in zip(table.columns, cells):
            if column and cell and cell not in named.get(column, ""):
                named[column] = f"{named[column]} {cell}" if column in named else cell
        table.rows.append(Row(named, line))
    return [t for t in tables if t.rows]


def closed(text: str) -> bool:
    return bool(_CLOSED.search(text))


def label(row: Row) -> tuple[str, str]:
    """(차수나 과정 이름, 주제). '기초과정 1차', 'NCS 기초반'."""
    number = _CLOSED.sub("", row.get("round")).strip()
    if re.fullmatch(r"\d{1,2}", number):
        number += "차"
    return f"{row.get('course')} {number}".strip(), row.get("topic")
