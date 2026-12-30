"""이미 읽은 공지를 다시 열어 바뀐 것만 알리는지. 학교 서버 대신 같은 모양으로 만든 페이지를 쓴다."""

import re
from datetime import timedelta
from io import BytesIO

import pytest
from PIL import Image

from agent.contracts import Notice
from agent.fetch import FetchError
from agent.notice_page import BOARD, fingerprint, notice_url, open_board, open_notice, parse_notice
from agent.runner import on_notice, on_select
from agent.tools import MemoryServices
from agent.watch import GONE, MAX_TRIES, OFTEN, SELDOM, SOON, check_notices, next_check, read_watched, track, write_watched

from .helpers import snapshot_b, student_b
from .test_semester_flow import D

NOW = D(2026, 9, 1, 9)
URL = "https://www.jbnu.ac.kr/web/Board/{}/detailView.do"
TEXT = "모집대상: 재학생\n큰사람포인트 30점\n신청기간: 2026. 9. 1.(화) ~ {close}\n교육일시: 2026. 9. 14.(월) {time}"


def page(title="면접 교육 참여자 모집", close="9. 10.(목) 17:00", time="14:00~16:00", views=10, files=(), images=(), body=None, posted="2026-09-01"):
    rows = "".join(
        f"""<li><button type="button" onclick="cf_download('{token}')" title="{name} 다운받기"><p class="file-name">{name}\n ({size})\n</p></button></li>"""
        for token, name, size in files
    )
    text = TEXT.format(close=close, time=time) if body is None else body
    return f"""<html><head><title>{title}</title></head><body><img src="/common/file.do?file=banner">
<div class="com-post-hd-01"><h2 class="title">{title}</h2><ul class="etc-list"><!-- 작성자 시작 --><li>취업진로지원과</li>
<li>{posted}</li><li><font>조회수 </font>{views}</li></ul></div><ul class="com-post-files-01">{rows}</ul>
<!-- 내용 시작 --><div>{"".join(f'<img src="/common/file.do?file={i}" alt="">' for i in images)}{"".join(f"<p>{line}</p>" for line in text.split(chr(10)))}</div>
<!-- 내용 끝 --><img src="/common/file.do?file=ad"></body></html>""".encode()


class School:
    """주소마다 정해 둔 것을 돌려주는 학교 서버."""

    def __init__(self, **pages):
        self.files = {URL.format(k.lstrip("n")): v for k, v in pages.items()}
        self.opened = []

    def __call__(self, url):
        self.opened.append(url)
        if url.startswith(BOARD.format("")) and self.files:
            return self.board(int(url.rsplit("=", 1)[1]))
        found = self.files.get(url)
        if found is None:
            raise FetchError("파일을 받지 못했습니다(HTTPStatusError).")
        return found


    def board(self, number):
        """공지 두 개가 한 쪽이다. 새 글이 앞에 온다."""
        found = [(re.search(r"/Board/(\d+)/", u), v.decode(errors="replace")) for u, v in self.files.items()]
        rows = sorted(((int(m[1]), v) for m, v in found if m), key=lambda r: -r[0])[2 * number - 2:2 * number] or [(1, page(title="옛 글", posted="2020-01-01").decode())]
        return "".join(
            f"""<tr><a href="javascript:;" class="title" onclick="pf_DetailMove('{n}')"> <img alt="공지 아이콘"> {re.search('<title>(.*?)</title>', v)[1]}<img alt=""></a>
<ul class="etc-list"><li>{re.search('<li>([0-9]{4}-[0-9-]+)</li>', v)[1]}</li><li class="view-cnt">조회수 1</li></ul></tr>""" for n, v in rows
        ).encode()


