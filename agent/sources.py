"""공지 본문, 포스터, 첨부파일의 글을 한데 모은다."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .contracts import Notice
from .fetch import FetchError
from .llm import ModelError, NoticeModel
from .readers import MAX_TILES, ReadResult, read_file

MAX_ATTACHMENTS = 5
Loader = Callable[[str], bytes]


@dataclass
class Source:
    name: str
    kind: str  # title, body, poster, attachment
    text: str


@dataclass
class Bundle:
    sources: list[Source] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(f"[{s.name}]\n{s.text}" for s in self.sources)


def collect(notice: Notice, load: Loader | None = None, model: NoticeModel | None = None) -> Bundle:
    """읽지 못한 자료는 조용히 넘기지 않고 problems에 남긴다."""
    bundle = Bundle([Source("제목", "title", notice.title)])
    if notice.body_text.strip():
        bundle.sources.append(Source("본문", "body", _tidy(notice.body_text)))
    if notice.body_status == "login_required":
        bundle.problems.append("로그인해야 볼 수 있는 공지입니다.")
    seen: set[str] = set()
    for number, image in enumerate(notice.images, 1):
        name = "포스터" if len(notice.images) == 1 else f"포스터 {number}"
        _add(bundle, name, "poster", image.text, image.url, load, model, seen)
    if len(notice.attachments) > MAX_ATTACHMENTS:
        bundle.problems.append(f"첨부 {len(notice.attachments)}개 중 {MAX_ATTACHMENTS}개까지만 읽었습니다.")
    for attachment in notice.attachments[:MAX_ATTACHMENTS]:
        _add(bundle, attachment.name, "attachment", attachment.text, attachment.url, load, model, seen)
    return bundle


def _add(bundle, name, kind, text, url, load, model, seen) -> None:
    if text is None:
        if load is None:
            bundle.problems.append(f"{name}: 아직 읽지 않았습니다.")
            return
        text, problems = read_material(name, url, load, model, seen)
        bundle.problems += problems
    if text and text.strip():
        bundle.sources.append(Source(name, kind, _tidy(text)))


def read_material(
    name: str, url: str, load: Loader, model: NoticeModel | None = None, seen: set[str] | None = None
) -> tuple[str, list[str]]:
    """포스터나 첨부 하나를 내려받아 (글, 읽지 못한 이유)를 돌려준다. seen에 있는 같은 파일은 건너뛴다."""
    try:
        data = load(url)
    except FetchError as error:
        return "", [f"{name}: {error}"]
    if seen is not None:
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            return "", []
        seen.add(digest)
    result = read_file(name, data)
    problems = [result.problem] if result.problem else []
    return _with_images(problems, name, result, model), problems


def _with_images(problems: list[str], name: str, result: ReadResult, model: NoticeModel | None) -> str:
    if not result.images:
        return result.text
    if model is None:
        problems.append(f"{name}: 이미지라서 AI 모델 없이는 읽을 수 없습니다.")
        return result.text
    if len(result.images) >= MAX_TILES:
        problems.append(f"{name}: 이미지가 길어 일부만 읽었을 수 있습니다.")
    try:
        return f"{result.text}\n{model.read_images(result.images)}".strip()
    except ModelError as error:
        problems.append(f"{name}: {error}")
        return result.text


def _tidy(text: str) -> str:
    lines = (re.sub(r"[ \t\xa0\u200b]+", " ", line).strip() for line in text.splitlines())
    return "\n".join(line for line in lines if line.strip(" |"))
