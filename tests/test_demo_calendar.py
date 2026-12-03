"""시연 전용 학사일정 도구: 학교가 허락한 시연 기간 밖이면 학교에 묻지 않고, 받은 값에는 조회 시각을 붙인다."""

from datetime import datetime
from types import SimpleNamespace

import pytest

from common.errors import ToolError
from common.models import AcademicCalendar, CalendarEvent
from mjc_connector import demo_calendar as calendar


def _at(month, day, hour=12, minute=0):
    return datetime(2026, month, day, hour, minute, tzinfo=calendar.KST)


@pytest.fixture
def school(monkeypatch):
    """학교 학사일정 조회를 가로채 부른 인자(calls)를 기록하고, 캐시 나이(stale_age_min)를 정해 돌려준다."""
    state = SimpleNamespace(calls=[], stale_age_min=None)

    def fake(since=None, until=None):
        state.calls.append((since, until))
        return AcademicCalendar(
            events=[CalendarEvent(name="2학기 기말고사", start="2026-12-08", end="2026-12-14")],
            stale_age_min=state.stale_age_min,
        )

    monkeypatch.setattr(calendar.academic_calendar, "get_academic_calendar", fake)
    return state


def _use_time(monkeypatch, now):
    monkeypatch.setattr(calendar, "_now", lambda: now)


@pytest.mark.parametrize(
    "now",
    [_at(12, 8, 23, 59), _at(12, 11, 0, 0), _at(12, 16, 23, 59), _at(12, 19, 0, 0), _at(11, 30)],
)
def test_outside_demo_days_does_not_ask_the_school(monkeypatch, school, now):
    _use_time(monkeypatch, now)
    with pytest.raises(ToolError):
        calendar.get_academic_calendar()
    assert school.calls == []


@pytest.mark.parametrize(
    "now", [_at(12, 9, 0, 0), _at(12, 10, 23, 59), _at(12, 17, 0, 0), _at(12, 18, 23, 59)]
)
def test_demo_days_return_the_school_calendar(monkeypatch, school, now):
    _use_time(monkeypatch, now)
    result = calendar.get_academic_calendar()
    assert [e.name for e in result.events] == ["2학기 기말고사"]
    assert school.calls == [(None, None)]


def test_period_arguments_are_passed_to_the_school_lookup(monkeypatch, school):
    _use_time(monkeypatch, _at(12, 9))
    calendar.get_academic_calendar(since="2026-12-01", until="2026-12-31")
    assert school.calls == [("2026-12-01", "2026-12-31")]


def test_checked_at_is_now_when_just_fetched(monkeypatch, school):
    _use_time(monkeypatch, _at(12, 9, 14, 5))
    assert calendar.get_academic_calendar().checked_at == "2026-12-09 14:05"


def test_checked_at_goes_back_by_the_cache_age(monkeypatch, school):
    school.stale_age_min = 30
    _use_time(monkeypatch, _at(12, 9, 14, 5))
    assert calendar.get_academic_calendar().checked_at == "2026-12-09 13:35"
