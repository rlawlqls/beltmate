from datetime import date, datetime, time

import pytest

from agent.kdate import days_between, find_clock_range, find_clocks, find_moments, find_months, find_window, find_windows, weekly_days

POSTED = date(2026, 12, 30)


@pytest.mark.parametrize(
    "text, opens, closes",
    [
        ("2026. 12. 31.(목) 10:00 ~ 2027. 1. 4.(월) 15:00", datetime(2026, 12, 31, 10), datetime(2027, 1, 4, 15)),
        ("~12월 31일(목) 낮 12시까지", None, datetime(2026, 12, 31, 12)),
        ("~ ’27. 1. 8.(금)", None, datetime(2027, 1, 8, 23, 59)),
        ("2026년12월14일(월)~ 2027년 1월 7일(목) 오후 5시", datetime(2026, 12, 14), datetime(2027, 1, 7, 17)),
        ("1.5(화) 오후 6시까지", None, datetime(2027, 1, 5, 18)),
        ("12.31. 자정까지", None, datetime(2026, 12, 31, 23, 59)),
        ("1월 5일(화) ~ 7일(목)", datetime(2027, 1, 5), datetime(2027, 1, 7, 23, 59)),
        ("1/15까지", None, datetime(2027, 1, 15, 23, 59)),
    ],
)
def test_window(text, opens, closes):
    window = find_window(text, POSTED)
    assert (window.opens and window.opens.at_start_of_day) == opens
    assert window.closes.at_end_of_day == closes
    assert window.closes.weekday_ok


def test_wrong_weekday_is_flagged():
    assert not find_window("2026년 12월 17일(금) 17:00까지", POSTED).closes.weekday_ok


@pytest.mark.parametrize("text", ["LMS 3.0 시스템", "취업실전1/2/3", "문의 063-219-5301", "추후 공지", "2월 30일(화)까지"])
def test_other_numbers_are_not_dates(text):
    assert find_moments(text, POSTED) == []


def test_single_date_without_meaning_is_not_a_window():
    assert find_window("2027. 1. 27(수) 10:00-18:00", POSTED) is None


def test_clock_ranges():
    assert find_clock_range("15:00~17:00") == (time(15), time(17))
    assert find_clock_range("7, 8, 9교시") == (time(15), time(18))
    assert find_clock_range("17:00~15:00") is None


def test_weekly_days():
    days = days_between(date(2027, 1, 12), date(2027, 1, 28), weekly_days("매주 화,목 15:00~17:00"))
    assert [d.day for d in days] == [12, 14, 19, 21, 26, 28]


@pytest.mark.parametrize("text", ["2027.05.14.(금)", "2027-05-14", "27.5.14.", "’27. 5. 14.", "2027년 5월 14일 금요일"])
def test_year_attached_to_the_month(text):
    assert [m.day for m in find_moments(text, POSTED)] == [date(2027, 5, 14)]


@pytest.mark.parametrize("text", ["버전 1.12.3", "063-270-1234", "학점 4.3/4.5", "26-2학기 1-3", "3.75점"])
def test_numbers_that_are_not_dates(text):
    assert find_moments(text, POSTED) == []


def test_days_listed_without_the_month():
    assert [m.day.day for m in find_moments("1. 12.(화), 13.(수), 18.(월)", POSTED)] == [12, 13, 18]
    assert [m.day.day for m in find_moments("1.15.(금)/1.22.(금) /1.29.(금)", POSTED)] == [15, 22, 29]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("오후 12시 ~ 1시50분", [(time(12), time(13, 50))]),
        ("오후 2~4시", [(time(14), time(16))]),
        ("1차(13:00-13:50), 2차(14:00-14:50)", [(time(13), time(13, 50)), (time(14), time(14, 50))]),
    ],
)
def test_every_clock_range(text, expected):
    assert [(c.start, c.end) for c in find_clocks(text)] == expected


def test_every_window_and_month_range():
    text = "1차: 1.4.(월) ~ 1.6.(수) 18:00 / 2차: 1.11.(월) ~ 1.13.(수) 18:00"
    assert [w.closes.day.day for w in find_windows(text, POSTED)] == [6, 13]
    assert find_months("2027년 1월 ~ 6월", POSTED) == (date(2027, 1, 1), date(2027, 6, 30))
