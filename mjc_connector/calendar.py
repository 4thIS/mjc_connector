"""시연 전용 학사일정 도구.

학교는 학사일정 페이지를 학술제(12/9~10)·본선(12/17~18) 시연에 한해, 시연과 같은 제한으로 쓰게 허락했다.
그래서 이 도구는 시연 전용 서버에만 등록하고(server.py), 그 기간 밖이면 학교에 묻지 않는다.
학교가 조회 시각을 표시해 달라고 했으므로, 학교 페이지에서 값을 받아 온 시각을 결과에 붙인다.
"""

from datetime import date, datetime, timedelta, timezone

from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from common.errors import ToolError
from common.models import CalendarEvent
from tools import academic_calendar

KST = timezone(timedelta(hours=9))
DEMO_DAYS = ((date(2026, 12, 9), date(2026, 12, 10)), (date(2026, 12, 17), date(2026, 12, 18)))


class DemoCalendar(BaseModel):
    events: list[CalendarEvent] = Field(description="학사일정 목록. 학교 페이지에 나온 순서(대체로 시작일순).")
    checked_at: str = Field(
        description="학교 학사일정 페이지에서 이 값을 받아 온 시각(한국 시간, YYYY-MM-DD HH:MM). 일정을 전할 때 함께 알려 준다."
    )


def _now() -> datetime:
    return datetime.now(KST)


def get_academic_calendar(since: str | None = None, until: str | None = None) -> DemoCalendar:
    """명지전문대 학사일정(시험·수강신청·방학 등)을 조회한다. 학교가 허락한 시연 기간에만 쓸 수 있다.

    학교 페이지에 보이는 현재 학기 6개월치만 조회할 수 있다.
    since, until: 기간(YYYY-MM-DD, 당일 포함). 이 기간과 하루라도 겹치는 일정을 모두 돌려준다.
    결과의 checked_at(조회 시각)을 일정과 함께 사용자에게 알려 준다.
    """
    now = _now()
    if not any(start <= now.date() <= end for start, end in DEMO_DAYS):
        raise ToolError("학사일정은 학교가 허락한 시연 기간(12/9~10, 12/17~18)에만 조회합니다.")
    result = academic_calendar.get_academic_calendar(since, until)
    checked = now - timedelta(minutes=result.stale_age_min or 0)
    return DemoCalendar(events=result.events, checked_at=checked.strftime("%Y-%m-%d %H:%M"))


def register(mcp) -> None:
    mcp.tool(
        title="학사일정 조회",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
    )(get_academic_calendar)
