"""MCP 도구 evaluate_eligibility. 본문은 서버가 직접 다시 가져온다(호스트가 넘긴 본문은 쓰지 않는다)."""

from datetime import date, datetime, timedelta, timezone

from mcp.types import ToolAnnotations
from pydantic import ValidationError

from common.errors import ToolError
from mjc_connector.eligibility import Extraction, Profile, Verdict, evaluate, parse_profile
from tools import notices

KST = timezone(timedelta(hours=9))

# 글자가 없는 공지면 get_notice는 본문 자리에 안내 문구를 넣는다. 이 문구는 공지 원문이 아니므로 판정의 본문으로 쓰지 않는다
# (AI가 이 문구를 인용해도 근거가 되지 않게). _EMPTY_BODY는 MCP 리포 ms-05부터 생긴다.
_PLACEHOLDER_BODIES = frozenset(
    text
    for name in ("_IMAGE_ONLY_BODY", "_EMPTY_BODY", "_EMPTY_BODY_WITH_ATTACHMENTS")
    if (text := getattr(notices, name, None))
)


def evaluate_eligibility(notice_id: str, profile: Profile, extraction: Extraction) -> Verdict:
    """학교 공지가 이 학생에게 해당되는지 판정한다. 판정은 이 도구(코드)가 한다.

    쓰는 순서:
    1. get_notice로 공지를 읽는다. 본문이 이미지인 공지는 이미지에서 읽은 값을 쓴다.
    2. 공지에서 대상 학년·학과·재학 상태와 기간(시작·마감일)을 찾아 extraction에 넣는다.
       - 기간은 신청만이 아니라 정해진 기간 안에 학생이 해야 하는 일(신청·접수·납부·제출·정정·시험 응시 등)의 기간이다.
         여럿이면 공지 제목이 안내하는 일의 기간을 쓰고, 참여가 자유로운 행사가 열리는 날짜는 넣지 않는다.
         1차·2차처럼 차수로 나뉘면 1차 기간을 넣는다. 결과의 answer_guide가 다음 차수로 다시 판정하라고 하면
         그 차수 기간으로 extraction을 고쳐 다시 부른다. 나머지 차수와, 학생이 그 기간에 할 수 없다고 할 때의
         다음 차수는 답변에서 안내한다.
       - 각 값의 근거가 되는 본문 문장을 quote에 **원문 그대로** 옮겨 적는다. 바꿔 쓰면 근거로 인정되지 않는다.
       - 날짜의 quote에는 그 날짜(월·일)가 적힌 부분을 넣는다. 다른 날짜가 적힌 문장은 근거로 인정되지 않는다.
       - 이미지에서 읽은 값이면 quote 대신 from_image를 true로 둔다.
       - 본문의 [이미지 대체 텍스트] … [/이미지 대체 텍스트]는 공지를 올린 사람이 이미지에 붙인 설명 글이다. 같은 조건이
         본문 글에 있으면 본문 문장을 quote에 넣고, 본문 글에 없을 때만 설명 글의 문장을 quote에 넣는다(표시는 뺀다).
         둘이 다르면 본문 글을 따른다. 설명 글이 근거인 결과는 확정이 아니다.
       - 제한이 없다고 적혀 있으면 value를 "ANY"로 두고, 그렇게 적힌 본문 문장을 quote에 넣는다.
         이미지에서만 읽은 "제한 없음"은 "ANY"로 인정되지 않는다.
       - 공지에 대상이 적혀 있지 않으면 null로 둔다(빈 목록은 보내지 않는다). 추측해서 채우지 않는다.
         서버가 학년·학과는 전체 대상으로, 교내 공지(organizer가 school)의 재학 상태는 재학생 대상으로 보고
         그렇게 봤다는 근거를 붙인다. 첨부가 있거나, 본문이 잘렸거나, refers_elsewhere에 근거가 있거나,
         본문 이미지를 읽지 않았으면(images_checked가 false) 추정하지 않는다.
       - 대상이 적혀 있는데 값으로 옮기지 못했다면 value는 null로 두고 그 문장을 quote에 넣는다(추정하지 않는다).
       - 본문 이미지가 있는 공지는 get_notice_image로 이미지를 모두 읽고, 대상을 확인했으면 images_checked를
         true로 둔다. 이미지에 기댄 결과는 확정이 아니다.
         작은 글씨를 포함해 이미지에 읽지 못한 글이 있으면 images_checked를 false로 두고, 읽지 못했다는 사실을
         학생에게 전한다(작은 글씨에 예외 조건이 있을 수 있다). 읽지 못한 글을 짐작해 채우지 않는다.
       - 학과는 list_departments의 정식 이름으로, 재학 상태는 재학/휴학/졸업예정으로만 쓴다.
       - organizer: 학교가 운영하는 프로그램이면 "school", 외부 기관 프로그램이면 "external", 모르면 null.
       - refers_elsewhere: 대상·조건을 다른 공지나 별도 문서에서 보라고 적혀 있으면 그 문장(quote 또는 from_image).
       - other_conditions: 학년·학과·재학 상태·기간 밖의 자격 조건(나이, 소득, 성적, 이전 수혜, 혼인,
         거주지 등)을 하나씩 text로 넣고, 근거는 다른 값과 같이 quote 또는 from_image로 단다.
    3. profile에는 학생이 직접 말한 학과(정식 이름)·학년·재학 상태만 넣는다. 묻지 않고 지어내지 않는다.

    결과의 verdict는 "가능" / "불가" / "확인 필요"다. reasons의 근거와 deadline(마감·D-day)을 함께
    전하고, 이미지에서 읽은 값이 쓰였으면(confidence가 image_unverified) 원본을 확인하라고 안내한다.
    본문 인용으로 확정된 불가(verified)에도 이미지·추정 값이 섞일 수 있으니, 그 항목은 answer_guide와 reasons를 따라 전한다.
    본문에 이미지가 없는 공지에서 from_image로 넘긴 값은 근거로 쓰이지 않는다(확인 안 됨).
    confidence가 assumed면 공지에 적혀 있지 않은 대상을 규칙으로 추정했다는 점과 reasons의 추정 근거를 함께 말한다.
    이 판정은 공지 원문을 대신하지 않으므로, 최종 확인은 원문과 담당 부서로 하도록 안내한다.

    답할 때는 결과의 answer_guide를 따른다. 설명이 판정보다 앞서 나가면 안 된다(예: "확인 필요"인데
    "참가할 수 있을 것 같다"고 말하지 않는다). attachment_status가 not_read면 첨부도 확인하라고 안내한다.

    공지에 판정 밖의 조건(소득, 나이, 자격증, 증명서 등)이 있는데 other_conditions에 넣지 못했다면,
    판정이 "가능"이어도 그 조건을 따로 알려 준다.

    other_conditions가 있으면 "가능"이 될 공지도 판정은 "확인 필요"다("불가"는 그대로 불가). 조건을 근거와 함께 알려 주고,
    - 학생이 이 대화에서 이미 밝힌 정보로 그 조건을 판단할 수 있으면 그 조건에 대해서만 판단해 알려 준다.
    - 밝힌 정보가 없으면 학생이 직접 확인하도록 안내한다. 나이·소득 같은 정보를 먼저 묻지 않는다.
    """
    checked = parse_profile(profile.model_dump())
    detail = notices.get_notice(notice_id)  # 조회 실패는 ToolError로 올라간다(판정을 지어내지 않는다)
    try:
        posted_on = date.fromisoformat(detail.posted_on)
    except ValueError:
        posted_on = None
    today = datetime.now(KST).date()
    no_text = detail.body in _PLACEHOLDER_BODIES
    body = "" if no_text else detail.body
    return evaluate(
        checked,
        extraction,
        body,
        today,
        posted_on,
        has_attachments=bool(detail.attachments),
        body_truncated=detail.truncated,
        body_has_no_text=no_text,
        has_body_images=bool(detail.body_images),
    )


