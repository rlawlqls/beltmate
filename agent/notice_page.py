"""교내공지 페이지를 열어 제목, 본문, 포스터, 첨부로 나누고, 게시판 목록을 읽는다."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from html import unescape
from urllib.parse import quote, urljoin

from .contracts import Attachment, Notice, NoticeImage
from .extract import squash
from .fetch import FetchError, allowed, load
from .html_text import to_text

HOME = "https://www.jbnu.ac.kr"
BOARD = f"{HOME}/web/news/notice/sub01.do?pageIndex={{}}"
_NUMBER = re.compile(r"/Board/(\d+)/detailView\.do")
_BODY = re.compile(r"<!--\s*내용 시작\s*-->(.*?)<!--\s*내용 끝\s*-->", re.S)
_TITLE = re.compile(r'<h2 class="title">(.*?)</h2>', re.S)
_INFO = re.compile(r'<ul class="etc-list">(.*?)</ul>', re.S)
_FILE = re.compile(r"cf_download\('([^']+)'\).*?<p class=\"file-name\">(.*?)</p>", re.S)
_IMAGE = re.compile(r'<img\b[^>]*?\bsrc="([^"]+)"', re.I)
_ROW = re.compile(r"pf_DetailMove\('(\d+)'\)\">(.*?)</a>.*?<li>(\d{4}-\d\d-\d\d)</li>", re.S)
_SIZE = re.compile(r"\s*\(([\d.,]+\s*[KMG]?B)\)\s*$", re.I)


@dataclass(frozen=True)
class Listed:
    """게시판 목록의 한 줄."""

    notice_id: str
    title: str
    posted_at: date


def open_board(page: int, load: Callable[[str], bytes] = load) -> list[Listed]:
    """교내공지 게시판의 목록 한 쪽. 위에 고정한 글은 오래된 것이어도 첫 쪽의 앞에 온다."""
    html = load(BOARD.format(page)).decode("utf-8", errors="replace")
    rows = [Listed(n, to_text(title).replace("\n", " "), date.fromisoformat(day)) for n, title, day in _ROW.findall(html)]
    if not rows:
        raise FetchError("게시판 목록을 읽지 못했습니다. 페이지 모양이 바뀌었을 수 있습니다.")
    return rows


def notice_url(text: str) -> str:
    """공지 번호나 주소를 공지 주소로 바꾼다. 학교 공지가 아니면 ValueError를 낸다."""
    text = text.strip()
    if text.isdigit():
        return f"{HOME}/web/Board/{text}/detailView.do"
    found = _NUMBER.search(text)
    if not found or not allowed(text):
        raise ValueError(f"교내공지 번호나 주소가 아닙니다: {text}")
    return f"{HOME}/web/Board/{found[1]}/detailView.do"


def open_notice(url: str, now: datetime, load: Callable[[str], bytes] = load) -> Notice:
    """공지를 열지 못하거나 공지 모양이 아니면 FetchError를 낸다."""
    return parse_notice(load(url).decode("utf-8", errors="replace"), url, now)


def parse_notice(html: str, url: str, now: datetime) -> Notice:
    number, title, info, body = (p.search(t) for p, t in ((_NUMBER, url), (_TITLE, html), (_INFO, html), (_BODY, html)))
    rows = [to_text(row) for row in re.findall(r"<li>(.*?)</li>", info[1], re.S)] if info else []
    posted = next((d for row in rows if (d := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", row))), None)
    if not (number and title and body and posted):
        raise FetchError("공지 내용을 찾지 못했습니다. 지워졌거나 페이지 모양이 바뀌었을 수 있습니다.")
    images = list(dict.fromkeys(urljoin(url, _escaped(unescape(src))) for src in _IMAGE.findall(body[1])))
    files = []
    for token, name in _FILE.findall(html[:body.start()]):
        name = to_text(name).replace("\n", " ")
        size = _SIZE.search(name)
        files.append(Attachment(
            name=_SIZE.sub("", name), size=size[1] if size else "",
            url=f"{HOME}/async/MultiFile/download.do?file={quote(unescape(token), safe='')}",
        ))
    text, name = to_text(body[1]), to_text(title[1]).replace("\n", " ")
    thin = len(squash(text).replace(squash(name), "")) < 20
    notice = Notice(
        notice_id=number[1], url=url, title=name, department=rows[0] if rows and rows[0] != posted[0] else "",
        posted_at=date(*map(int, posted.groups())), body_text=text, images=[NoticeImage(url=u) for u in images], attachments=files,
        body_status="image_only" if thin and images else "attachment_only" if thin and files else "full", fetched_at=now,
    )
    notice.content_hash = fingerprint(notice)
    return notice


def _escaped(src: str) -> str:
    """파일 주소의 '+'와 '/'는 그대로 보내면 다른 글자로 읽힌다."""
    head, mark, token = src.partition("?file=")
    return f"{head}{mark}{quote(token, safe='%')}" if mark and "&" not in token else src


def fingerprint(notice: Notice) -> str:
    """내용이 같으면 같은 값. 조회수처럼 본문 밖에서 바뀌는 것은 넣지 않는다."""
    parts = [
        squash(notice.title), re.sub(r"\s+", "", notice.body_text), [i.url for i in notice.images],
        [[a.name, a.size, a.url] for a in notice.attachments],
    ]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()
