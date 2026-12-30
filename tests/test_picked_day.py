"""여러 날 중 하루만 가는 활동. 고른 날만 일정에 넣고 그날을 기준으로 이어 간다. 학생과 활동은 모두 가상이다."""

from datetime import datetime

import pytest

from agent.contracts import EventEntry, Preference
from agent.follow import FileServices, follow
from agent.marks import check_ins
from agent.match import overlaps
from agent.runner import _follow, _Log, on_mark, on_select
from agent.changes import compare_offerings
from agent.tasks import my_days
from agent.tools import MemoryServices

from .helpers import snapshot_b, student_b
from .test_screen import BUSY, NOW, D, session
from .test_semester_flow import activity

DAYS = [D(2026, 9, d, 10) for d in (12, 14, 19)]  # 토, 월, 토


def choose(days=DAYS, **changes):
    return activity(1, "면접 교육", D(2026, 9, 5, 18), list(days), attendance_rule="choose_one", **changes)


def belt_days(screen):
    return [e.day.day for e in screen.entries if e.kind == "belt"]


def events(services):
    return {k.rsplit(":", 2)[-2] if k[-1].isdigit() else k.rsplit(":", 1)[-1]: e.start for k, e in services.events.items()}


# --- 화면 ----------------------------------------------------------------------


def test_only_the_picked_day_is_on_my_schedule():
    s, offering = session(choose()), choose()
    before = s.screen()
    assert belt_days(before) == []  # 고르기 전에는 신청 마감만 보인다.
    assert [r.button for r in before.cards[0].rows] == ["9/12(토)에 할게요", "9/14(월)에 할게요", "9/19(토)에 할게요"]
    reply = s.act("select", offering.offering_id, "2026-09-14T10:00:00")
    assert belt_days(reply.screen) == [14]
    assert reply.sheet.steps[-1].name == "9/14(월) 10:00 참여하기"
    assert events(s.services)["session"] == D(2026, 9, 14, 10)


def test_unknown_day_is_left_out():
    s, offering = session(choose()), choose()
    reply = s.act("select", offering.offering_id)
    assert belt_days(reply.screen) == [] and "session" not in events(s.services)
    assert reply.sheet.steps[-1].name == "고른 날에 참여하기" and [e for e in reply.screen.entries if e.kind == "deadline"]


@pytest.mark.parametrize("start", ["2026-09-13T10:00", "2026-09-14T11:00", "내일"])
def test_day_that_is_not_in_the_notice_is_refused(start):
    s = session(choose())
    with pytest.raises(ValueError):
        s.act("select", choose().offering_id, start)
    assert not s.services.tasks


def test_last_remaining_day_needs_no_choice():
    s = session(choose(), now=D(2026, 9, 15, 9))
    s.offerings = [choose(apply_close_at=choose().apply_close_at.model_copy(update={"value": D(2026, 9, 17, 18)}))]
    assert belt_days(s.act("select", s.offerings[0].offering_id).screen) == [19]


def test_picking_another_day_after_removing_it():
    s, key = session(choose()), choose().offering_id
    s.act("select", key, "2026-09-14T10:00")
    gone = s.act("missed", key).screen
    assert belt_days(gone) == [] and len(gone.cards[0].rows) == 3 and not s.services.events
    again = s.act("select", key, "2026-09-19T10:00").screen
    assert belt_days(again) == [19] and [g.stage for g in again.going] == ["chosen"]
    assert events(s.services)["session"] == D(2026, 9, 19, 10)


def test_undo_brings_back_the_same_day():
    s, key = session(choose()), choose().offering_id
    s.act("select", key, "2026-09-14T10:00")
    s.act("missed", key)
    assert belt_days(s.act("undo", key).screen) == [14] and events(s.services)["session"] == D(2026, 9, 14, 10)


def test_recommended_day_is_the_one_that_is_said():
    """취향으로 고른 날과 화면에서 미리 골라 둔 날이 같아야 한다."""
    card = session(choose(), preference=Preference(avoid_days=["SAT"])).screen().cards[0]
    assert card.pick_start == D(2026, 9, 14, 10) and "9/14(월)" in card.why and card.hint.startswith("9월 14일")
    assert card.buttons[0].start == D(2026, 9, 14, 10)