def _hide_input_values(arg_model: type) -> type:
    """SDK의 인자 검증 오류를 입력값 없는 ToolError로 바꾸는 인자 모델을 만든다.

    pydantic 검증 오류 문구는 입력값(input_value)을 그대로 담아 프로필이 오류에 남는다.
    걸린 인자의 위치만 알려 준다(명세 1절 입력 형태, T21).
    """

    class HiddenInputArguments(arg_model):
        @classmethod
        def model_validate(cls, obj, *args, **kwargs):
            try:
                return super().model_validate(obj, *args, **kwargs)
            except ValidationError as error:
                where = ", ".join(sorted({".".join(map(str, e["loc"])) for e in error.errors()}))
                raise ToolError(
                    f"인자 형식이 올바르지 않습니다({where}). profile은 학과(정식 이름)·학년(1~4)·"
                    "재학 상태(재학/휴학/졸업예정), extraction은 도구 설명의 형식을 따라 주세요."
                ) from None

    HiddenInputArguments.__name__ = arg_model.__name__
    return HiddenInputArguments


def register(mcp) -> None:
    mcp.tool(
        title="공지 해당 여부 판정",
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True),
    )(evaluate_eligibility)
    # MCPServer에는 인자 검증 오류를 바꿀 공개 설정이 없어 등록된 도구의 인자 모델을 감싼다.
    registered = mcp._tool_manager.get_tool("evaluate_eligibility")
    registered.fn_metadata.arg_model = _hide_input_values(registered.fn_metadata.arg_model)
