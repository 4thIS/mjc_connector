"""공지 해당 여부 판정. 규칙은 docs/판정_명세.md를 따른다.

AI(호스트)는 공지에서 조건을 뽑아 근거(본문 인용 또는 "이미지에서 읽음")와 함께
넘기고, 판정은 이 코드가 한다. 근거가 본문에 없거나 값을 알아볼 수 없으면
지어내지 않고 "확인 필요"로 답한다.

evaluate()는 네트워크를 쓰지 않는 순수 함수다. 프로필은 인자로만 받고 저장·로그하지 않는다.
"""

import re
import unicodedata
from datetime import date, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationError

from common.errors import ToolError
from tools.departments import DEPARTMENTS

from mjc_connector.disclaimer import DISCLAIMER

Status = Literal["재학", "휴학", "졸업예정"]
STATUSES: frozenset[str] = frozenset(("재학", "휴학", "졸업예정"))
DEPARTMENT_NAMES: frozenset[str] = frozenset(DEPARTMENTS.values())

Result = Literal["match", "mismatch", "unknown", "not_yet"]
Source = Literal[
    "text_quote", "alt_quote", "image_read", "missing", "unverified_quote", "unrecognized_value", "assumed"
]

IMAGE_EVIDENCE = "이미지에서 읽은 값입니다. 원본 이미지를 직접 확인하세요."
ALT_EVIDENCE = " (이미지에 붙은 설명 글이 근거입니다. 이미지에 다른 조건이 더 있을 수 있으니 원본을 확인하세요.)"


class Profile(BaseModel):
    department: str = Field(description="정식 학과명(list_departments의 이름 그대로)")
    grade: int = Field(ge=1, le=4, description="학년(1~4)")
    status: Status = Field(description="재학 상태: 재학 / 휴학 / 졸업예정")


class _Evidence(BaseModel):
    quote: str | None = Field(
        default=None, description="이 값의 근거가 되는 공지 본문 원문(그대로 옮겨 적을 것)"
    )
    from_image: bool = Field(
        default=False, description="본문이 아니라 공지 이미지에서 읽은 값이면 true"
    )


# 빈 목록은 뜻이 정해지지 않아 입력 오류로 거절한다. 못 찾은 값은 null이다(명세 2절).
_Grades = Annotated[list[int], Field(min_length=1)]
_Names = Annotated[list[str], Field(min_length=1)]


class GradeCondition(_Evidence):
    value: _Grades | Literal["ANY"] | None = Field(
        default=None, description='대상 학년 목록. 학년 제한이 없다고 적혀 있으면 "ANY". 못 찾으면 null'
    )


class NameCondition(_Evidence):
    value: _Names | Literal["ANY"] | None = Field(
        default=None, description='대상 목록. 제한이 없다고 적혀 있으면 "ANY". 못 찾으면 null'
    )


class DateCondition(_Evidence):
    value: date | None = Field(default=None, description="날짜(YYYY-MM-DD). 못 찾으면 null")


class OtherCondition(_Evidence):
    text: str = Field(description="판정 범위 밖 조건 한 가지(예: 만 39세 이하, 소득 8분위 이하, 미혼)")


class Extraction(BaseModel):
    organizer: Literal["school", "external"] | None = Field(
        default=None,
        description="공지한 프로그램을 학교가 운영하면 school, 외부 기관이면 external, 알 수 없으면 null",
    )
    grades: GradeCondition = Field(default_factory=GradeCondition, description="대상 학년")
    departments: NameCondition = Field(
        default_factory=NameCondition, description="대상 학과(정식 학과명)"
    )
    statuses: NameCondition = Field(
        default_factory=NameCondition, description="대상 재학 상태(재학/휴학/졸업예정)"
    )
    apply_start: DateCondition = Field(default_factory=DateCondition, description="학생이 할 일(신청·접수·납부·제출·정정·시험 응시 등)의 기간 시작일. 참여가 자유로운 행사의 날짜는 넣지 않는다")
    apply_end: DateCondition = Field(default_factory=DateCondition, description="학생이 할 일(신청·접수·납부·제출·정정·시험 응시 등)의 기간 마감일(당일 포함). 참여가 자유로운 행사의 날짜는 넣지 않는다")
    other_conditions: list[OtherCondition] = Field(
        default_factory=list,
        description="학년·학과·재학 상태·기간 밖의 자격 조건(나이, 소득, 성적, 이전 수혜, 혼인 등). 없으면 빈 목록",
    )
    images_checked: bool = Field(
        default=False,
        description="본문 이미지를 모두 읽고(get_notice_image) 대상 문구를 확인했으면 true. 작은 글씨를 포함해 읽지 못한 글이 있으면 false. 이미지가 없으면 무시된다",
    )
    refers_elsewhere: _Evidence | None = Field(
        default=None,
        description="대상·조건을 다른 공지나 별도 문서에서 보라고 적혀 있으면 그 문장(quote 또는 from_image). 없으면 null",
    )


class Reason(BaseModel):
    field: str
    result: Result
    source: Source
    evidence: str


class OtherConditionResult(BaseModel):
    text: str = Field(description="판정에 넣지 않은 자격 조건(AI가 공지에서 뽑은 그대로)")
    source: Source = Field(description="근거 종류: text_quote(본문 인용 확인) / alt_quote(이미지에 붙은 설명 글 인용 확인) / image_read(이미지에서 읽음) / unverified_quote(확인 안 됨)")
    evidence: str = Field(description="본문 인용, 이미지 확인 안내, 또는 근거가 확인되지 않았다는 안내")


class Deadline(BaseModel):
    date: date
    d_day: int = Field(description="마감까지 남은 날 수. 0이면 오늘 마감")


class Verdict(BaseModel):
    verdict: Literal["가능", "불가", "확인 필요"]
    confidence: Literal["verified", "image_unverified", "partial", "assumed"] = Field(
        description="verified: 모든 근거가 본문 인용(불가는 본문 인용 불일치가 하나라도 있으면 다른 근거와 관계없이 verified) "
        "/ image_unverified: 이미지에서 읽은 값이나 이미지에 붙은 설명 글이 판정에 쓰임 / partial: 근거가 없거나 확인되지 않은 값이 있음 / assumed: 공지에 적혀 있지 않은 대상을 "
        "규칙으로 채움(추정)"
    )
    reasons: list[Reason]
    deadline: Deadline | None = None
    other_conditions: list[OtherConditionResult] = Field(
        default_factory=list,
        description="판정에 넣지 않은 자격 조건. 하나라도 있으면 \"가능\" 대신 \"확인 필요\"가 된다",
    )
    attachment_status: Literal["none", "not_read"] = Field(
        default="none", description="none: 첨부 없음 / not_read: 첨부가 있지만 판정에서 읽지 않음"
    )
    answer_guide: str = Field(default="", description="학생에게 답할 때 지킬 표현 수준")
    notice: str = Field(default=DISCLAIMER, description="판정 결과와 함께 학생에게 보일 문구(학교 공식 서비스 아님, 최종 확인할 곳)")


