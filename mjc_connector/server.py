"""원격 MCP 서버 진입점(Streamable HTTP).

학교가 이용을 허락한 공지 게시판 공개 글을 다루는 도구(공지 목록·본문·이미지)와 학과 목록, 공지 해당 여부 판정 도구만 등록한다.
도서관 좌석 도구는 좌석 시스템 쪽이 서버 부하를 이유로 허락하지 않아 등록하지 않는다. 학사일정 도구는 학교가
학술제·본선 시연에 한해 허락했으므로, 주소를 공개하지 않는 시연 주소(MJC_DEMO_KEY)에만 둔다. 로그인이 필요한 도구(강좌 검색·강의계획서)와
로그인 도우미는 불러오지 않는다. 여러 학생의 계정·세션을 다루는 문제는 별도 설계가 필요하다.

- 서버 안쪽 주소(127.0.0.1)에만 열고, 공개는 앞단의 터널이 맡는다.
- 요청 간격 제한(common/http.py)이 프로세스 메모리에 있으므로 프로세스는 하나만 띄운다.

환경 변수
- PORT: 열 포트(기본 8001)
- MJC_PUBLIC_HOSTS: 터널이 넘기는 공개 주소(쉼표로 여러 개). 이 주소의 Host만 추가로 허용한다
- MJC_CACHE_DIR: 대체 캐시 폴더(hackathon_mjc_mcp의 common/cache.py)
- MJC_USAGE_LOG: 시험 운영 기록 파일(mjc_connector/usage.py). 없으면 기록하지 않는다
- MJC_REQUEST_LOG: 학교 서버 요청 기록 파일(common/limits.py). 시각·성공 여부·실패 종류만 적는다. 하루 상한을
  재시작 뒤에도 이어 세는 데 쓰므로 서비스 설정(deploy/mjc-connector.service)에서 늘 켠다
- MJC_SURVEY_URL: 시험 운영 설문 주소. 있으면 사용자가 의견·설문을 물을 때 AI가 알려 줄 수 있게 서버 안내문에 넣는다
- MJC_DEMO_KEY: 시연 주소(/<키>/mcp)의 키. 소문자 hex 32자리(openssl rand -hex 16). 없거나 형식이 틀리면 시연 주소를 열지 않는다.
  주소를 아는 사람은 누구나 접속할 수 있으므로 리포·문서·화면에 적지 않는다
"""

import contextlib
import functools
import logging
import os
import re
import sys

import uvicorn
from mcp.server import MCPServer
from starlette.applications import Starlette
from mcp.server.transport_security import TransportSecuritySettings
from common import limits
from tools import departments, notices

from mjc_connector import demo_calendar
from mjc_connector import tool as eligibility_tool

from mjc_connector import notice_image
from mjc_connector.disclaimer import DISCLAIMER, SERVICE_TITLE

from mjc_connector import usage

HOST = "127.0.0.1"
LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]



# 호스트 AI가 도구를 쓸 때 지킬 규칙(dh-37). 시험(dh-10)에서 판정 도구 없이 "신청 가능"이라고 단정하거나,
# 학생이 말하지 않은 재학 상태를 가정하거나, 한 질문에 공지 본문을 8~9개 열어 학교 요청이 15회 넘게 나간 일이 있었다.
USAGE_RULES = (
    " 도구를 쓸 때의 규칙: (1) 학생이 어떤 공지에 해당되는지(신청·참여할 수 있는지)는 evaluate_eligibility의 판정으로만"
    " 말하고, 판정하지 않은 공지는 해당 여부를 단정하지 않는다. (2) 학생이 말하지 않은 학과·학년·재학 상태는 가정하지"
    " 않는다. 판정에 필요하면 먼저 묻는다. (3) 학교 서버의 부담을 줄이려고 한 질문에서 공지 본문(get_notice)은 3개까지만"
    " 열고, 이미지 읽기·보여 주기(get_notice_image, show_notice_image)와 판정(evaluate_eligibility)도 그렇게 연 공지에만"
    " 쓴다. 더 필요하면 찾은 공지 제목을 보여 주고 학생에게 좁혀 달라고 한다."
)


def instructions(survey_url: str | None = None) -> str:
    """서비스 설명(학교 공식 서비스가 아님), 도구 사용 규칙(USAGE_RULES), 시험 운영 중이면 설문 주소를 AI에게 알려 둔다.

    Claude는 사용자가 요청하지 않은 일을 시키는 서버 문구를 따르지 않고 경계했다(실사용 확인).
    그래서 설문은 "안내하라"고 시키지 않고, 사용자가 의견·설문을 물을 때 쓸 정보로만 준다(MJC_SURVEY_URL).
    USAGE_RULES는 이와 달리 사용자가 물은 일을 할 때 도구를 어떻게 쓰는지에 대한 규칙이다(dh-37).
    """
    url = os.environ.get("MJC_SURVEY_URL", "") if survey_url is None else survey_url
    text = f"{SERVICE_TITLE}: 명지전문대 공지 게시판의 공개 글을 찾아 주고 공지가 학생에게 해당되는지 판정하는 경진대회 시제품이다. {DISCLAIMER}"
    text += USAGE_RULES
    if url.strip():
        text += (
            f" 사용 의견을 받는 설문 주소는 {url.strip()} 이다."
            " 사용자가 이 서비스에 의견을 남길 곳이나 설문을 물으면 이 주소를 알려 줄 수 있다."
        )
    return text


