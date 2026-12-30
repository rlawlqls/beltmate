"""비서 화면을 이 컴퓨터에서 여는 작은 서버. 시연과 화면 개발에 쓴다.

화면 파일은 frontend/에 있고, 주고받는 값은 screen.Screen과 session.Reply를 그대로 JSON으로 바꾼 것이다.
이 컴퓨터에서만 접속할 수 있다. 여러 사람이 쓰는 로그인과 저장은 담당 B의 서버가 맡는다.
"""

from __future__ import annotations

import base64
import binascii
import json
import threading
from collections.abc import Callable
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .ask import EXAMPLES
from .contracts import Student
from .profile import QUESTIONS
from .session import Reply, Session, check_profile

FRONT = Path(__file__).parent.parent / "frontend"
AVATAR = FRONT / "public" / "bello.png"  # 비서 벨로의 그림
_FILES = {
    "/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
    "/icon.svg": ("public/icon.svg", "image/svg+xml"), "/icon.png": ("public/icon.png", "image/png"), "/manifest.webmanifest": ("public/manifest.webmanifest", "application/manifest+json"),
}
_SMALL, _LARGE = 100_000, 90_000_000
_HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "SAMEORIGIN", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; font-src https://cdn.jsdelivr.net; img-src 'self' data:",
}


class Room:
    """화면을 볼 사람들. 가상 학생과 내 정보를 오갈 수 있다."""

    def __init__(self, sessions: dict[str, Session], who: str, begin: Callable[[Student], Session] | None = None) -> None:
        """begin은 처음 입력한 내 정보로 새 비서를 만드는 함수다."""
        self.sessions, self.who, self.begin = sessions, who, begin
        self.lock = threading.Lock()

    @property
    def now(self) -> Session:
        return self.sessions[self.who]

    def state(self) -> dict:
        s = self.now
        return {
            "screen": s.screen().model_dump(mode="json"), "who": self.who, "mine": s.keep is not None,
            "people": [{"key": k, "label": v.label} for k, v in self.sessions.items()],
            "questions": [q.model_dump() for q in QUESTIONS], "examples": EXAMPLES, "avatar": AVATAR.is_file(),
        }

    def handle(self, path: str, body: dict) -> dict:
        """화면이 보낸 일 하나를 처리한다. 할 수 없으면 ValueError를 낸다."""
        text = lambda key: str(body.get(key) or "")
        if path == "/api/who":
            if text("who") not in self.sessions:
                raise ValueError("그 사람의 자료가 없어요.")
            self.who = text("who")
            return self.state()
        if path == "/api/start":
            if self.begin is None or "me" in self.sessions:
                raise ValueError("이미 내 정보로 쓰고 있어요.")
            fields = {k: v for k, v in body.items() if k in {q.field for q in QUESTIONS} and v not in (None, "", [])}
            if lacks := [q.text for q in QUESTIONS if q.required and q.field not in fields]:
                raise ValueError(f"꼭 필요한 정보예요: {', '.join(lacks)}")
            values = check_profile({**fields, "student_id": "local"}, fields)
            self.sessions["me"], self.who = self.begin(Student(student_id="local", **values)), "me"
            return self.state()
        if path == "/api/now":  # 시연할 때 날짜를 옮겨 본다.
            try:
                moment = datetime.fromisoformat(text("now"))
            except ValueError:
                raise ValueError("날짜를 다시 확인해 주세요.") from None
            for session in self.sessions.values():
                session.now = moment.replace(tzinfo=None)
            return self.state()
        reply = self._reply(path, body, text)
        return {**reply.model_dump(mode="json"), "who": self.who}

    def _reply(self, path: str, body: dict, text: Callable[[str], str]) -> Reply:
        s = self.now
        if path == "/api/act":
            return s.act(text("action"), text("offering_id"), text("start") or None)
        if path == "/api/ask":
            return s.ask(text("text"))
        if path == "/api/undo":
            return s.forget()
        if path == "/api/me":
            return s.edit(body)
        if path == "/api/event":
            return s.add_event(body)
        if path == "/api/event/drop":
            number, weekly = (v if isinstance(v := body.get(k), int) else None for k in ("number", "weekly"))
            return s.drop_event(number, weekly)
        if path == "/api/excel":
            try:
                files = [base64.b64decode(f, validate=True) for f in body.get("files") or []]
            except (binascii.Error, TypeError, ValueError):
                raise ValueError("파일을 읽지 못했어요.") from None
            return s.load_excel(files)
        raise LookupError(path)


def make_server(room: Room, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _allowed(self) -> bool:
            """다른 사이트가 이 서버를 몰래 부르지 못하게 주소를 확인한다."""
            here = {f"{name}:{self.server.server_address[1]}" for name in ("127.0.0.1", "localhost")}
            origin = self.headers.get("Origin")
            return self.headers.get("Host", "") in here and (origin is None or origin.removeprefix("http://") in here)

        def _send(self, code: int, data: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind if kind.startswith("image/") else f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for name, value in _HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, code: int, value: dict) -> None:
            self._send(code, json.dumps(value, ensure_ascii=False).encode(), "application/json")

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if not self._allowed():
                return self._json(403, {"error": "이 주소로는 열 수 없어요."})
            if path == "/api/state":
                with room.lock:
                    return self._json(200, room.state())
            if path == "/avatar.png" and AVATAR.is_file():
                return self._send(200, AVATAR.read_bytes(), "image/png")
            if path in _FILES:
                name, kind = _FILES[path]
                return self._send(200, (FRONT / name).read_bytes(), kind)
            self._json(404, {"error": "없는 주소예요."})

        def do_POST(self) -> None:
            path, size = self.path.split("?")[0], int(self.headers.get("Content-Length") or 0)
            if not self._allowed() or not self.headers.get("Content-Type", "").startswith("application/json"):
                self.close_connection = True
                return self._json(403, {"error": "이 주소로는 열 수 없어요."})
            if size > (_LARGE if path == "/api/excel" else _SMALL):
                self.close_connection = True
                return self._json(413, {"error": "보낸 내용이 너무 커요."})
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("보낸 내용을 읽지 못했어요.")
                with room.lock:
                    value = room.handle(path, body)
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._json(400, {"error": "보낸 내용을 읽지 못했어요."})
            except LookupError:
                return self._json(404, {"error": "없는 주소예요."})
            except ValueError as error:
                return self._json(400, {"error": str(error)})
            self._json(200, value)

        def log_message(self, *args) -> None:  # 질문이 화면에 남지 않게 기록하지 않는다.
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