def parse_profile(raw: dict) -> Profile:
    """프로필을 검증한다. 오류 문구에는 입력값을 되풀이하지 않는다."""
    try:
        profile = Profile.model_validate(raw)
    except ValidationError:
        raise ToolError(
            "프로필이 올바르지 않습니다. 학과(정식 이름), 학년(1~4), "
            "재학 상태(재학/휴학/졸업예정)를 모두 넘겨 주세요."
        ) from None
    if profile.department not in DEPARTMENT_NAMES:
        raise ToolError("학과가 정식 학과명이 아닙니다. list_departments로 정식 이름을 확인해 주세요.")
    return profile


def _has_evidence(condition: _Evidence) -> bool:
    """공백만 있는 인용은 근거로 보지 않는다."""
    return bool(condition.quote and condition.quote.strip()) or condition.from_image


def _normalize(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


# get_notice가 본문의 이미지 자리에 넣는 대체 텍스트 표시(MCP ms-06). 본문이 길이 제한으로 잘리면 끝 표시가 없을 수 있다.
_ALT_OPEN, _ALT_CLOSE = "[이미지 대체 텍스트]", "[/이미지 대체 텍스트]"
_ALT_SPAN = re.compile(re.escape(_ALT_OPEN) + r"(.*?)(?:" + re.escape(_ALT_CLOSE) + r"|\Z)", re.S)
_ALT_HOLE = "\ufffc"  # 대체 텍스트를 뺀 자리. 앞뒤 본문이 이어져 없는 문장이 생기지 않게 남긴다


def _without_alt(body: str) -> str:
    """대체 텍스트를 뺀, 공지 화면에 보이는 본문 글."""
    return _ALT_SPAN.sub(_ALT_HOLE, body)


def _without_marks(text: str) -> str:
    """대체 텍스트의 내용은 두고 표시만 뺀다(AI가 표시까지 인용해도 같게 본다)."""
    return text.replace(_ALT_OPEN, "").replace(_ALT_CLOSE, "")


def _source(condition: _Evidence, body: str) -> Source:
    """값을 믿을 근거가 무엇인지 정한다(명세 3절 2~6번)."""
    # 공백만 있는 인용은 정규화하면 빈 문자열이라 어디에나 "있게" 되므로 근거로 보지 않는다.
    quote = _normalize(_without_marks(condition.quote or ""))
    if quote and quote in _normalize(_without_alt(body)):
        return "text_quote"
    # 본문 글에는 없고 대체 텍스트에서(또는 걸쳐서) 확인되는 인용(명세 3절 2-1번)
    if quote and quote in _normalize(_without_marks(body)):
        return "alt_quote"
    if condition.from_image:
        return "image_read"
    return "unverified_quote"


# 수 뒤에 이런 말이 오면 날짜가 아니다: 비교어(이상·이하), 학사 단위(학년·학기·반), 근무(일제·주),
# 단위(시간·명·호·km·MB), 점수(점·만점·학점·등급), 비율(3.2:1), 평점 분모(/4.5)
_NOT_A_DATE_AFTER = (
    r"(?!\s*(?:이상|이하|미만|초과|만점|학점|점|등급|%|배|시간|분|명|호|회|차|층|개|원|만원|억|"
    r"학년|학기|반|일제|주|년|개월|(?i:km|kg|cm|mm|mb|kb|gb|m(?![a-z]))|:\s*\d|/\s*\d))"
)


def _quote_has_date(quote: str, value: date) -> bool:
    """인용에 값의 월·일이 들어 있는지 본다(명세 3절 9번 B 방식. C 방식(body_dates)과 함께 쓴다).

    `10월 31일`처럼 '월'을 쓴 표기는 그대로 인정한다. `10.31`, `10/31`, `2026-10-31`, `11. 6.`처럼 점·슬래시·하이픈으로
    쓴 월·일은 뒤에 날짜다운 말(_DATE_TAIL)이 올 때만 인정한다. 평점 2.5 또는, 1/3 경과, 3-4교시처럼 숫자 뒤에 올 수 있는
    말은 끝이 없어서, 막을 말을 늘어놓는 대신 날짜 뒤에 오는 말만 받는다. 앞뒤가 숫자인 경우(10.31 안의 10.3)는 일치로 보지 않는다.
    """
    text = unicodedata.normalize("NFKC", quote)
    return _quote_has_date_at(text, 0, len(text), value)


def _quote_has_date_at(text: str, start: int, end: int, value: date) -> bool:
    """text[start:end](인용) 안에 값의 월·일이 있는지 본다. 뒤따르는 말과 숫자 이어짐은 text 전체(본문의 주변 글)로 판단한다."""
    with_month = rf"(?<!\d)0?{value.month}\s*월\s*0?{value.day}(?!\d){_NOT_A_DATE_AFTER}"
    with_mark = rf"(?<!\d)0?{value.month}\s*[./-]\s*0?{value.day}(?!\d){_DATE_TAIL}"
    for pattern, marked in ((with_month, False), (with_mark, True)):
        for match in re.finditer(pattern, text):
            if not (start <= match.start() and match.end() <= end):
                continue
            # 9.1-15의 1-15처럼 앞 날짜의 일 자리에서 시작하면 날짜가 아니다(앞 수가 12 이하일 때. 26.8.12.의 26은 연도)
            before = re.search(r"(?<!\d)(\d{1,2})\s*[./-]\s*$", text[: match.start()]) if marked else None
            if before and int(before.group(1)) <= 12:
                continue
            return True
    return False


def _quote_places(quote: str, body: str) -> list[tuple[str, int, int, str]]:
    """인용이 본문에 나온 자리마다 (B용 주변 글, 그 안의 인용 시작, 인용 끝, C용 글)을 돌려준다.

    AI가 인용을 어디서 잘랐는지에 판정이 흔들리지 않게, 본문의 실제 글을 함께 본다.
    - B용: 같은 줄에서 인용 앞뒤 12글자까지(뒤따르는 말 '또는'·'주', 숫자 이어짐 '2/11'을 보려고)
    - C용: 인용에 앞뒤로 이어진 숫자와 바로 앞에 붙은 연도(2025. / '25.)까지(연도만 빼고 자른 인용을 잡으려고)
    """
    text = unicodedata.normalize("NFKC", body)
    keep = [i for i, ch in enumerate(text) if not ch.isspace()]
    stripped = "".join(text[i] for i in keep)
    target = _normalize(quote)
    places: list[tuple[str, int, int, str]] = []
    if not target:
        return places
    found = stripped.find(target)
    while found != -1:
        start, end = keep[found], keep[found + len(target) - 1] + 1
        line_start = text.rfind("\n", 0, start) + 1
        line_end = text.find("\n", end)
        line_end = len(text) if line_end == -1 else line_end
        b_from, b_to = max(line_start, start - 12), min(line_end, end + 12)
        c_from, c_to = start, end
        while c_from > line_start and text[c_from - 1].isdigit():
            c_from -= 1
        year = re.search(r"(?:\d{4}|['’‘]\d{2})\s*[./년-]\s*$", text[line_start:c_from])
        if year:
            c_from -= len(year.group())
        while c_to < line_end and text[c_to].isdigit():
            c_to += 1
        places.append((text[b_from:b_to], start - b_from, end - b_from, text[c_from:c_to]))
        found = stripped.find(target, found + 1)
    return places


# 점·슬래시·하이픈으로 쓴 월·일 뒤에 와야 하는 날짜다운 말(허용 목록): 마침표(10.31.), 요일 괄호(10.31(금)), 일(일수 제외),
# 까지·부터, 기간 기호(~, -숫자), 시각(18:00, 9시), 마감·접수·신청·제출·오전·오후, 줄 끝
_DATE_TAIL = (
    r"(?=\s*(?:\.|\(\s*[월화수목금토일]\s*\)|일(?!\s*(?:간|이내|안|동안|전|후|째|제))|까지|부터|[~∼〜]|[-–]\s*\d"
    r"|\d{1,2}\s*(?::|시)|마감|접수|신청|제출|오전|오후|$|\n))"
)


# 인용에 연도가 적혀 있는지. 어디에든 19xx·20xx·'yy가 있거나, 앞 수가 13 이상인 세 마디(24.10.31)면 연도가 있는 인용으로 본다.
# 두 자리 연도(25년, 25학년도, 25-2학기)도 본다. 세 마디의 앞 수 앞에 다른 날짜가 붙어 있으면(10.26/11.6의 26) 연도가 아니다.
_YEAR_TEXT = re.compile(
    r"(?<!\d)(?:19|20)\d{2}(?!\d)|['’‘]\d{2}(?!\d)|(?<!\d)\d{2}\s*(?:학년도|년도|년(?!\s*\d{1,2}\s*월))"
    r"|(?<!\d)\d{2}\s*-\s*[12]\s*학기"
    r"|(?<!\d)(?<!\d[./])(?<!\d[./]\s)(?:1[3-9]|[2-9]\d)\s*[./]\s*\d{1,2}\s*[./]\s*\d{1,2}"
)


# 본문의 날짜 표기: 2026.10.15 / 2026. 10. 15. / '26. 9. 1. / 26.8.12. / 2026-10-15 / 2026년 5월 20일 / 10.31 / 10월 31일 / 11/6
_DATE_IN_TEXT = re.compile(
    r"(?<![\d.:])"
    r"(?:"
    r"(\d{4})\s*[./년-]\s*(\d{1,2})\s*(?:월|[./-])"  # 네 자리 연도: 2026.10.15 / 2026-10-15 / 2026년 10월
    r"|(?:('?\d{2})\s*[./년]\s*)?(\d{1,2})\s*(?:월|[./])"  # 두 자리 연도이거나 연도 없음. 하이픈은 기간 구분이라 받지 않는다
    r")"
    r"\s*(\d{1,2})(?:\s*일)?(?![\d])"
    r"(?(1)|(?!\.[ \t]*\d{1,2}(?:[ \t]*[.(일]|[ \t]|$)))"  # 1. 10.31 / 2. 11. 6.(목): 같은 줄에서 뒤에 월·일이 이어지면 앞 수는 목록 번호다(네 자리 연도 날짜는 제외)
    r"(?!\s*(?:시|:\d))"  # 10. 26. 9시 → 셋째 수는 시각이지 일이 아니다
    + _NOT_A_DATE_AFTER  # 평점 3.5 이상, 2.5시간, 3.15호 같은 숫자는 날짜가 아니다
)
# 기간의 끝을 일만 적은 표기: 2026. 1. 12.(월) ~ 23.(금) → 앞 날짜와 같은 달(끝 일이 시작 일보다 작으면 다음 달)
_RANGE_END_DAY = re.compile(
    # 같은 줄 안에서만 본다(다음 줄의 '- 5(목)' 글머리를 기간 끝으로 읽지 않게)
    r"\.?[ \t]*(?:\([^)\n]*\))?[ \t]*(?:(?:오전|오후)[ \t]*)?"
    r"(?P<time>\d{1,2}[ \t]*시(?:[ \t]*\d{1,2}[ \t]*분)?[ \t]*|\d{1,2}:\d{2}[ \t]*)?"
    # 끝 일 뒤에는 '일'(3일간·5일 이내 같은 일수는 제외), 요일 한 글자 괄호('(금)'), 또는 마침표와 줄 끝만 온다.
    # '~ 20(일반', 줄 끝 '- 20' 같은 맨 숫자는 사람 수 같은 다른 수일 수 있어 받지 않는다. '- 2. 대상'의 2.는 목록 번호다
    r"(?:(?:[~∼〜]|[ \t]*[-–][ \t]*)[ \t]*(?P<day>\d{1,2})(?!\d)[ \t]*"
    r"(?:일(?![ \t]*(?:간|이내|안|동안|전|후|째|이상|이하))|\.?[ \t]*\([ \t]*[월화수목금토일][ \t]*\)|\.(?=[ \t]*(?:\n|$)))"
    # 10.26-30: 기호에 바로 붙고 줄이 끝나는 맨 숫자는 압축한 기간 표기로 본다. 시각 뒤('14:00~16')는 끝 시라 받지 않는다
    r"|(?(time)(?!)|[~∼〜\-–](?P<bare>\d{1,2})(?=[ \t]*(?:\n|$)))"
    r")"
)


# 마감이 작성일보다 이만큼 앞서도 그해로 본다(마감 직후에 올라오는 공지).
_DEADLINE_GRACE_DAYS = 30


def _with_year(month: int, day: int, posted_on: date | None) -> list[date]:
    """연도 없는 마감(또는 날짜 하나)의 해: 작성일 30일 전 이후가 되는 가장 이른 해 하나(명세 3절 9번 C).

    공지는 대개 아직 끝나지 않은 기간을 알린다. 해가 하나만 나오므로 틀린 연도는 걸린다.
    마감이 30일 넘게 지난 기간을 다시 적은 공지(결과 발표 등)는 다음 해로 읽히는 한계가 있다.
    기간의 시작일은 이 함수로 따로 정하지 않고 마감의 해에 맞춘다(_start_for).
    """
    if posted_on is None:
        return []
    earliest = posted_on - timedelta(days=_DEADLINE_GRACE_DAYS)
    for year in (posted_on.year - 1, posted_on.year, posted_on.year + 1, posted_on.year + 2):
        try:
            value = date(year, month, day)
        except ValueError:
            continue
        if value >= earliest:
            return [value]
    return []


def _start_for(month: int, day: int, end: date) -> date | None:
    """기간 시작일을 마감의 해에 맞춘다. 시작 월·일이 마감보다 뒤면 해를 걸친 기간이라 전해로 본다."""
    year = end.year if (month, day) <= (end.month, end.day) else end.year - 1
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _next_month_day(start: date, day: int) -> date | None:
    year, month = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    try:
        return date(year, month, day)
    except ValueError:
        return None


def body_dates(body: str, posted_on: date | None) -> set[date]:
    """본문에서 날짜 후보를 뽑는다(명세 3절 9번 C).

    - 연도가 적힌 날짜는 그 연도로 본다. 두 자리 연도(26.8.12.)는 작성일 앞뒤 1년 안일 때만 연도로 읽는다.
      그 밖이면(10. 31. 18:00, 11.6. 9시처럼 시각이 붙은 경우) 앞의 두 수를 월·일로 읽는다.
    - 연도가 없으면 마감이 작성일 30일 전 이후인 가장 이른 해로 보고(_with_year), 기간의 시작일은 그 마감의 해에 맞춘다(_start_for).
      작성일이 없으면 연도 없는 날짜는 넣지 않는다. 있을 수 없는 날짜(13월, 2월 30일)는 버린다.
    """
    found: set[date] = set()
    text = unicodedata.normalize("NFKC", body)
    # 앞 날짜: (끝 위치, 날짜들, 연도가 적혀 있었나, 월·일, 연도를 규칙으로 정했나). 기간 끝·시작의 연도를 맞추는 데 쓴다
    previous: tuple[int, list[date], bool, tuple[int, int], bool] | None = None
    for match in _DATE_IN_TEXT.finditer(text):
        year_text = match.group(1) or match.group(3)
        a, b = int(match.group(2) or match.group(4)), int(match.group(5))
        starts: list[date] = []
        explicit = False  # 연도를 본문에서 읽었나
        month_day = (a, b)
        # 앞 날짜와 기간 기호로 이어져 있나. 본문은 HTML에서 옮기며 문장 중간에 줄바꿈이 들어가므로(2026.03.18.(\n수\n) ~ 03.24.)
        # 줄바꿈은 허용하되, 줄바꿈 뒤에 글머리(-, •, 1.)가 오면 새 항목이라 한 기간으로 묶지 않는다
        gap = text[previous[0]:match.start()] if previous else ""
        is_range = (
            bool(previous) and len(gap) <= 20
            and re.search(r"\n\s*(?:[-•·*]|\d{1,2}\s*[.)])", gap) is None
            and re.fullmatch(r"[\s.()\w:]*(?:[~∼〜]|[-–])\s*", gap) is not None
        )
        if year_text and (len(year_text) == 4 or year_text.startswith("'")):
            try:
                starts = [date(int(year_text.lstrip("'")) % 100 + 2000 if len(year_text.lstrip("'")) == 2 else int(year_text), a, b)]
            except ValueError:
                starts = []
            explicit = bool(starts)
            # 3. 2. ~ 2026. 12. 31.: 연도 없는 시작일을 연도가 적힌 마감의 해에 맞춘다
            if explicit and is_range and previous[4]:
                aligned = _start_for(*previous[3], starts[0])
                found.difference_update(previous[1])
                if aligned:
                    found.add(aligned)
        elif year_text:  # 두 자리 수가 앞에 붙음: 연도일 수도, 월일 수도 있다
            year = int(year_text) + 2000
            # 작성일이 있으면 작성일 앞뒤 1년 안일 때만 연도로 본다. 작성일 없이 인용만 볼 때는 앞 수가 13 이상이라
            # 월일 수 없을 때만 연도로 본다(26.8.12.(수) ~ 9.9.: 마감이 시작의 연도를 이어받게)
            if (posted_on is not None and abs(year - posted_on.year) <= 1) or (posted_on is None and int(year_text) > 12):
                try:
                    starts = [date(year, a, b)]
                    explicit = True
                except ValueError:
                    starts = []
            if not starts:
                month_day = (int(year_text), a)
                starts = _with_year(*month_day, posted_on)
        else:
            starts = _with_year(a, b, posted_on)
            # 2026.9.23.(수) ~ 10.31.: 기간 앞 날짜에 연도가 적혀 있으면 끝도 그 해(끝이 앞서면 다음 해)로만 본다
            if is_range and previous[2]:
                carried = []
                for prev in previous[1]:
                    year = prev.year + (1 if (a, b) < (prev.month, prev.day) else 0)
                    try:
                        carried.append(date(year, a, b))
                    except ValueError:
                        pass
                starts = carried or starts
            # 9. 1. ~ 12. 31.: 연도 없는 기간은 마감(이 날짜)의 해로 정하고 시작일을 그 해에 맞춘다(규칙 라)
            elif is_range and previous[4] and starts:
                aligned = _start_for(*previous[3], starts[0])
                found.difference_update(previous[1])
                if aligned:
                    found.add(aligned)
        yearless = not explicit and bool(starts) and starts == _with_year(*month_day, posted_on)
        found.update(starts)
        previous = (match.end(), starts, explicit, month_day, yearless)
        tail = _RANGE_END_DAY.match(text, match.end())
        if not tail:
            continue
        day = int(tail.group("day") or tail.group("bare"))
        if yearless:
            # 1. 12. ~ 23.: 연도 없는 시작에 일만 적은 끝. 끝(마감)의 해를 규칙으로 정하고 시작을 맞춘다
            month, start_day = month_day
            end_month = month if day >= start_day else month % 12 + 1
            ends = _with_year(end_month, day, posted_on)
            if ends:
                aligned = _start_for(month, start_day, ends[0])
                found.difference_update(starts)
                found.update([ends[0]] + ([aligned] if aligned else []))
            continue
        for start in starts:
            end = None
            if day >= start.day:
                try:
                    end = date(start.year, start.month, day)
                except ValueError:
                    end = None
            else:
                end = _next_month_day(start, day)
            if end:
                found.add(end)
    return found


def _year_is_consistent(quote: str, value: date, posted_on: date | None) -> bool:
    """값의 연도가 공지와 어긋나지 않는지 본다(명세 3절 9번 C).

    인용 안의 날짜만 보고, 확실할 때만 통과시킨다(본문 다른 곳에 적힌 지난해 날짜가 끼어들지 않게).
    1. 인용에 이 월·일이 연도와 함께 적혀 있으면, 값의 연도가 그중 하나여야 한다(작성일 없이도 본다).
    2. 인용 어디에든 연도 표기(_YEAR_TEXT)가 있으면, 값의 연도가 그 월·일 바로 앞에 적혀 있을 때만 통과시킨다.
       작성일로 추정한 해는 쓰지 않는다(다른 해가 적힌 인용에서 추정한 해가 통과하지 않게).
    3. 인용에 연도가 없으면, 연도 규칙(_with_year·_start_for)으로 채운 연도여야 한다. 같은 월·일에 해가 둘 이상 나오면
       어느 쪽인지 알 수 없으므로 통과시키지 않는다.
    4. 인용에서 그 월·일을 읽지 못했으면(읽지 못한 표기, 목록 번호 때문에 잘못 읽은 경우) 값의 월·일에 연도 규칙을 바로 적용한다.
    """
    same = lambda found: {d for d in found if (d.month, d.day) == (value.month, value.day)}
    in_quote = same(body_dates(quote, None))  # 작성일 없이 뽑으면 연도가 적힌 날짜만 나온다
    if in_quote:
        return value in in_quote
    text = unicodedata.normalize("NFKC", quote)
    resolved = same(body_dates(quote, posted_on)) if posted_on is not None else set()
    if _YEAR_TEXT.search(text):
        # 연도가 적힌 인용: 값의 연도가 그 월·일 바로 앞에 적혀 있을 때만 통과시킨다(26.10.31, '26. 10. 31., 2026. 10. 31.).
        # 작성일로 추정한 해는 쓰지 않는다. 두 자리 연도 앞에 다른 날짜가 붙어 있으면(10.26/11.6의 26) 연도가 아니다.
        written = (
            rf"(?<!\d)(?<!\d[./])(?<!\d[./]\s)(?<!월)(?<!월\s)(?:{value.year}|['’‘]?{value.year % 100:02d})"
            rf"\s*[./년-]\s*0?{value.month}\s*(?:월|[./-])\s*0?{value.day}(?!\d)"
        )
        return re.search(written, text) is not None
    if posted_on is None:
        return True
    if len(resolved) > 1:
        return False
    if resolved:
        return value in resolved
    # 인용에서 그 월·일을 읽지 못했으면(읽지 못한 표기, 목록 번호 때문에 잘못 읽은 경우) 값의 월·일에 연도 규칙을 바로 적용한다
    expected = _with_year(value.month, value.day, posted_on)
    return not expected or value in expected


def _evidence(condition: _Evidence, source: Source, note: str = "") -> str:
    if source == "text_quote":
        return condition.quote or ""
    if source == "alt_quote":
        return _without_marks(condition.quote or "").strip() + ALT_EVIDENCE
    if source == "image_read":
        return IMAGE_EVIDENCE
    return note


# 공지에 대상이 적혀 있지 않을 때의 해석(명세 3절 11번, 2026-11-21 결정)
_ASSUMED_ALL = {
    "grades": "공지에 대상 학년이 적혀 있지 않아 전체 학년 대상으로 봤습니다(추정).",
    "departments": "공지에 대상 학과가 적혀 있지 않아 전체 학과 대상으로 봤습니다(추정).",
}
_ASSUMED_ENROLLED = "교내 공지에 대상 재학 상태가 적혀 있지 않아 재학생 대상으로 봤습니다(추정)."
_NOT_ASSUMED_ATTACHMENT = "공지에 적혀 있지 않고, 읽지 않은 첨부 파일에 있을 수 있어 대상을 추정하지 않았습니다."
_NOT_ASSUMED_ELSEWHERE = "공지가 대상·조건을 다른 곳에서 보라고 안내해, 대상을 추정하지 않았습니다."
_NOT_ASSUMED_TRUNCATED = "공지 본문이 길어 잘려서, 잘린 부분에 대상이 있을 수 있어 추정하지 않았습니다."
_NOT_ASSUMED_NO_TEXT = "공지 본문에 글이 없어, 대상이 적혀 있는지 알 수 없어 추정하지 않았습니다."
_NOT_ASSUMED_IMAGES = "공지 본문에 이미지가 있는데 이미지를 모두 읽었다는 표시가 없어, 이미지에 대상이 있을 수 있어 추정하지 않았습니다."
_IMAGE_CHECKED_NOTE = " 본문 이미지는 AI가 읽은 결과에 기대므로 원본 이미지를 확인하세요."
_NOT_MAPPED = "대상을 적은 근거는 있지만 값으로 옮기지 못해 판정에 쓰지 않았습니다."

# 판정 수준에 맞는 답변 표현. 설명이 판정보다 앞서 나가지 않게 한다(명세 5절)
_GUIDE = {
    "가능": "해당된다고 안내하되 근거와 기간(무엇의 기간인지 근거 문장으로)을 함께 전한다. 다른 차수가 있으면 함께 안내한다.",
    "불가": "해당되지 않거나 기간이 지났다고 안내하고 그 사유를 근거와 함께 전한다.",
    "확인 필요": "\"할 수 있다\", \"해당될 것 같다\"처럼 가능을 암시하는 표현을 쓰지 않는다. "
    "무엇이 확인되지 않았는지와 확인할 곳(원문·담당 부서)을 전한다.",
}
_GUIDE_ASSUMED = " 대상 일부는 공지에 적혀 있지 않아 규칙으로 추정했으니, 그 점과 reasons의 추정 근거를 함께 말한다."
_GUIDE_NEXT_ROUND = (
    "먼저: 기간이 지나서 나온 결과다. 답하기 전에, 본문에 지금 넣은 차수 다음 차수가 있으면 그 차수가 끝났는지"
    " 따지지 말고 그 차수 기간으로 extraction의 apply_start·apply_end를 고쳐 다시 판정한다(끝났는지는 이 도구가"
    " 가린다). 다음 차수가 없으면 기간이 지났다고 전한다. "
)
_GUIDE_NEXT_ROUND_IMAGE = (
    "먼저: 이미지에서 읽은 기간이 지난 것으로 보인다. 답하기 전에, 지금 넣은 차수 다음 차수가 있으면 그 차수가 끝났는지"
    " 따지지 말고 그 차수 기간으로 다시 판정한다(끝났는지는 이 도구가 가린다). 다음 차수가 없으면 이미지의 날짜를 원본에서 확인하라고 전한다. "
)
_GUIDE_NEXT_ROUND_ALT = _GUIDE_NEXT_ROUND_IMAGE.replace("이미지에서 읽은 기간", "이미지 설명 글의 기간")
_GUIDE_NOT_YET = " 아직 기간 전이니, 시작일부터 할 수 있다는 점을 함께 전한다."
_GUIDE_NOT_YET_UNSURE = " 기간 시작 전이라는 점도 전한다(할 수 있다고 말하지 않는다)."
_GUIDE_NOTICE = " 결과와 함께 notice 문구(학교 공식 서비스가 아니며 최종 확인은 공지 원문·담당 부서)를 전한다."
_GUIDE_ATTACHMENT = " 첨부 파일은 읽지 않았으니 첨부도 확인하라고 안내한다."
_GUIDE_IMAGES_UNREAD = (
    " 본문 이미지를 모두 읽지 못했다는 점을 전하고, 이미지(작은 글씨 포함)에 예외 조건이 있을 수 있으니"
    " 원본 이미지를 직접 확인하라고 안내한다."
)
_GUIDE_IMAGE = " 이미지에서 읽은 내용에 기댄 결과라 확정이 아니므로, 원본 이미지를 직접 확인하라고 안내한다."
_GUIDE_IMAGE_REJECT = (
    " 이미지에서 읽은 내용으로 나온 불가라 확정이 아니다. 불가와 함께 '확인 필요'라고 밝히고,"
    " 원본 이미지를 직접 확인하라고 안내한다."
)
_GUIDE_ALT = (
    " 이미지에 붙은 설명 글(alt_quote)이 근거인 항목은 그렇게 밝히고, 이미지에 다른 조건이 더 있을 수 있으니"
    " 원본을 직접 확인하라고 안내한다."
)
_GUIDE_ALT_REJECT = " 이미지에 붙은 설명 글로 나온 불가라 확정이 아니다. 불가와 함께 '확인 필요'라고 밝힌다."
_GUIDE_IMAGE_REASON = (
    " 이미지에서 읽은 값으로 맞지 않은 항목은 확정이 아니므로, 그 항목은 원본 이미지를 직접 확인하라고 함께 안내한다."
)
# 불가를 만드는 근거: 공지에서 읽은 값(본문 인용·이미지). 추정한 대상은 불가를 만들지 않는다.
_REJECTING = ("text_quote", "alt_quote", "image_read")
# 서버가 글자로 확인한 인용. 확정 근거는 text_quote뿐이다.
_QUOTED = ("text_quote", "alt_quote")


def _membership(
    name: str,
    condition: GradeCondition | NameCondition,
    actual,
    allowed: frozenset | None,
    body: str,
    assumed: tuple[list | str, str] | str | None = None,
) -> Reason:
    """assumed는 값이 null일 때 대신 쓸 (대상 값, 근거 문장)이다.

    None이면 null은 unknown이고, 문자열이면 추정하지 않은 이유를 담은 unknown이다.
    """
    if condition.value is None:
        # 근거(인용·이미지)를 달았는데 값이 없으면 대상이 적혀 있다는 뜻이다. 추정하지 않는다.
        if _has_evidence(condition):
            if _source(condition, body) == "unverified_quote":
                return Reason(
                    field=name,
                    result="unknown",
                    source="unverified_quote",
                    evidence="근거 인용이 공지 본문에서 확인되지 않아 판정에 쓰지 않았습니다.",
                )
            return Reason(field=name, result="unknown", source="unrecognized_value", evidence=_NOT_MAPPED)
        if assumed is None or isinstance(assumed, str):
            evidence = assumed or "공지에서 찾지 못했습니다."
            return Reason(field=name, result="unknown", source="missing", evidence=evidence)
        target, evidence = assumed
        matched = target == "ANY" or actual in target
        # 추정한 대상과 맞지 않아도 "불가"로 만들지 않는다(4절: 공지에서 읽은 값의 불일치만 불가).
        return Reason(field=name, result="match" if matched else "mismatch", source="assumed", evidence=evidence)
    if allowed is not None and condition.value != "ANY":
        if any(item not in allowed for item in condition.value):
            return Reason(
                field=name,
                result="unknown",
                source="unrecognized_value",
                evidence="허용된 값 목록에 없는 표현이라 판정에 쓰지 않았습니다.",
            )
    source = _source(condition, body)
    # "ANY"(제한 없음)는 본문이나 대체 텍스트에서 확인된 인용이 있을 때만 인정한다. 이미지에서 읽은 "ANY"도 쓰지 않는다.
    if source == "unverified_quote" or (condition.value == "ANY" and source not in _QUOTED):
        return Reason(
            field=name,
            result="unknown",
            source="unverified_quote",
            evidence="근거 인용이 공지 본문에서 확인되지 않아 판정에 쓰지 않았습니다.",
        )
    matched = condition.value == "ANY" or actual in condition.value
    return Reason(
        field=name,
        result="match" if matched else "mismatch",
        source=source,
        evidence=_evidence(condition, source),
    )


def _date(name: str, condition: DateCondition, today: date, body: str, posted_on: date | None = None) -> Reason:
    if condition.value is None:
        return Reason(field=name, result="unknown", source="missing", evidence="공지에서 찾지 못했습니다.")
    source = _source(condition, body)
    if source == "unverified_quote":
        return Reason(
            field=name,
            result="unknown",
            source=source,
            evidence="근거 인용이 공지 본문에서 확인되지 않아 판정에 쓰지 않았습니다.",
        )
    # 본문에 있는 인용이라도 그 안에 이 날짜가 없으면 다른 날짜를 근거로 댄 것이다.
    # 이미지에서 읽은 값은 본문 근거가 없으므로 대조하지 않는다.
    quote = _without_marks(condition.quote or "")
    quoted = source in _QUOTED
    # 본문 글에 있는 인용은 본문 글에서만 자리를 찾는다(본문이 기준, 대체 텍스트는 보조).
    where = _without_alt(body) if source == "text_quote" else _without_marks(body)
    # 인용이 본문에 나온 자리마다 주변 글과 함께 본다. 같은 인용이 여러 번 나오면 어느 자리인지 모르므로 모두에서 맞아야 한다.
    places = _quote_places(quote, where) if quoted else []
    # 추출기(body_dates)가 읽어 낸 날짜는 통과 근거로 쓰지 않는다. 추출기가 사람 수·일수·시각을 날짜로 잘못 읽어도
    # 그 날짜가 근거로 통과하지 않게, 월·일은 인용에 직접 적혀 있어야 한다(추출기는 아래 연도 확인에만 쓴다).
    if quoted and not (
        places and all(_quote_has_date_at(text, start, end, condition.value) for text, start, end, _ in places)
    ):
        return Reason(
            field=name,
            result="unknown",
            source="unverified_quote",
            evidence="근거 인용에 이 날짜가 들어 있지 않아 판정에 쓰지 않았습니다.",
        )
    # 연도 확인(명세 3절 9번 C). 월·일은 위 B가 인용에서 확인했으니, 여기서는 연도만 본다.
    if quoted and not all(_year_is_consistent(around, condition.value, posted_on) for *_, around in places):
        return Reason(
            field=name,
            result="unknown",
            source="unverified_quote",
            evidence="날짜의 연도가 공지에 적힌 연도(또는 공지 작성일 기준 연도)와 맞지 않아 판정에 쓰지 않았습니다.",
        )
    if name == "apply_start":
        result: Result = "not_yet" if condition.value > today else "match"
    else:
        result = "mismatch" if condition.value < today else "match"
    return Reason(field=name, result=result, source=source, evidence=_evidence(condition, source))


def _other_condition(condition: OtherCondition, body: str) -> OtherConditionResult:
    source = _source(condition, body)
    if _has_evidence(condition):
        note = "근거 인용이 공지 본문에서 확인되지 않았습니다. 원문을 확인하세요."
    else:
        note = "근거가 없습니다. 원문에서 이 조건을 확인하세요."
    return OtherConditionResult(text=condition.text, source=source, evidence=_evidence(condition, source, note))


_NO_BODY_IMAGE_NOTE = "본문에 이미지가 없는 공지라, 이미지에서 읽었다는 값을 근거로 쓰지 않았습니다. 원문을 확인하세요."


def _without_image_evidence(item):
    """본문 이미지가 없는 공지의 image_read 근거를 '확인 안 됨'으로 바꾼다. 판정 필드는 값도 unknown으로 둔다."""
    if item.source != "image_read":
        return item
    if isinstance(item, Reason):
        return Reason(field=item.field, result="unknown", source="unverified_quote", evidence=_NO_BODY_IMAGE_NOTE)
    return item.model_copy(update={"source": "unverified_quote", "evidence": _NO_BODY_IMAGE_NOTE})


# 판정에 쓰는 필드. apply_start는 "아직 기간 전" 안내에만 쓴다(명세 4절).
_JUDGED = ("grades", "departments", "statuses", "apply_end")


def evaluate(
    profile: Profile,
    extraction: Extraction,
    body: str,
    today: date,
    posted_on: date | None = None,
    has_attachments: bool = False,
    body_truncated: bool = False,
    body_has_no_text: bool = False,
    has_body_images: bool = False,
) -> Verdict:
    """프로필과 추출값으로 공지 해당 여부를 판정한다.

    posted_on(공지 작성일)이 있으면 인용 안 연도 없는 날짜의 연도 보완에 쓴다(명세 3절 9번 C). 없으면 인용에 적힌 연도만 대조한다.
    """
    # 대상이 첨부나 다른 공지에 있을 수 있으면 추정하지 않는다(명세 3절 11번).
    elsewhere = extraction.refers_elsewhere
    reasons_blocked = []
    # 참조 문장은 본문에서 확인됐거나 이미지에서 읽은 경우에만 추정을 막는다(지어낸 참조로 막지 않게).
    # 본문에 이미지가 없는 공지의 '이미지에서 읽은' 참조는 확인 안 된 참조와 같다(결정 2026-12-06).
    if elsewhere is not None and _has_evidence(elsewhere):
        src = _source(elsewhere, body)
        if src in _QUOTED or (src == "image_read" and has_body_images):
            reasons_blocked.append(_NOT_ASSUMED_ELSEWHERE)
    if has_attachments:
        reasons_blocked.append(_NOT_ASSUMED_ATTACHMENT)
    if body_truncated:
        reasons_blocked.append(_NOT_ASSUMED_TRUNCATED)
    # 본문에 글이 없으면(get_notice가 안내 문구를 넣은 공지) '적혀 있지 않음'을 판단할 수 없다.
    # 이미지가 있는 공지는 아래 이미지 규칙(images_checked)이 대신 판단한다.
    # 대체 텍스트만 있고 열 수 있는 이미지가 없는 공지도 같다(이미지에 대상이 있어도 볼 수 없다).
    only_alt = _ALT_OPEN in body and not _without_alt(body).replace(_ALT_HOLE, "").strip()
    if (body_has_no_text or only_alt) and not has_body_images:
        reasons_blocked.append(_NOT_ASSUMED_NO_TEXT)
    if has_body_images and not extraction.images_checked:
        reasons_blocked.append(_NOT_ASSUMED_IMAGES)
    blocked = " ".join(reasons_blocked) or None
    if blocked:
        assume_grades = assume_departments = blocked
        # 재학 상태는 교내 공지에서만 추정하므로, 그 밖의 공지에는 막은 이유를 붙이지 않는다.
        enrolled = blocked if extraction.organizer == "school" else None
    else:
        # 이미지가 있는 공지는 AI가 이미지를 읽고 대상이 없다고 확인한 경우에만 추정한다. 확정이 아니다.
        note = _IMAGE_CHECKED_NOTE if has_body_images else ""
        assume_grades = ("ANY", _ASSUMED_ALL["grades"] + note)
        assume_departments = ("ANY", _ASSUMED_ALL["departments"] + note)
        enrolled = (["재학"], _ASSUMED_ENROLLED + note) if extraction.organizer == "school" else None
    reasons = [
        _membership("grades", extraction.grades, profile.grade, None, body, assume_grades),
        _membership(
            "departments", extraction.departments, profile.department, DEPARTMENT_NAMES, body, assume_departments
        ),
        _membership("statuses", extraction.statuses, profile.status, STATUSES, body, enrolled),
        _date("apply_start", extraction.apply_start, today, body, posted_on),
        _date("apply_end", extraction.apply_end, today, body, posted_on),
    ]
    # 본문에 이미지가 없는 공지에서 '이미지에서 읽었다'는 값은 읽을 이미지가 없으므로 근거로 쓰지 않는다(확인 안 됨).
    if not has_body_images:
        reasons = [_without_image_evidence(r) for r in reasons]
        # 값은 비었고 '이미지에 대상이 적혀 있다'는 근거만 있는 필드도 근거로 쓰지 않는다.
        for i, r in enumerate(reasons):
            cond = getattr(extraction, r.field)
            if r.source == "unrecognized_value" and cond.value is None and _source(cond, body) == "image_read":
                reasons[i] = Reason(field=r.field, result="unknown", source="unverified_quote", evidence=_NO_BODY_IMAGE_NOTE)
    judged = [r for r in reasons if r.field in _JUDGED]
    # 내용 없는 조건(공백)은 학생에게 전할 것이 없으므로 판정에서 뺀다.
    others = [_other_condition(c, body) for c in extraction.other_conditions if c.text.strip()]
    if not has_body_images:
        others = [_without_image_evidence(c) for c in others]

    # 공지에서 읽은 값(본문 인용·이미지)이 맞지 않으면 불가. 이미지 값으로 나온 불가는 확정이 아니라고 안내한다
    # (결정 2026-12-05). 추정한 대상과 맞지 않는 것은 불가로 만들지 않는다. 본문에 이미지가 없는 공지에서
    # '이미지에서 읽었다'는 값은 근거가 될 이미지가 없으므로 불가를 만들지 않는다.
    rejecting = _REJECTING if has_body_images else _QUOTED
    if any(r.result == "mismatch" and r.source in rejecting for r in judged):
        verdict = "불가"
    elif any(r.result == "mismatch" for r in judged):
        verdict = "확인 필요"
    elif any(r.result == "unknown" for r in judged):
        verdict = "확인 필요"
    elif others:
        verdict = "확인 필요"  # 판정 범위 밖 조건은 코드가 확인할 수 없다(명세 4절 4번)
    else:
        verdict = "가능"

    sources = [r.source for r in judged] + [c.source for c in others]
    image_assumed = has_body_images and "assumed" in sources
    if verdict == "불가":
        # 본문 인용으로 확인된 불일치가 있으면 확정, 이미지 불일치로만 나왔으면 확정이 아니다(4절 1·2번)
        text_rejected = any(r.result == "mismatch" and r.source == "text_quote" for r in judged)
        confidence = "verified" if text_rejected else "image_unverified"
    elif "image_read" in sources or "alt_quote" in sources or image_assumed:
        confidence = "image_unverified"
    elif any(s in ("missing", "unverified_quote", "unrecognized_value") for s in sources):
        confidence = "partial"
    elif "assumed" in sources:
        confidence = "assumed"
    else:
        confidence = "verified"

    end = next(r for r in reasons if r.field == "apply_end")
    deadline = None
    if end.result in ("match", "mismatch"):
        deadline = Deadline(
            date=extraction.apply_end.value,
            d_day=(extraction.apply_end.value - today).days,
        )

    guide = answer_guide(
        verdict, confidence, reasons, has_attachments, has_body_images, images_unread=has_body_images and not extraction.images_checked
    )
    return Verdict(
        verdict=verdict,
        confidence=confidence,
        reasons=reasons,
        deadline=deadline,
        other_conditions=others,
        attachment_status="not_read" if has_attachments else "none",
        answer_guide=guide,
    )


def answer_guide(
    verdict: str,
    confidence: str,
    reasons: list[Reason],
    has_attachments: bool,
    has_body_images: bool = False,
    images_unread: bool = False,
) -> str:
    """판정 결과에 붙는 답변 안내를 만든다. 조건표는 판정 명세 5절 "답변 안내 조건표"를 따른다.

    1. 맨 앞(재판정): 판정이 가능이 아니고, 맞지 않은 판정 필드가 마감 하나뿐이면(불가는 본문 인용 불일치가 있으면
       그것만, 없으면 이미지 불일치만, 확인 필요는 출처와 관계없이 셈)
       다음 차수로 다시 판정하라고 한다. 마감 근거가 본문 인용이면 단정형, 아니면 "지난 것으로 보인다".
    2. 판정별 기본 문장.
    3. 추정: 불가가 아닌데 추정한 값이 있으면.
    4. 이미지: 가능인데 이미지에서 읽은 값에 기댔으면(image_unverified). 불가가 이미지 불일치로만 나왔으면 확정이
       아니라 확인 필요라고 함께 밝히라는 안내. 본문 인용으로 확정된 불가에 이미지 불일치가 섞여 있으면 그 항목은
       확정이 아니라는 안내. 이미지에 붙은 설명 글(대체 텍스트)이 근거면 AI가 읽은 값과 구분해 안내한다.
    5. 기간 전: 마감이 지나지 않았고 시작일이 아직이면. 가능·verified·시작일 본문 인용일 때만 "할 수 있다",
       그 밖의 가능·확인 필요에는 "기간 시작 전"만. 불가에는 붙이지 않는다.
    6. 첨부: 첨부가 있으면.
    7. 읽지 못한 이미지: 본문 이미지가 있는데 모두 읽었다는 표시(images_checked)가 없으면. 판정은 바꾸지 않는다.
    8. notice: 항상(학교 공식 서비스 아님, 최종 확인은 원문·담당 부서).
    """
    judged = [r for r in reasons if r.field in _JUDGED]
    end = next(r for r in reasons if r.field == "apply_end")
    start = next(r for r in reasons if r.field == "apply_start")
    # 불가에서는 불가를 만든 불일치만 센다. 본문 인용 불일치가 있으면 그것만(확정 사유), 없으면 이미지 불일치를
    # 센다. 추정 불일치는 불가를 만들지 않아 다음 차수로 다시 판정할 이유를 없애지 않는다.
    # 확인 필요에서는 출처와 관계없이 센다.
    text_mismatched = {r.field for r in judged if r.result == "mismatch" and r.source == "text_quote"}
    alt_mismatched = {r.field for r in judged if r.result == "mismatch" and r.source == "alt_quote"}
    # 본문에 이미지가 없는 공지의 '이미지 값'은 불가를 만들지 않고, 확인하라고 할 이미지도 없다.
    image_mismatched = (
        {r.field for r in judged if r.result == "mismatch" and r.source == "image_read"} if has_body_images else set()
    )
    if verdict == "불가":
        mismatched = text_mismatched or (image_mismatched | alt_mismatched)
    else:
        mismatched = {r.field for r in judged if r.result == "mismatch"}

    parts = []
    if verdict != "가능" and mismatched == {"apply_end"}:
        parts.append(
            {"text_quote": _GUIDE_NEXT_ROUND, "alt_quote": _GUIDE_NEXT_ROUND_ALT}.get(end.source, _GUIDE_NEXT_ROUND_IMAGE)
        )
    parts.append(_GUIDE[verdict])
    if verdict != "불가" and any(r.source == "assumed" for r in judged):
        parts.append(_GUIDE_ASSUMED)
    alt_used = any(r.source == "alt_quote" for r in reasons)
    # 대체 텍스트에만 기댄 결과를 "AI가 이미지에서 읽었다"고 말하지 않게 나눈다.
    image_used = any(r.source == "image_read" or (has_body_images and r.source == "assumed") for r in judged)
    if verdict == "가능" and confidence == "image_unverified" and (image_used or not alt_used):
        parts.append(_GUIDE_IMAGE)
    if verdict == "불가" and confidence == "image_unverified":
        parts.append(_GUIDE_IMAGE_REJECT if image_mismatched or not alt_mismatched else _GUIDE_ALT_REJECT)
    elif verdict == "불가" and image_mismatched:
        parts.append(_GUIDE_IMAGE_REASON)
    if alt_used:
        parts.append(_GUIDE_ALT)
    if start.result == "not_yet" and end.result != "mismatch" and verdict != "불가":
        sure = verdict == "가능" and confidence == "verified" and start.source == "text_quote"
        parts.append(_GUIDE_NOT_YET if sure else _GUIDE_NOT_YET_UNSURE)
    if has_attachments:
        parts.append(_GUIDE_ATTACHMENT)
    if images_unread:
        parts.append(_GUIDE_IMAGES_UNREAD)
    parts.append(_GUIDE_NOTICE)
    return "".join(parts)