class Watcher:
    """공지를 읽고 활동을 고른 학생."""

    def __init__(self, picks=True, **pages):
        self.school, self.services, self.person = School(**pages), MemoryServices(), (student_b(), snapshot_b())
        self.items = []
        for url in list(self.school.files):
            notice = open_notice(url, NOW, self.school)
            run = on_notice(notice, [self.person], self.services, NOW, self.school)
            if picks:
                on_select(*self.person, run.offerings[0], self.services, NOW)
            self.items.append(track(notice, run.offerings, NOW, run.problems))
        self.services.sent.clear()
        self.school.opened.clear()

    def change(self, number="1", **values):
        self.school.files[URL.format(number)] = page(**values)

    def check(self, now=NOW + OFTEN, **options):
        done = check_notices(self.items, [self.person], self.services, now, self.school, sleep=lambda _: None, **options)
        self.items = done.items
        return done

    def due(self, kind="apply"):
        return next(t.due_at for t in self.services.tasks.values() if t.type == kind)

    @property
    def told(self):
        return [n.body for n in self.services.sent.values()]


# --- 공지 페이지 읽기 ---------------------------------------------------------------


def test_page_is_split_into_parts():
    html = page(files=[("a/b+c==", "안내문.hwp", "217.5KB")], images=["x/y+z"]).decode()
    notice = parse_notice(html, URL.format(7), NOW)
    assert (notice.notice_id, notice.title, notice.department, str(notice.posted_at)) == ("7", "면접 교육 참여자 모집", "취업진로지원과", "2026-09-01")
    assert notice.body_text.splitlines()[0] == "모집대상: 재학생" and notice.body_status == "full"
    assert [i.url for i in notice.images] == ["https://www.jbnu.ac.kr/common/file.do?file=x%2Fy%2Bz"]  # 본문 밖의 배너는 뺀다.
    file = notice.attachments[0]
    assert (file.name, file.size) == ("안내문.hwp", "217.5KB") and file.url.endswith("/async/MultiFile/download.do?file=a%2Fb%2Bc%3D%3D")


@pytest.mark.parametrize("values, status", [({"images": ["p"]}, "image_only"), ({"files": [("f", "안내.hwp", "1KB")]}, "attachment_only")])
def test_page_without_text(values, status):
    assert parse_notice(page(body="면접 교육 참여자 모집", **values).decode(), URL.format(7), NOW).body_status == status


def test_error_page_is_not_an_empty_notice():
    with pytest.raises(FetchError):
        parse_notice("<html><title>에러</title></html>", URL.format(7), NOW)


@pytest.mark.parametrize("text", ["221621", URL.format(221621), URL.format(221621) + "?menu=2377"])
def test_notice_number_or_address(text):
    assert notice_url(text) == URL.format(221621)


@pytest.mark.parametrize("text", ["", "공지", "https://example.com/web/Board/1/detailView.do", "https://www.jbnu.ac.kr/web/index.do"])
def test_other_addresses_are_refused(text):
    with pytest.raises(ValueError):
        notice_url(text)


def test_views_and_blanks_do_not_count_as_a_change():
    same = lambda **v: fingerprint(parse_notice(page(**v).decode(), URL.format(1), NOW))
    assert same() == same(views=999) and same() != same(close="9. 9.(수) 17:00")
    assert same(files=[("a", "안내.hwp", "1KB")]) != same(files=[("a", "안내.hwp", "2KB")])


# --- 바뀐 공지 ---------------------------------------------------------------------


def test_new_deadline_reaches_the_task_and_the_student():
    me = Watcher(n1=page())
    assert me.due() == D(2026, 9, 10, 17)
    me.change(close="9. 8.(화) 12:00")
    done = me.check()
    field = done.runs[0].changes[0].fields[0]
    assert (field.kind, me.due()) == ("deadline_earlier", D(2026, 9, 8, 12)) and "9월 10일" in field.text and "9월 8일" in field.text
    assert len(me.told) == 1 and me.items[0].offerings[0].apply_close_at.value == D(2026, 9, 8, 12)
    again = me.check(NOW + 2 * OFTEN)
    assert again.opened == 1 and not again.runs and len(me.told) == 1


