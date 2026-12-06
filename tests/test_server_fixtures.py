"""원격 진입점 통합 테스트(mj-05): MCP 도구가 fixture로 동작하고, 학교에 요청하지 않으며,
도구 설명이 없는 도구를 가리키지 않고, 서버 안쪽 주소에만 연다.

fixture는 고정한 hackathon_mjc_mcp 커밋(pyproject.toml)의 tests/fixtures에서 바이트 그대로 가져왔다.
"""

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

import httpx
import pytest
from mcp.client import Client

from common import cache, limits
from mjc_connector import demo_calendar, server
from tools import academic_calendar, notices

FIXTURES = Path(__file__).parent / "fixtures"
PAGES = {
    notices.LIST_URL: "notices_academic.html",
    notices.VIEW_URL: "notice_detail.html",
    academic_calendar.CALENDAR_URL: "academic_calendar.html",
}


@pytest.fixture
def school(monkeypatch, tmp_path):
    """학교 요청을 fixture로 바꾸고, 실제 네트워크로 나가는 요청은 실패로 만든다. 받은 주소를 돌려준다."""
    requested = []

    def fake_fetch(url, params=None, **kwargs):
        requested.append(url)
        return (FIXTURES / PAGES[url]).read_bytes()

    def no_network(*args, **kwargs):
        raise AssertionError("테스트에서 실제 네트워크 요청이 나갔다")

    monkeypatch.setattr(notices, "fetch", fake_fetch)
    monkeypatch.setattr(academic_calendar, "fetch", fake_fetch)
    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(cache, "CACHE_DIR", tmp_path)
    monkeypatch.delenv("MJC_USAGE_LOG", raising=False)
    limits.reset()
    yield requested
    limits.reset()


def _call(mcp, name: str, arguments: dict):
    async def call():
        async with Client(mcp) as client:
            return await client.call_tool(name, arguments)

    result = asyncio.run(call())
    assert not result.is_error, result.content[0].text
    return result.structured_content


def test_search_notices_works_on_the_fixture(school):
    data = _call(server.mcp, "search_notices", {"category": "academic"})
    assert data["notices"]
    assert all(re.fullmatch(r"169:BM[0-9]+:BD[0-9]+", n["notice_id"]) for n in data["notices"])
    assert school == [notices.LIST_URL]


def test_get_notice_works_on_the_fixture(school):
    notice_id = _call(server.mcp, "search_notices", {"category": "academic"})["notices"][0]["notice_id"]
    detail = _call(server.mcp, "get_notice", {"notice_id": notice_id})
    assert detail["title"] and detail["body"]
    assert detail["source_url"].startswith(notices.VIEW_URL)
    assert school == [notices.LIST_URL, notices.VIEW_URL]


def test_list_departments_needs_no_school_request(school):
    data = _call(server.mcp, "list_departments", {})
    assert data["departments"]
    assert school == []


def test_demo_calendar_works_on_the_fixture(school, monkeypatch):
    monkeypatch.setattr(demo_calendar, "_now", lambda: datetime(2026, 12, 9, 10, 0, tzinfo=demo_calendar.KST))
    data = _call(server.demo, "get_academic_calendar", {})
    assert data["events"]
    assert data["checked_at"] == "2026-12-09 10:00"
    assert school == [academic_calendar.CALENDAR_URL]


# 두 리포의 도구 이름은 모두 이 동사로 시작한다(search_notices, get_syllabus, list_departments, show_notice_image 등).
# 경계는 ASCII로 잡는다. \b는 한글도 단어 글자로 봐서 "search_notices로"처럼 조사가 붙은 이름을 놓친다.
_TOOL_NAME = re.compile(r"(?<![A-Za-z0-9_])(?:get|search|list|show|evaluate)_[a-z_]+(?![A-Za-z0-9_])")


def test_tool_name_pattern_finds_names_followed_by_korean_particles():
    text = "search_notices로 찾고 get_library_seats를 쓰세요. (list_departments)"
    assert _TOOL_NAME.findall(text) == ["search_notices", "get_library_seats", "list_departments"]


@pytest.mark.parametrize("mcp", [server.mcp, server.demo], ids=["public", "demo"])
def test_descriptions_mention_only_tools_on_the_same_server(mcp):
    async def read():
        async with Client(mcp) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(read())
    names = {tool.name for tool in tools}
    for tool in tools:
        text = (tool.description or "") + json.dumps(tool.input_schema, ensure_ascii=False)
        text += json.dumps(tool.output_schema or {}, ensure_ascii=False)
        assert set(_TOOL_NAME.findall(text)) <= names, tool.name
    assert set(_TOOL_NAME.findall(mcp.instructions or "")) <= names


def test_main_binds_only_inside_the_server(monkeypatch):
    seen = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    monkeypatch.delenv("MJC_DEMO_KEY", raising=False)
    server.main()
    assert seen["host"] == "127.0.0.1"
