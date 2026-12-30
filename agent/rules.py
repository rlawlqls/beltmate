"""벨트 규칙과 활동 점수표. 값은 data/*.json에 있다."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from .contracts import Belt, CurrentBelt, PointRecord

LANGUAGE_LEVEL_BY_POINTS = {20: 1, 50: 2, 60: 3, 70: 4, 80: 5, 90: 6}
OPIC_LEVEL = {"IL": 2, "IM1": 3, "IM2": 4, "IM3": 5, "IH": 6, "AL": 6}


@lru_cache
def _load(name: str) -> dict:
    return json.loads((Path(__file__).parent / "data" / name).read_text(encoding="utf-8"))


def belt_rule(belt: Belt) -> dict:
    return _load("belts.json")["belts"][belt]


def activities() -> dict[str, dict]:
    return _load("activities.json")["activities"]


def seasons() -> dict:
    """지난 공지에서 확인한 모집 시기."""
    return _load("seasons.json")


def activity_name(code: str) -> str:
    return activities().get(code, {}).get("name", "분류되지 않은 활동")


def activity_points(code: str) -> float | None:
    """점수가 하나로 정해진 활동만 값을 돌려준다."""
    points = activities().get(code, {}).get("points")
    return float(points) if isinstance(points, (int, float)) else None


def belt_by_total(total_min: float) -> Belt | None:
    for belt, rule in _load("belts.json")["belts"].items():
        if rule["total_min"] == total_min:
            return belt
    return None


def belts_before(current: CurrentBelt, target: Belt) -> list[Belt]:
    """목표 벨트보다 먼저 취득해야 하는 벨트. ORANGE는 중간에 진입할 수 있다."""
    if target == "ORANGE":
        return []
    order: list[Belt] = _load("belts.json")["order"]
    if current == "ORANGE":
        # ORANGE만으로는 앞 단계 취득 여부를 알 수 없다.
        return order[: order.index(target)]
    start = 0 if current == "NONE" else order.index(current) + 1
    return order[start : order.index(target)]


def classify_point(category: str, subcategory: str, program: str, points: float) -> str:
    """JUMP 승인내역 한 줄이 어떤 활동인지 찾는다."""
    for rule in _load("aliases.json")["point_rules"]:
        if rule["category"] not in category:
            continue
        if "subcategory" in rule and not re.search(rule["subcategory"], subcategory):
            continue
        if "not_subcategory" in rule and re.search(rule["not_subcategory"], subcategory):
            continue
        if "program" in rule and not re.search(rule["program"], program):
            continue
        if "points" in rule and rule["points"] != points:
            continue
        return rule["code"]
    return "OTHER"


def code_of(record: PointRecord) -> str:
    return record.activity_code or classify_point(
        record.category, record.subcategory, record.program_name, record.points
    )


def language_levels(records: list[PointRecord]) -> tuple[int, int]:
    """(확실한 등급, 점수로 추정한 등급)을 돌려준다.

    점수표는 해마다 바뀔 수 있어 점수만으로는 등급을 확정하지 않는다.
    같은 시험은 오른 만큼만 추가되므로 시험별로 점수를 더한다.
    """
    certain = 0
    by_exam: dict[str, float] = {}
    for record in records:
        if code_of(record) != "LANG" or record.status != "approved":
            continue
        text = f"{record.subcategory} {record.program_name}".upper()
        certain = max(certain, _level_from_text(text))
        by_exam[record.subcategory] = by_exam.get(record.subcategory, 0) + record.points
    estimated = max((_level_from_points(p) for p in by_exam.values()), default=0)
    return certain, max(certain, estimated)


def _level_from_text(text: str) -> int:
    if "OPIC" in text:
        found = re.search(r"\b(AL|IH|IM\s?[123]|IL)\b", text)
        return OPIC_LEVEL[found.group(1).replace(" ", "")] if found else 0
    found = re.search(r"TOEIC(?!\s*-?\s*S)\D*(\d{3})", text)
    if found:
        score = int(found.group(1))
        return next((lv for lv, cut in ((6, 900), (5, 800), (4, 700), (3, 600), (2, 500)) if score >= cut), 1)
    found = re.search(r"외국어등급\s*(\d)", text)
    return int(found.group(1)) if found else 0


def _level_from_points(points: float) -> int:
    return max((lv for cut, lv in LANGUAGE_LEVEL_BY_POINTS.items() if points >= cut), default=0)