def test_same_notice_is_not_read_again():
    me = Watcher(n1=page())
    me.change(views=500)
    done = me.check()
    assert done.opened == 1 and not done.runs and not me.told


def test_wording_change_is_silent():
    me = Watcher(n1=page())
    me.change(body=TEXT.format(close="9. 10.(목) 17:00", time="14:00~16:00") + "\n많은 참여 바랍니다.")
    done = me.check()
    assert done.runs[0].outcome == "no_change" and not me.told


def test_only_the_changed_notice_is_handled():
    me = Watcher(n1=page(), n2=page(title="회계 교육 참여자 모집", time="10:00~12:00"))
    me.change("2", title="회계 교육 참여자 모집", time="15:00~17:00")
    done = me.check()
    assert done.opened == 2 and [r.subject for r in done.runs] == ["2"] and "회계 교육" in done.runs[0].changes[0].name


def test_only_new_files_are_downloaded():
    old, new = ("a", "운영 안내.txt", "1KB"), ("b", "추가 안내.txt", "1KB")
    me = Watcher(n1=page(files=[old]))
    me.items[0].notice.attachments[0].text = "전에 읽은 글"
    me.change(files=[old, new], time="15:00~17:00")
    address = "https://www.jbnu.ac.kr/async/MultiFile/download.do?file="
    me.school.files[address + "b"] = "추가로 알립니다.".encode()
    for _ in range(MAX_TRIES):
        me.check(me.items[0].checked_at + OFTEN)
    assert me.items[0].notice.body_text.endswith("15:00~17:00") and me.items[0].notice.attachments[0].text == "전에 읽은 글"
    assert {u for u in me.school.opened if address in u} == {address + "b"}


def test_unreadable_file_is_tried_again_before_judging():
    """포스터를 잠시 못 읽었다고 활동이 없어졌다고 말하지 않는다."""
    me = Watcher(n1=page())
    me.change(body="면접 교육 참여자 모집", files=[("new", "바뀐 안내.txt", "1KB")])
    now = NOW + OFTEN
    for turn in range(1, MAX_TRIES):
        done = me.check(now)
        assert done.waiting == ["1"] and not done.runs and not me.told and me.items[0].tries == turn
        assert me.items[0].notice.content_hash != "" and me.items[0].offerings[0].apply_close_at.value == D(2026, 9, 10, 17)
        now += SOON
    done = me.check(now)
    assert len(done.runs) == 1 and done.runs[0].problems and me.items[0].tries == 0
    assert me.items[0].offerings[0].apply_close_at.value == D(2026, 9, 10, 17) and me.due() == D(2026, 9, 10, 17)
    assert not me.check(now + OFTEN).runs


def test_value_that_was_not_read_keeps_the_old_one():
    """마감이 새 포스터로 옮겨 갔는데 읽지 못하면, 전에 읽은 마감을 지우지 않는다."""
    me = Watcher(n1=page())
    me.change(body="모집대상: 재학생\n큰사람포인트 30점\n교육일시: 2026. 9. 14.(월) 14:00~16:00\n신청기간은 포스터를 확인해 주세요.", images=["new"])
    now = NOW + OFTEN
    for _ in range(MAX_TRIES):
        done = me.check(now)
        now += SOON
    assert done.runs[0].offerings[0].apply_close_at.value is None
    assert me.items[0].offerings[0].apply_close_at.value == D(2026, 9, 10, 17) and me.due() == D(2026, 9, 10, 17) and not me.told


