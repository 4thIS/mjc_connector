"""이미지 공지 도구 테스트. 학교 사이트로 요청하지 않도록 조회 함수를 바꿔 둔다."""

import asyncio
import struct

import pytest
from common.errors import ToolError
from common.models import NoticeDetail
from mcp.client import Client

from mjc_connector import notice_image, server

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x0a\x00\x00\x00\x0a" + b"0" * 16
SCHOOL_IMG = "https://mjcms.mjc.ac.kr/upload/poster.png"


def _detail(images):
    return NoticeDetail(
        title="장학 포스터",
        department="학생복지팀",
        posted_on="2026-11-01",
        views=1,
        body="본문이 이미지로만 작성된 공지입니다.",
        body_images=images,
        attachments=[],
        truncated=False,
        source_url="https://www.mjc.ac.kr/bbs/data/view.do?x=1",
    )


@pytest.fixture
def notice(monkeypatch):
    def use(images, data=PNG):
        monkeypatch.setattr(notice_image.notices, "get_notice", lambda notice_id: _detail(images))
        monkeypatch.setattr(notice_image, "fetch", lambda url: data)

    return use


def test_returns_school_image_as_image(notice):
    notice([SCHOOL_IMG])
    image = notice_image.get_notice_image("1:BM1:BD1")
    assert image.data == PNG


@pytest.mark.parametrize(
    "url",
    [
        "http://mjcms.mjc.ac.kr/a.png",
        "https://evil.example.com/a.png",
        "https://mjc.ac.kr.evil.com/a.png",
        "https://cms.mjc.ac.kr/a.png",
        "https://mjcms.mjc.ac.kr:8443/a.png",
    ],
)
def test_rejects_non_school_image_addresses(notice, url):
    notice([url])
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1")
    with pytest.raises(ToolError):
        notice_image.show_notice_image("1:BM1:BD1")


def test_rejects_missing_index_large_and_unknown_images(notice):
    notice([SCHOOL_IMG])
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1", index=1)
    notice([SCHOOL_IMG], data=b"\x89PNG\r\n\x1a\n" + b"0" * notice_image.MAX_IMAGE_BYTES)
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1")
    notice([SCHOOL_IMG], data=b"<html>not an image</html>")
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1")


def test_show_returns_links_for_apps_without_screens(notice):
    notice([SCHOOL_IMG])
    view = notice_image.show_notice_image("1:BM1:BD1")
    assert (view.image_url, view.source_url) == (SCHOOL_IMG, "https://www.mjc.ac.kr/bbs/data/view.do?x=1")


def test_screen_does_not_load_scripts_from_outside():
    html = notice_image.page_html()
    assert "unpkg" not in html and "<script src" not in html and "import " not in html.split("<script>")[-1]
    assert "globalThis.McpApps={App:" in html


def test_server_exports_image_tools_and_screen():
    async def check():
        async with Client(server.mcp) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            resources = {str(r.uri) for r in (await client.list_resources()).resources}
            return names, resources

    names, resources = asyncio.run(check())
    assert {"get_notice_image", "show_notice_image"} <= names
    assert notice_image.UI_URI in resources


def test_show_fetches_the_notice_once(monkeypatch):
    calls = []
    monkeypatch.setattr(notice_image.notices, "get_notice", lambda notice_id: calls.append(notice_id) or _detail([SCHOOL_IMG]))
    notice_image.show_notice_image("1:BM1:BD1")
    assert calls == ["1:BM1:BD1"]


def test_screen_allows_every_school_image_host():
    resource = next(b.resource for b in notice_image.apps.resources() if str(b.resource.uri) == notice_image.UI_URI)
    domains = resource.meta["ui"]["csp"]["resourceDomains"]
    assert set(domains) == {"https://mjcms.mjc.ac.kr", "https://www.mjc.ac.kr"}


def test_www_school_images_are_allowed(notice):
    notice(["https://www.mjc.ac.kr/upload/x.png"])
    assert notice_image.show_notice_image("1:BM1:BD1").image_url == "https://www.mjc.ac.kr/upload/x.png"

def _png(width, height):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"0" * 16


def test_rejects_images_longer_than_the_ai_limit(notice):
    notice([SCHOOL_IMG], data=_png(900, 8001))
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1")
    notice([SCHOOL_IMG], data=_png(992, 7878))
    assert notice_image.get_notice_image("1:BM1:BD1").data


def test_rejects_long_webp_images(notice):
    # VP8X 머리: 가로·세로는 (값-1)을 3바이트씩 리틀 엔디언으로 담는다
    webp = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"VP8X" + b"\x00" * 8 + (899).to_bytes(3, "little") + (8999).to_bytes(3, "little")
    notice([SCHOOL_IMG], data=webp)
    with pytest.raises(ToolError):
        notice_image.get_notice_image("1:BM1:BD1")


def test_screen_shows_that_it_is_not_an_official_service():
    from mjc_connector.disclaimer import DISCLAIMER

    assert DISCLAIMER in notice_image.page_html()
