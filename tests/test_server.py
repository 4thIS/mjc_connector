"""원격 진입점 테스트: 내보내는 도구, 로그인 코드 미포함, 바인딩 주소, 허용 Host."""

import asyncio
import subprocess
import sys

import pytest
from mcp.client import Client

from mjc_connector import server

# 공개 주소의 도구. 도서관 좌석은 이용 불가(좌석 시스템 쪽 요청), 학사일정은 시연 주소에만 둔다.
EXPECTED_TOOLS = {
    "search_notices",
    "get_notice",
    "list_departments",
    "search_departments",
    "evaluate_eligibility",
    "get_notice_image",
    "show_notice_image",
}


def test_exports_only_public_tools():
    async def names():
        async with Client(server.mcp) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    assert asyncio.run(names()) == EXPECTED_TOOLS


def test_login_code_is_not_imported():
    code = (
        "import sys; import mjc_connector.server; "
        "bad = [m for m in sys.modules if m == 'auth' or m.startswith('auth.') "
        "or m in ('common.session', 'tools.course_search', 'tools.syllabus')]; print(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_binds_only_inside_the_server():
    assert server.HOST == "127.0.0.1"


def test_instructions_always_say_it_is_not_an_official_service():
    from mjc_connector.disclaimer import DISCLAIMER

    assert DISCLAIMER in server.instructions("") and "AI:ON 2026 출품작" in server.instructions("")
    assert "forms" not in server.instructions("")


def test_survey_instructions_only_when_url_is_set():
    text = server.instructions("https://forms.example/abc")
    assert "https://forms.example/abc" in text
    # 사용자가 요청하지 않은 일을 시키는 문구는 AI 앱이 경계하므로 넣지 않는다
    assert "안내한다" not in text and "한 번만" not in text and "불편" not in text


def test_survey_address_is_given_only_on_the_public_address(monkeypatch):
    """알파 설문에 시연 관람객 응답이 섞이지 않게 시연 서버 안내문에는 설문 주소를 넣지 않는다."""
    monkeypatch.setenv("MJC_SURVEY_URL", "https://forms.example/abc")
    assert "https://forms.example/abc" in server.build().instructions
    assert "https://forms.example/abc" not in server.build(with_calendar=True).instructions


def test_tools_are_instrumented():
    from mjc_connector import usage

    for tool in server.mcp._tool_manager.list_tools():
        assert getattr(tool.fn, "__wrapped__", None) is not None, tool.name
    assert usage.instrument is not None


def test_public_hosts_are_added_to_local_hosts():
    settings = server.transport_security("mjc-mcp.example.dev, other.example.dev")
    assert settings.enable_dns_rebinding_protection
    assert settings.allowed_hosts == server.LOCAL_HOSTS + ["mjc-mcp.example.dev", "other.example.dev"]
    assert server.transport_security("").allowed_hosts == server.LOCAL_HOSTS


def test_eligibility_tool_hides_input_values_in_argument_errors():
    """판정 도구는 등록할 때 인자 검증 오류에서 입력값을 숨기도록 감싼다(T21)."""

    async def call():
        async with Client(server.mcp) as client:
            return await client.call_tool(
                "evaluate_eligibility",
                # 학년 칸 자체가 잘못된 값이라, 감싸기가 없으면 SDK 오류 문구에 그 값(input_value)이 그대로 나온다.
                {"notice_id": "1:BM1:BD1", "profile": {"department": "정보통신공학과", "grade": "비밀값", "status": "재학"}, "extraction": {}},
            )

    result = asyncio.run(call())
    assert result.is_error
    assert "비밀값" not in result.content[0].text and "input_value" not in result.content[0].text


def test_server_title_and_description_show_the_entry_and_disclaimer():
    from mjc_connector.disclaimer import DISCLAIMER

    assert server.mcp.title == "MJC 커넥터 (AI:ON 2026 출품작)"
    assert server.mcp.description == DISCLAIMER


def test_every_tool_is_limited_per_call():
    for tool in server.mcp._tool_manager.list_tools():
        assert getattr(tool.fn, "_mjc_request_budget", False), tool.name


def _tool_names(mcp) -> set[str]:
    async def names():
        async with Client(mcp) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    return asyncio.run(names())


def test_demo_server_adds_only_the_calendar():
    """학사일정은 학교가 시연에 한해 허락했으므로 시연 전용 서버에만 둔다."""
    assert _tool_names(server.demo) == EXPECTED_TOOLS | {"get_academic_calendar"}


def test_demo_tools_are_limited_per_call():
    for tool in server.demo._tool_manager.list_tools():
        assert getattr(tool.fn, "_mjc_request_budget", False), tool.name


def test_only_the_public_address_is_recorded_in_usage_stats(monkeypatch):
    """시연 호출이 학생 시험 운영 통계에 섞이지 않게 시연 서버에는 사용 기록을 달지 않는다."""
    from mjc_connector import usage

    written = []
    monkeypatch.setattr(usage, "_write", written.append)
    server.mcp._tool_manager.get_tool("list_departments").fn()
    server.demo._tool_manager.get_tool("list_departments").fn()
    assert [entry["tool"] for entry in written] == ["list_departments"]


def _paths(app) -> set[str]:
    return {route.path for route in app.routes}


KEY = "0123456789abcdef0123456789abcdef"  # 시험용 키(openssl rand -hex 16 형식)


def test_demo_address_is_opened_only_when_the_key_is_set():
    assert _paths(server.app("")) == {"/mcp"}
    assert _paths(server.app(KEY)) == {"/mcp", f"/{KEY}/mcp"}


@pytest.mark.parametrize(
    "bad",
    ["/mcp", "mcp", "..", "short", KEY[:-1], KEY + "0", KEY.upper(), KEY[:-2] + "/.", "{x}" + KEY[3:], KEY[:-1] + " "],
)
def test_bad_demo_key_keeps_the_alpha_address_running(bad, caplog):
    """시연 키를 잘못 적어도 알파 주소는 멈추지 않는다. 시연 주소만 열지 않고 경고를 남긴다."""
    with caplog.at_level("WARNING"):
        assert _paths(server.app(bad, "fedcba9876543210fedcba9876543210")) == {"/mcp", "/fedcba9876543210fedcba9876543210/mcp"}
    assert "MJC_DEMO_KEY" in caplog.text and bad.strip() not in caplog.text


def test_an_app_keeps_working_after_another_app_is_built():
    from starlette.testclient import TestClient

    first = server.app("")
    server.app("")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    with TestClient(first, base_url="http://127.0.0.1:8001") as client:
        response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
    assert response.status_code == 200


def test_each_path_lists_its_own_tools():
    from starlette.testclient import TestClient

    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(server.app(KEY), base_url="http://127.0.0.1:8001") as client:
        public = client.post("/mcp", json=body, headers=headers).json()["result"]["tools"]
        demo = client.post(f"/{KEY}/mcp", json=body, headers=headers).json()["result"]["tools"]
    assert {t["name"] for t in public} == EXPECTED_TOOLS
    assert {t["name"] for t in demo} == EXPECTED_TOOLS | {"get_academic_calendar"}


ALPHA = "fedcba9876543210fedcba9876543210"  # 시험용 알파 키
PUBLIC = "mjc.example.dev"


def _list_tools(app, base_url, path):
    from starlette.testclient import TestClient

    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    with TestClient(app, base_url=base_url) as client:
        return client.post(path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)


def test_plain_address_is_refused_from_outside(monkeypatch):
    """공개 리포에 적혔던 /mcp로는 밖에서 접속할 수 없다. 서버 안(설치 확인)에서만 열린다."""
    monkeypatch.setenv("MJC_PUBLIC_HOSTS", PUBLIC)
    assert _list_tools(server.app("", ALPHA), f"https://{PUBLIC}", "/mcp").status_code == 421
    assert _list_tools(server.app("", ""), f"https://{PUBLIC}", "/mcp").status_code == 421
    assert _list_tools(server.app("", ALPHA), "http://127.0.0.1:8001", "/mcp").status_code == 200


def test_alpha_address_works_from_outside_without_the_calendar(monkeypatch):
    monkeypatch.setenv("MJC_PUBLIC_HOSTS", PUBLIC)
    app = server.app(KEY, ALPHA)
    assert _paths(app) == {"/mcp", f"/{ALPHA}/mcp", f"/{KEY}/mcp"}
    alpha = _list_tools(app, f"https://{PUBLIC}", f"/{ALPHA}/mcp")
    assert alpha.status_code == 200 and {t["name"] for t in alpha.json()["result"]["tools"]} == EXPECTED_TOOLS


def test_demo_address_still_works_from_outside(monkeypatch):
    monkeypatch.setenv("MJC_PUBLIC_HOSTS", PUBLIC)
    demo = _list_tools(server.app(KEY, ALPHA), f"https://{PUBLIC}", f"/{KEY}/mcp")
    assert {t["name"] for t in demo.json()["result"]["tools"]} == EXPECTED_TOOLS | {"get_academic_calendar"}


@pytest.mark.parametrize("bad", ["alpha", "/mcp", "..", ALPHA[:-1], ALPHA.upper(), "{x}" + ALPHA[3:]])
def test_bad_alpha_key_opens_nothing_outside(bad, caplog):
    with caplog.at_level("WARNING"):
        assert _paths(server.app("", bad)) == {"/mcp"}
    assert "MJC_ALPHA_KEY" in caplog.text and bad not in caplog.text.replace("MJC_ALPHA_KEY", "")


def test_same_key_for_both_does_not_open_the_demo(caplog):
    """두 키가 같으면 알파 참가자가 시연 전용 도구를 쓰거나 주소가 겹치므로 시연 주소를 열지 않는다."""
    with caplog.at_level("WARNING"):
        app = server.app(ALPHA, ALPHA)
    assert [r.path for r in app.routes] == ["/mcp", f"/{ALPHA}/mcp"]
    assert "MJC_DEMO_KEY" in caplog.text and ALPHA not in caplog.text


def test_access_log_is_off(monkeypatch):
    """접속 기록에는 비밀 주소와 접속 주소(IP)가 남으므로 끈다."""
    seen = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kwargs: seen.update(kwargs))
    server.main()
    assert seen["access_log"] is False


def test_budget_wrapper_blocks_the_third_school_request():
    from common import limits
    from mcp.server import MCPServer

    mcp = MCPServer("t")

    @mcp.tool()
    def greedy() -> int:
        sent = 0
        for _ in range(3):
            limits.acquire()
            sent += 1
        return sent

    server.limit_requests_per_call(mcp)
    limits.reset()
    try:
        mcp._tool_manager.get_tool("greedy").fn()
    except limits.LimitError:
        pass
    else:
        raise AssertionError("세 번째 요청이 막히지 않았다")
    finally:
        limits.reset()


def test_instructions_carry_usage_rules_for_the_host():
    """dh-37: 해당 여부는 판정 도구로만 말하고, 학생이 말하지 않은 정보는 가정하지 않으며, 한 질문에 여는 공지 수를 줄인다."""
    text = server.instructions("")
    assert "evaluate_eligibility" in text and "단정하지 않는다" in text
    assert "가정하지 않는다" in text and "묻는다" in text
    assert "3개" in text and "좁혀" in text
    assert "get_notice_image" in text and "show_notice_image" in text  # 이미 연 공지에만(본문은 24시간 캐시)
