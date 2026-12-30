"""추천 알림은 비서의 말로 보낸다."""

from datetime import datetime

from agent.assistant import tell
from agent.contracts import EventEntry
from agent.runner import on_notice, on_select
from agent.tools import MemoryServices

from .helpers import NOW, rounds_notice, snapshot_a, snapshot_b, student_a, student_b

WORK = EventEntry(start=datetime(2027, 1, 7, 13), end=datetime(2027, 1, 7, 17), label="아르바이트")
RED = student_b(current_belt="BLUE", target_belt="RED", events=[WORK])


def test_unclear_required_activity_is_not_missed():
    services = MemoryServices([])
    on_notice(rounds_notice(target=""), [(RED, snapshot_b())], services, NOW)
    (sent,) = services.sent.values()
    assert sent.title.startswith("확인이 필요한 필수 활동: 면접 심화교육") and "확인할 것" in sent.body


def test_unclear_points_only_activity_is_not_pushed():
    services = MemoryServices([])
    on_notice(rounds_notice(target=""), [(student_a(), snapshot_a())], services, NOW)
    assert not services.sent


def test_notification_speaks_like_the_assistant_and_once():
    services, person = MemoryServices([]), (RED, snapshot_b())
    found = on_notice(rounds_notice(), [person], services, NOW).offerings
    on_notice(rounds_notice(), [person], services, NOW)
    (sent,) = services.sent.values()
    assert "2차 어떠세요?" in sent.body
    on_select(*person, found[1], services, NOW)
    chosen = tell(*person, found, NOW, [found[1]])[0]
    assert chosen.quiet and "이미 고르신 활동이에요." in chosen.text
