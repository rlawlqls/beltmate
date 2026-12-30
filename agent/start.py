"""처음 시작하기. 내 정보를 한 번 묻고 이 컴퓨터의 local/ 폴더에만 저장한다. 화면이 생기기 전까지 쓰는 명령줄 버전이다."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from .contracts import Model, Student
from .profile import QUESTIONS, Question

PROFILE = Path(os.environ.get("BELTMATE_PROFILE") or Path(__file__).parent.parent / "local" / "profile.json")


class Saved(Model):
    student: Student
    files: list[str] = []  # JUMP 엑셀의 위치. 내용은 저장하지 않는다.


def read_profile(path: Path = PROFILE) -> Saved | None:
    try:
        return Saved(**json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise ValueError(f"저장한 내 정보를 읽지 못했습니다. {path}를 지우고 다시 시작해 주세요.") from error


def write_profile(saved: Saved, path: Path = PROFILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(saved.model_dump_json(indent=1), encoding="utf-8")


def start(ask: Callable[[str], str] = input, say: Callable[[str], None] = print, path: Path = PROFILE) -> Saved:
    before = read_profile(path)
    answers = before.student.model_dump() if before else {}
    say("처음 한 번만 물어볼게요. 답은 이 컴퓨터에만 저장하고, AI 모델에는 보내지 않아요.")
    say("모르거나 답하기 싫은 것은 Enter로 넘어가세요. 필요한 공지가 있을 때만 다시 확인을 부탁드려요.\n" if not before else "바꾸지 않을 것은 Enter로 넘어가세요.\n")
    for number, question in enumerate(QUESTIONS, 1):
        if question.field == "target_belt":  # 이미 가진 벨트는 목표로 고를 수 없다.
            question = _higher(question, answers["current_belt"])
            if answers.get("target_belt") not in question.choices:
                answers["target_belt"] = None
        answers[question.field] = _answer(question, f"{number}/{len(QUESTIONS) + 1}", answers.get(question.field), ask, say)
    files = _files(f"{len(QUESTIONS) + 1}/{len(QUESTIONS) + 1}", before.files if before else [], ask, say)
    saved = Saved(student=Student(**{**{k: v for k, v in answers.items() if v is not None}, "student_id": "local"}), files=files)
    write_profile(saved, path)
    say(f"\n저장했어요. 이제 python -m agent talk 을 실행하면 내 정보로 말해 드려요.\n저장한 곳: {path}")
    return saved


def _higher(question: Question, current: str) -> Question:
    belts = list(question.choices)
    above = belts[belts.index(current) + 1 :] if current in belts else belts
    return question.model_copy(update={"choices": {b: question.choices[b] for b in above or belts[-1:]}})


def _answer(question: Question, number: str, before, ask, say):
    empty = before in (None, "", [])
    say(f"[{number}] {question.text}\n      {question.why}")
    if question.choices:
        say("      " + "  ".join(f"{i}) {label}" for i, label in enumerate(question.choices.values(), 1)))
    now = "" if empty else f" (지금: {_shown(question, before)})"
    while True:
        text = ask(f"  답{' (예/아니요)' if question.kind == 'yes_no' else ''}{now}: ").strip()
        if not text:
            if not empty or not question.required:
                return before
            say("  꼭 필요한 정보예요. 하나를 골라 주세요.")
            continue
        value = _read(question, text)
        if value is not None:
            return value
        say("  다시 적어 주세요." + (" 앞의 번호를 적으시면 돼요." if question.choices else ""))


def _read(question: Question, text: str):
    if question.kind == "choice":
        keys, labels = list(question.choices), list(question.choices.values())
        picked = next((k for k, label in question.choices.items() if text.upper() in (k.upper(), label.upper())), None)
        if picked is None and text.isdigit() and 1 <= int(text) <= len(labels):
            picked = keys[int(text) - 1]
        return int(picked) if picked and picked.isdigit() else picked
    if question.kind == "number":
        found = re.fullmatch(r"(\d{1,2})\s*(?:학기)?", text)
        return int(found[1]) if found and 1 <= int(found[1]) <= 20 else None
    if question.kind == "yes_no":
        return {"예": True, "네": True, "y": True, "yes": True, "아니요": False, "아니오": False, "아뇨": False, "n": False, "no": False}.get(text.lower())
    return [m.strip() for m in re.split(r"[,/]", text) if m.strip()] or None if question.field == "majors" else text


def _shown(question: Question, value) -> str:
    if question.kind == "yes_no":
        return "예" if value else "아니요"
    return ", ".join(value) if isinstance(value, list) else question.choices.get(str(value), str(value))


def _files(number: str, before: list[str], ask, say) -> list[str]:
    say(f"[{number}] JUMP에서 받은 엑셀\n      이미 채운 항목과 들은 활동을 확인해요. 파일을 이 창에 끌어다 놓고 Enter를 누르세요. 다 넣었으면 그냥 Enter.")
    files: list[str] = []
    while text := ask(f"  파일{' (지금: ' + str(len(before)) + '개)' if before and not files else ''}: ").strip():
        path = Path(re.sub(r"^&\s*", "", text).strip().strip("'\""))
        if path.suffix.lower() == ".xlsx" and path.is_file():
            files.append(str(path.resolve()))
        else:
            say("  엑셀 파일(.xlsx)을 찾지 못했어요.")
    return files or before
