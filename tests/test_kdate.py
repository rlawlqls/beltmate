from datetime import date, datetime, time

import pytest

from agent.kdate import days_between, find_clock_range, find_moments, find_window, weekly_days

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
