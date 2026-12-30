"""JUMP에서 내려받은 엑셀을 읽어 JumpSnapshot으로 바꾼다.

벨트이수현황 파일에는 벨트 이름이 없어 포인트합계 기준 점수로 구분한다.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections.abc import Sequence
from datetime import date, datetime
from typing import NamedTuple
from xml.etree import ElementTree

from .contracts import BeltItem, BeltItemDetail, CurrentBelt, JumpSnapshot, PointRecord
from .rules import belt_by_total, code_of

MAX_FILE = 5 * 1024 * 1024
MAX_UNPACKED = 50 * 1024 * 1024
BOOK_POINTS = 15
_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_POINT_HEADER = {"B": "항목", "C": "세부항목", "D": "프로그램명", "E": "신청일자", "F": "신청점수", "G": "승인구분", "H": "승인일자"}
_SECTIONS = {"벨트필수항목": "required", "벨트선택항목": "elective", "포인트합계": "total"}
_MET = {"이수": True, "취득": True, "미이수": False, "미취득": False}
_STATUS = {"승인": "approved", "반려": "rejected", "신청": "submitted", "대기": "submitted", "승인대기": "submitted", "미승인": "submitted"}


class JumpExcelError(ValueError):
    """학생에게 그대로 보여줄 수 있는 오류."""


def number_of(text: str | None) -> float:
    """'1,650점', '3건' 같은 글에서 숫자만 꺼낸다."""
    found = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    return float(found.group(0).replace(",", "")) if found else 0.0


def read_rows(data: bytes) -> list[dict[str, str]]:
    if len(data) > MAX_FILE:
        raise JumpExcelError("파일이 너무 큽니다. JUMP에서 받은 엑셀인지 확인해 주세요.")
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise JumpExcelError("엑셀(xlsx) 파일이 아닙니다.") from error
    if sum(item.file_size for item in book.infolist()) > MAX_UNPACKED:
        raise JumpExcelError("파일 내용이 너무 큽니다.")
    names = book.namelist()
    sheet = next((n for n in sorted(names) if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), None)
    if sheet is None:
        raise JumpExcelError("엑셀에 시트가 없습니다.")
    shared: list[str] = []
    if "xl/sharedStrings.xml" in names:
        shared = [_text(item) for item in _parse(book.read("xl/sharedStrings.xml"))]
    rows = []
    for row in _parse(book.read(sheet)).iter(f"{_NS}row"):
        cells = {}
        for cell in row.iter(f"{_NS}c"):
            value = cell.find(f"{_NS}v")
            inline = cell.find(f"{_NS}is")
            if value is not None and value.text:
                text = shared[int(value.text)] if cell.get("t") == "s" else value.text
            else:
                text = _text(inline) if inline is not None else ""
            text = re.sub(r"\s+", " ", text).strip()
            if text:
                cells[re.sub(r"\d", "", cell.get("r", ""))] = text
        rows.append(cells)
    return rows


def _parse(data: bytes) -> ElementTree.Element:
    if b"<!DOCTYPE" in data[:2048]:
        raise JumpExcelError("지원하지 않는 형식의 엑셀입니다.")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as error:
        raise JumpExcelError("엑셀 내용을 읽을 수 없습니다.") from error


def _text(node: ElementTree.Element) -> str:
    return "".join(part.text or "" for part in node.iter(f"{_NS}t"))


def detect(rows: list[dict[str, str]]) -> str:
    if rows and rows[0].get("B") == "벨트항목구분":
        return "belt"
    if rows and all(rows[0].get(column) == name for column, name in _POINT_HEADER.items()):
        return "points"
    raise JumpExcelError("벨트이수현황 또는 포인트 승인내역 엑셀이 아닙니다.")


def parse_belt(rows: list[dict[str, str]]) -> list[BeltItem]:
    body = [row for row in rows[2:] if row.get("B") in _SECTIONS]
    total = next((row for row in body if row["B"] == "포인트합계"), None)
    belt = belt_by_total(number_of(total.get("G"))) if total else None
    if belt is None:
        raise JumpExcelError("어느 벨트의 자료인지 알 수 없습니다. 포인트합계 줄을 확인해 주세요.")
    items: dict[tuple[str, str], BeltItem] = {}
    for row in body:
        section = _SECTIONS[row["B"]]
        name = row.get("C", "")
        item = items.setdefault((section, name), BeltItem(belt=belt, section=section, name=name))
        if row.get("D"):
            item.reflected = _MET.get(row["D"])
        # 선택항목의 마지막 줄과 포인트합계는 활동이 아니라 기준 점수를 담은 줄이다.
        if section == "total" or (section == "elective" and row.get("G")):
            item.required, item.short = row.get("G"), row.get("H")
            continue
        item.details.append(
            BeltItemDetail(
                name=row.get("E", ""),
                met=_MET.get(row.get("I", "")),
                earned=number_of(row["F"]) if row.get("F") else None,
                required=row.get("G"),
                short=row.get("H"),
            )
        )
    return list(items.values())


def parse_points(rows: list[dict[str, str]]) -> list[PointRecord]:
    records = []
    seen: dict[str, int] = {}
    for row in rows[1:]:
        if not row.get("B"):
            continue
        status_text = row.get("G", "")
        key = "|".join(row.get(column, "") for column in "BCDEF")
        seen[key] = seen.get(key, 0) + 1
        digest = hashlib.sha256(f"{key}|{seen[key]}".encode()).hexdigest()[:12]
        record = PointRecord(
            point_id=f"p-{digest}",
            category=row["B"],
            subcategory=row.get("C", ""),
            program_name=row.get("D", ""),
            points=number_of(row.get("F")),
            status=_STATUS.get(status_text.replace(" ", ""), "unknown"),
            status_text=status_text,
            submitted_at=_date(row.get("E")),
            decided_at=_date(row.get("H")),
        )
        record.activity_code = code_of(record)
        records.append(record)
    return records


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def build_snapshot(
    files: list[bytes],
    synced_at: datetime,
    current_belt: CurrentBelt | None = None,
    book_points: float | None = None,
) -> JumpSnapshot:
    """엑셀 여러 개를 한 번에 읽는다. 파일 종류와 순서는 상관없다."""
    points: list[PointRecord] | None = None
    items: dict[str, list[BeltItem]] = {}
    for data in files:
        rows = read_rows(data)
        if detect(rows) == "points":
            points = parse_points(rows)
        else:
            parsed = parse_belt(rows)
            items[parsed[0].belt] = parsed
    belt_items = [item for group in items.values() for item in group]
    books = _books(belt_items)
    total = None
    estimate = False
    if points is not None:
        total = sum(r.points for r in points if r.status == "approved")
        in_file = any(r.activity_code == "BOOK" for r in points)
        if book_points is not None:
            total += book_points
        elif not in_file:
            # 독서감상문은 승인내역에 없으므로 권수로 추정한다.
            total += books * BOOK_POINTS
            estimate = True
    return JumpSnapshot(
        synced_at=synced_at,
        current_belt=current_belt,
        total_points=total,
        total_is_estimate=estimate,
        book_count=books if belt_items else None,
        points=points or [],
        points_loaded=points is not None,
        belt_items=belt_items,
    )


class Excel(NamedTuple):
    """받아 둔 엑셀 하나."""

    data: bytes
    at: datetime  # 학생이 올린 때


def kind_of(data: bytes) -> str:
    """승인내역이면 points, 이수현황이면 벨트 이름."""
    rows = read_rows(data)
    return "points" if detect(rows) == "points" else parse_belt(rows)[0].belt


def merge_files(old: Sequence[Excel], new: Sequence[Excel]) -> list[Excel]:
    """같은 종류만 새것으로 바꾼다. 하나씩 올려도 먼저 올린 다른 종류가 지워지지 않는다."""
    return list({kind_of(f.data): f for f in [*old, *new]}.values())


def snapshot_of(files: Sequence[Excel], current_belt: CurrentBelt | None = None) -> JumpSnapshot:
    """따로 올린 엑셀을 함께 읽는다. 점수는 승인내역을 따르므로 언제 자료인지도 승인내역이 있으면 그 파일로 정한다."""
    points = [f.at for f in files if kind_of(f.data) == "points"]
    return build_snapshot([f.data for f in files], min(points or [f.at for f in files]), current_belt)


def _books(items: list[BeltItem]) -> int:
    """읽은 권수. 이미 이수한 항목만 있으면 '최소 몇 권'까지만 알 수 있다."""
    return max(
        (
            int(number_of(detail.required) - number_of(detail.short))
            for item in items
            if item.section == "required" and "독서감상문" in item.name
            for detail in item.details
        ),
        default=0,
    )
