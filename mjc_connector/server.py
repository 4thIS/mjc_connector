"""원격 MCP 서버 진입점(Streamable HTTP).

학교가 이용을 허락한 공지 게시판 공개 글을 다루는 도구(공지 목록·본문·이미지)와 학과 목록, 공지 해당 여부 판정 도구만 등록한다.
도서관 좌석 도구는 좌석 시스템 쪽이 서버 부하를 이유로 허락하지 않아 등록하지 않는다. 학사일정 도구는 담당 부서의
허락을 받기 전까지 등록하지 않는다. 로그인이 필요한 도구(강좌 검색·강의계획서)와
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
"""

import functools
import logging
import os
import sys

from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from common import limits
from tools import departments, notices

from mjc_connector import tool as eligibility_tool

from mjc_connector import notice_image
from mjc_connector.disclaimer import DISCLAIMER, SERVICE_TITLE

from mjc_connector import usage

HOST = "127.0.0.1"
LOCAL_HOSTS = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
LOCAL_ORIGINS = ["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*"]



def instructions(survey_url: str | None = None) -> str:
    """서비스 설명(학교 공식 서비스가 아님)과, 시험 운영 중이면 설문 주소를 AI에게 알려 둔다(MJC_SURVEY_URL).

    Claude는 사용자가 요청하지 않은 일을 시키는 서버 문구를 따르지 않고 경계했다(실사용 확인).
    그래서 "안내하라"고 시키지 않고, 사용자가 의견·설문을 물을 때 쓸 정보로만 준다.
    """
    url = os.environ.get("MJC_SURVEY_URL", "") if survey_url is None else survey_url
    text = f"{SERVICE_TITLE}: 명지전문대 공지 게시판의 공개 글을 찾아 주고 공지가 학생에게 해당되는지 판정하는 경진대회 시제품이다. {DISCLAIMER}"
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


mcp = MCPServer(
    "mjc-connector",
    title=SERVICE_TITLE,
    description=DISCLAIMER,
    instructions=instructions(),
    extensions=[notice_image.apps],
)
notices.register(mcp)
departments.register(mcp)
notice_image.register(mcp)
eligibility_tool.register(mcp)
limit_requests_per_call(mcp)
usage.instrument(mcp)  # 도구 등록을 모두 마친 뒤에 단다


def transport_security(public_hosts: str | None = None) -> TransportSecuritySettings:
    """서버 안쪽 주소에 더해 공개 주소의 Host만 허용한다(DNS 리바인딩 방어는 유지)."""
    raw = os.environ.get("MJC_PUBLIC_HOSTS", "") if public_hosts is None else public_hosts
    extra = [host.strip() for host in raw.split(",") if host.strip()]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=LOCAL_HOSTS + extra,
        allowed_origins=LOCAL_ORIGINS,
    )


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    mcp.run(
        transport="streamable-http",
        host=HOST,
        port=int(os.environ.get("PORT", "8001")),
        json_response=True,
        stateless_http=True,
        transport_security=transport_security(),
    )


if __name__ == "__main__":
    main()
