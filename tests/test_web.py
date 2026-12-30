"""화면 서버. 이 컴퓨터에서 온 요청만 받는다."""

import base64
import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from agent.contracts import JumpSnapshot
from agent.session import Session
from agent.tools import MemoryServices
from agent.web import Room, make_server

from .helpers import blue_xlsx
from .test_screen import NOW, D, session
from .test_semester_flow import activity


@pytest.fixture
def web():
    offering = activity(1, "데이터 교육", D(2026, 9, 5, 18), D(2026, 9, 12, 10))
    blank = lambda student: Session("내 정보", student, JumpSnapshot(synced_at=NOW, origin="manual", current_belt=student.current_belt), [offering], MemoryServices(), NOW, 1, lambda *_: None)
    server = make_server(Room({"na": session(offering)}, "na", blank), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None, headers=None, raw=None):
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        try:
            with urlopen(Request(base + path, data, {"Content-Type": "application/json", **(headers or {})})) as r:
                return r.status, r.read()
        except HTTPError as error:
            return error.code, error.read()

    yield call
    server.shutdown()
    server.server_close()


def test_server_gives_the_page_and_state(web):
    for path, word in [("/", b"BELT Mate"), ("/app.js", b"use strict"), ("/style.css", b"--b"), ("/icon.svg", b"<svg"), ("/icon.png", b"PNG"), ("/manifest.webmanifest", "벨트메이트".encode())]:
        code, data = web(path)
        assert code == 200 and word in data
    code, data = web("/avatar.png")
    assert code == 200 and data.startswith(b"\x89PNG")
    state = json.loads(web("/api/state")[1])
    assert state["avatar"] is True and state["who"] == "na" and state["screen"]["cards"][0]["name"] == "데이터 교육" and state["mine"] is False


def test_server_handles_buttons_and_first_start(web):
    code, data = web("/api/act", {"action": "select", "offering_id": json.loads(web("/api/state")[1])["screen"]["cards"][0]["rows"][0]["offering_id"]})
    assert code == 200 and json.loads(data)["sheet"]["steps"]
    assert json.loads(web("/api/ask", {"text": "뭐가 남았어?"})[1])["answer"]["lines"]
    assert web("/api/start", {"grade": 2})[0] == 400  # 꼭 필요한 답이 없다.
    code, data = web("/api/start", {"current_belt": "YELLOW", "target_belt": "BLUE", "grade": 2, "enrollment": "enrolled"})
    assert code == 200, data.decode()
    assert json.loads(data)["who"] == "me"
    assert web("/api/excel", {"files": [base64.b64encode(blue_xlsx()).decode()]})[0] == 200
    assert web("/api/excel", {"files": ["한글"]})[0] == 400


def test_server_refuses_strangers(web):
    assert web("/api/state", headers={"Host": "evil.example"})[0] == 403
    assert web("/api/ask", {"text": "a"}, {"Origin": "https://evil.example"})[0] == 403
    assert web("/api/ask", {"text": "a"}, {"Content-Type": "text/plain"})[0] == 403
    assert web("/api/ask", raw=b"[]")[0] == 400 and web("/api/ask", raw=b"{")[0] == 400
    assert web("/../.env")[0] == 404 and web("/.env")[0] == 404 and web("/api/none", {})[0] == 404