# --- 다녀온 뒤와 겹침 ----------------------------------------------------------------


def test_asks_after_the_picked_day():
    s, key = session(choose()), choose().offering_id
    s.act("select", key, "2026-09-14T10:00")
    said = s.act("applied", key)
    assert "9/14(월) 10:00에 참여" in said.lines[0] and "9/12" not in said.lines[0]
    s.now = D(2026, 9, 12, 20)
    with pytest.raises(ValueError):
        s.act("attended", key)
    s.now = D(2026, 9, 14, 18)
    assert s.screen().going[0].ask  # 마지막 날(19일)까지 기다리지 않는다.
    assert s.act("attended", key).screen.going[0].stage == "attended"


def test_other_activities_are_compared_with_the_picked_day():
    services, offering = MemoryServices(), choose()
    on_select(student_b(events=BUSY), snapshot_b(), offering, services, NOW, start=DAYS[1])
    mine = my_days([offering], list(services.tasks.values()))
    assert overlaps(activity(2, "회계 교육", D(2026, 9, 6), D(2026, 9, 14, 11)), mine, NOW)
    assert not overlaps(activity(3, "통계 교육", D(2026, 9, 6), D(2026, 9, 12, 11)), mine, NOW)


def test_day_survives_a_restart(tmp_path):
    path, offering = tmp_path / "tasks.json", choose()
    on_select(student_b(events=BUSY), snapshot_b(), offering, FileServices(path), NOW, start=DAYS[1])
    kept = FileServices(path)
    assert [s.date.day for s in my_days([offering], list(kept.tasks.values()))[0].sessions] == [14]


def test_older_saved_tasks_still_open():
    """날짜를 저장하기 전에 고른 활동은 어느 날인지 모르는 것으로 본다."""
    services, offering = MemoryServices(), choose()
    on_select(student_b(events=BUSY), snapshot_b(), offering, services, NOW)
    row = check_ins(snapshot_b(), [offering], list(services.tasks.values()), NOW)
    assert row[0].stage == "chosen" and len(my_days([offering], list(services.tasks.values()))[0].sessions) == 3


def test_follow_command_picks_a_day():
    services, said, answers = MemoryServices(), [], iter(["2", ""])
    follow(student_b(events=[EventEntry(start=D(2026, 9, 30, 9), end=D(2026, 9, 30, 10))]), snapshot_b(), [choose()], services, NOW,
           ask=lambda _: next(answers), say=said.append)
    assert next(t for t in services.tasks.values() if t.type == "attend").picked_at in DAYS


# --- 공지가 바뀌었을 때 --------------------------------------------------------------


def changed(after):
    """14일을 고른 뒤 공지가 바뀌었을 때 받는 알림과 캘린더."""
    services, before, student = MemoryServices(), choose(), student_b(events=BUSY)
    on_select(student, snapshot_b(), before, services, NOW, start=DAYS[1])
    log = _Log("notice.changed", "1", NOW)
    _follow(student, snapshot_b(), [(before, after, compare_offerings(before, after))], services, NOW, log, [after])
    return [n.body for n in services.sent.values()], events(services)


def test_change_of_another_day_is_not_told():
    told, saved = changed(choose([DAYS[0], DAYS[1], datetime(2026, 9, 21, 10)]))
    assert told == [] and saved["session"] == DAYS[1]


def test_new_time_of_my_day_moves_the_calendar():
    told, saved = changed(choose([DAYS[0], datetime(2026, 9, 14, 15), DAYS[2]]))
    assert len(told) == 1 and "9/14" in told[0] and "9/12" not in told[0]
    assert saved["session"] == datetime(2026, 9, 14, 15)


def test_my_day_disappears():
    told, saved = changed(choose([DAYS[0], DAYS[2]]))
    assert told and "session" not in saved and "deadline" in saved


def test_marks_go_through_on_mark_as_well():
    services, offering, student = MemoryServices(), choose(), student_b(events=BUSY)
    on_select(student, snapshot_b(), offering, services, NOW, start=DAYS[1])
    said, _ = on_mark(student, snapshot_b(), offering, "applied", services, NOW)
    assert "9/14(월)" in said.check_in.text and "중 고르신 날" not in said.check_in.text