def test_changed_poster_is_read_by_the_model_once():
    class Reader:
        calls = 0

        def read_images(self, images):
            self.calls += 1
            return TEXT.format(close="9. 7.(월) 17:00", time="14:00~16:00")

    me, model, picture = Watcher(n1=page()), Reader(), BytesIO()
    Image.new("RGB", (400, 400), "white").save(picture, "PNG")
    me.school.files["https://www.jbnu.ac.kr/common/file.do?file=new"] = picture.getvalue()
    me.change(body="면접 교육 참여자 모집", images=["new"])
    assert me.check(model=model).runs and me.due() == D(2026, 9, 7, 17) and model.calls == 1
    me.change(body="면접 교육 참여자 모집 안내", images=["new"])
    assert me.check(NOW + 2 * OFTEN, model=model).runs and model.calls == 1  # 같은 포스터는 다시 읽지 않는다.


def test_file_missed_at_first_is_read_later():
    """처음 읽을 때 잠시 받지 못한 첨부는 공지가 그대로여도 다시 읽는다."""
    me = Watcher(picks=False, n1=page(files=[("a", "운영 안내.hwp", "1KB")]))
    me.items = [track(me.items[0].notice, me.items[0].offerings, NOW, ["운영 안내.hwp: 파일을 받지 못했습니다."])]
    assert me.items[0].tries == 1
    now = NOW + SOON
    for _ in range(MAX_TRIES):
        done = me.check(now)
        now += SOON
    assert not done.runs and me.items[0].tries == 0 and me.items[0].problems and me.check(now).opened == 0


# --- 새 글로 다시 올라온 공지 ----------------------------------------------------------


def test_board_page_is_read():
    rows = open_board(1, School(n1=page(), n2=page(title="회계 교육")))
    assert [(r.notice_id, r.title, str(r.posted_at)) for r in rows] == [("2", "회계 교육", "2026-09-01"), ("1", "면접 교육 참여자 모집", "2026-09-01")]
    with pytest.raises(FetchError):
        open_board(1, lambda _: b"<html></html>")


@pytest.mark.parametrize("title", ["면접 교육 참여자 모집", "[연장] 면접 교육 참여자 모집", "면접 교육 참여자 모집 재안내(~9. 12.까지)"])
def test_extension_posted_as_a_new_notice(title):
    me = Watcher(n1=page(), n2=page(title="회계 교육 참여자 모집", time="10:00~12:00"))
    me.change("5", title=title, close="9. 12.(토) 17:00", posted="2026-09-02")
    me.change("6", title="도서관 좌석 이용 안내", body="도서관을 이용해 주세요.", posted="2026-09-02")
    done = me.check()
    assert done.found == ["5"] and URL.format(6) not in me.school.opened
    assert D(2026, 9, 12, 17) in [t.due_at for t in me.services.tasks.values()] and len(me.services.tasks) == 6  # 활동 둘의 할 일이 늘지 않는다.
    assert len(me.told) == 1 and "9월 12일" in me.told[0]
    # 다음부터는 새 글을 보고, 옛 글은 열지 않는다.
    me.school.opened.clear()
    again = me.check(NOW + 2 * OFTEN)
    assert not again.runs and URL.format(5) in me.school.opened and URL.format(1) not in me.school.opened and len(me.told) == 1


def test_original_notice_cannot_undo_the_new_one():
    me = Watcher(n1=page())
    me.change("5", close="9. 12.(토) 17:00", posted="2026-09-02")
    me.check()
    me.change("1", body=TEXT.format(close="9. 10.(목) 17:00", time="14:00~16:00") + "\n새 공지를 확인해 주세요.")
    assert not me.check(NOW + 2 * OFTEN).runs and me.due() == D(2026, 9, 12, 17)


def test_new_notice_that_does_not_open_is_looked_for_again():
    me = Watcher(n1=page())
    me.change("5", close="9. 12.(토) 17:00", posted="2026-09-02")
    whole = me.school.files[URL.format(5)]
    me.school.files[URL.format(5)] = page(posted="2026-09-02").replace("내용 시작".encode(), b"")
    done = me.check()
    assert "5" in done.failed and me.items[0].looked_at is None
    me.school.files[URL.format(5)] = whole
    assert me.check(NOW + 2 * OFTEN).found == ["5"]