def limit_requests_per_call(mcp) -> None:
    """도구 호출 1회가 학교 서버에 보내는 요청을 limits.PER_CALL회로 막는다(학교와 약속한 상한)."""
    for tool in mcp._tool_manager.list_tools():
        tool.fn = _with_budget(tool.fn)


def _with_budget(fn):
    @functools.wraps(fn)
    def run(**kwargs):
        with limits.request_budget():
            return fn(**kwargs)

    run._mjc_request_budget = True
    return run


def build(with_calendar: bool = False) -> MCPServer:
    """서버를 만든다. 학사일정은 학교가 시연에 한해 허락했으므로 시연 전용 서버에만 넣는다."""
    server = MCPServer(
        "mjc-connector",
        title=SERVICE_TITLE,
        description=DISCLAIMER,
        # 설문은 알파 참가자용이라, 시연 관람객 응답이 섞이지 않게 시연 서버 안내문에는 설문 주소를 넣지 않는다.
        instructions=instructions("" if with_calendar else None),
        extensions=[notice_image.apps],
    )
    notices.register(server)
    departments.register(server)
    notice_image.register(server)
    eligibility_tool.register(server)
    if with_calendar:
        demo_calendar.register(server)
    limit_requests_per_call(server)
    if not with_calendar:
        # 사용 통계는 학생 시험 운영(알파)용이다. 시연 호출이 섞이지 않게 시연 서버에는 달지 않는다.
        usage.instrument(server)  # 도구 등록을 모두 마친 뒤에 단다
    return server


mcp = build()  # 알파 참가자가 쓰는 주소(/mcp)
demo = build(with_calendar=True)  # 주소를 공개하지 않고 시연 기기에만 등록하는 주소(MJC_DEMO_KEY)


def transport_security(public_hosts: str | None = None) -> TransportSecuritySettings:
    """서버 안쪽 주소에 더해 공개 주소의 Host만 허용한다(DNS 리바인딩 방어는 유지)."""
    raw = os.environ.get("MJC_PUBLIC_HOSTS", "") if public_hosts is None else public_hosts
    extra = [host.strip() for host in raw.split(",") if host.strip()]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=LOCAL_HOSTS + extra,
        allowed_origins=LOCAL_ORIGINS,
    )


# 시연 주소의 키는 소문자 hex 32자리만 받는다(openssl rand -hex 16 출력). 경로를 운영자가 자유롭게 적으면
# ., .., 끝 슬래시, {x} 같은 값이 공개 주소나 다른 주소에 걸릴 수 있어, 경로는 코드가 /<키>/mcp로 만든다.
_DEMO_KEY = re.compile(r"[0-9a-f]{32}")


def app(demo_key: str | None = None) -> Starlette:
    """공개 주소(/mcp)와, 시연 키가 정해져 있으면 시연 주소(/<키>/mcp)를 한 프로세스에 올린다.

    한 프로세스에 두어야 학교 서버 요청 상한(common/limits.py)을 두 주소가 함께 센다.
    """
    key = (os.environ.get("MJC_DEMO_KEY", "") if demo_key is None else demo_key).strip()
    servers = [(mcp, "/mcp")]
    if key and not _DEMO_KEY.fullmatch(key):
        # 값을 잘못 적어도 알파 주소까지 멈추지 않게 시연 주소만 열지 않는다. 키 값은 기록에 남기지 않는다.
        logging.getLogger(__name__).warning(
            "MJC_DEMO_KEY 값이 형식(소문자 hex 32자리)에 맞지 않아 시연 주소를 열지 않았습니다."
        )
    elif key:
        servers.append((demo, f"/{key}/mcp"))
    security = transport_security()
    routes = []
    managers = []
    for server, route in servers:
        sub = server.streamable_http_app(
            streamable_http_path=route,
            json_response=True,
            stateless_http=True,
            transport_security=security,
            host=HOST,
        )
        routes.extend(sub.routes)
        # 앱을 만들 때마다 서버의 세션 매니저가 새것으로 바뀌므로, 이 앱의 것을 바로 잡아 둔다.
        managers.append(server.session_manager)

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        async with contextlib.AsyncExitStack() as stack:
            for manager in managers:
                await stack.enter_async_context(manager.run())
            yield

    return Starlette(routes=routes, lifespan=lifespan)


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    uvicorn.run(app(), host=HOST, port=int(os.environ.get("PORT", "8001")), log_level="info")


if __name__ == "__main__":
    main()
