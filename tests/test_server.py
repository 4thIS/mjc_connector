"""원격 진입점 테스트: 내보내는 도구, 로그인 코드 미포함, 바인딩 주소, 허용 Host."""

import asyncio
import subprocess
import sys

from mcp.client import Client

from mjc_connector import server

EXPECTED_TOOLS = {
    "search_notices",
    "get_notice",
    "get_library_seats",
    "list_departments",
    "get_academic_calendar",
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


def test_survey_instructions_only_when_url_is_set():
    assert server.instructions("") is None
    text = server.instructions("https://forms.example/abc")
    assert "https://forms.example/abc" in text
    # 사용자가 요청하지 않은 일을 시키는 문구는 AI 앱이 경계하므로 넣지 않는다
    assert "안내한다" not in text and "한 번만" not in text and "불편" not in text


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