def test_board_is_read_back_to_the_last_look():
    me = Watcher(n1=page())
    for n in range(10, 20):
        me.change(str(n), title=f"다른 안내 {n}", posted="2026-09-02")
    pages = lambda: sum(BOARD.format("") in u for u in me.school.opened)
    me.check(D(2026, 9, 3, 9))
    first = pages()
    me.school.opened.clear()
    me.check(D(2026, 9, 3, 11))
    assert first == 7 and pages() == 1


# --- 열리지 않을 때 ------------------------------------------------------------------


def test_closed_page_is_asked_after_a_day_and_not_cancelled():
    me = Watcher(n1=page(), n2=page(title="회계 교육 참여자 모집", time="10:00~12:00"))
    del me.school.files[URL.format(1)]
    first = me.check()
    assert list(first.failed) == ["1"] and not me.told and me.items[0].failed_since == NOW + OFTEN
    me.check(NOW + OFTEN + GONE)
    me.check(NOW + 2 * OFTEN + GONE)
    assert len(me.told) == 1 and "하루 넘게" in me.told[0] and all(t.status == "todo" for t in me.services.tasks.values())
    me.change()
    me.check(NOW + 3 * OFTEN + GONE)
    assert me.items[0].failed_since is None


def test_school_site_down_is_not_a_missing_notice():
    me = Watcher(n1=page(), n2=page(title="회계 교육 참여자 모집", time="10:00~12:00"))
    pages, me.school.files = me.school.files, {}
    for hours in (1, 26, 50):
        me.check(NOW + timedelta(hours=hours))
    assert not me.told and all(i.failed_since is None and i.checked_at == NOW for i in me.items)
    me.school.files = pages
    assert me.check(NOW + timedelta(hours=51)).opened == 2


# --- 언제 여는지 --------------------------------------------------------------------


def test_how_often_a_notice_is_opened():
    idle, picked = Watcher(picks=False, n1=page()).items[0], Watcher(n1=page()).items[0]
    key = {picked.offerings[0].program_key}
    assert next_check(idle, set(), NOW) == NOW + SELDOM and next_check(picked, key, NOW) == NOW + OFTEN
    assert next_check(idle, set(), D(2026, 9, 9, 9)) == NOW + OFTEN  # 마감이 이틀 안이면 자주 본다.
    assert next_check(idle, set(), D(2026, 9, 12, 9)) is not None and next_check(idle, set(), D(2026, 9, 14, 9)) is None
    assert next_check(picked, key, D(2026, 9, 14, 15)) is not None and next_check(picked, key, D(2026, 9, 14, 18)) is None


def test_not_opened_before_its_time_unless_forced():
    me = Watcher(n1=page())
    assert me.check(NOW + SOON).opened == 0 and me.school.opened == []
    assert me.check(NOW + SOON, force=True).opened == 1


def test_cancelled_activity_is_no_longer_watched():
    me = Watcher(n1=page())
    me.change(title="[취소] 면접 교육 참여자 모집", body="신청자가 적어 면접 교육이 폐강되었습니다.")
    done = me.check()
    assert done.items[0].offerings[0].cancelled and len(me.told) == 1
    assert me.check(NOW + timedelta(hours=9)).opened == 0


def test_login_only_notices_are_not_tracked():
    base = dict(notice_id="c", title="면접 교육", posted_at="2026-09-01")
    assert track(Notice(url=URL.format(1), source="career", **base), [], NOW) is None
    assert track(Notice(url="https://example.com/1", **base), [], NOW) is None


def test_list_survives_a_restart(tmp_path):
    me, path = Watcher(n1=page(files=[("a", "안내.txt", "1KB")])), tmp_path / "local" / "notices.json"
    write_watched(me.items, path)
    assert read_watched(path) == me.items and read_watched(tmp_path / "none.json") == []
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        read_watched(path)
