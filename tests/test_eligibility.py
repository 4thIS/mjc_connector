"""판정 함수 테스트. 케이스 번호는 docs/판정_명세.md 7절 표의 번호다.

날짜 교차 검증은 B(인용 안의 월·일)와 C(연도 확인)를 함께 쓴다(T16~T16g).
"""

from datetime import date

import pytest
from pydantic import ValidationError

from common.errors import ToolError
from mjc_connector.eligibility import Extraction, evaluate, parse_profile

TODAY = date(2026, 10, 20)
BODY = "대상: 전 학과 2학년 재학생. 신청기간: 2026.10.15 ~ 2026.10.31. 접수 방법은 학과 사무실 방문."
PROFILE = {"department": "정보통신공학과", "grade": 2, "status": "재학"}


def _extraction(**override) -> Extraction:
    """기본은 모든 필드가 본문 인용으로 일치한다."""
    fields = {
        "grades": {"value": [2], "quote": "2학년"},
        "departments": {"value": "ANY", "quote": "전 학과"},
        "statuses": {"value": ["재학"], "quote": "재학생"},
        "apply_start": {"value": "2026-10-15", "quote": "2026.10.15"},
        "apply_end": {"value": "2026-10-31", "quote": "2026.10.31"},
    }
    fields.update(override)
    return Extraction.model_validate(fields)


def _run(extraction=None, body=BODY, profile=PROFILE, today=TODAY, images=False):
    return evaluate(parse_profile(profile), extraction or _extraction(), body, today, has_body_images=images)


def _run_img(*args, **kwargs):
    """본문 이미지가 있는 공지로 판정한다(이미지에서 읽은 값은 이런 공지에서만 근거가 된다)."""
    return _run(*args, images=True, **kwargs)


def _reason(verdict, field):
    return next(r for r in verdict.reasons if r.field == field)


def test_t01_all_text_quotes_match():
    v = _run()
    assert v.verdict == "가능"
    assert v.confidence == "verified"
    assert v.deadline.date == date(2026, 10, 31)
    assert v.deadline.d_day == 11


def test_t02_grade_mismatch_is_rejected():
    body = BODY.replace("2학년", "3학년")
    v = _run(_extraction(grades={"value": [3], "quote": "3학년"}), body=body)
    assert v.verdict == "불가"
    assert _reason(v, "grades").result == "mismatch"


def test_t03_deadline_passed():
    body = BODY.replace("2026.10.31", "2026.10.19")
    v = _run(_extraction(apply_end={"value": "2026-10-19", "quote": "2026.10.19"}), body=body)
    assert v.verdict == "불가"
    assert _reason(v, "apply_end").result == "mismatch"


def test_t04_deadline_today_is_included():
    body = BODY.replace("2026.10.31", "2026.10.20")
    v = _run(_extraction(apply_end={"value": "2026-10-20", "quote": "2026.10.20"}), body=body)
    assert v.verdict == "가능"
    assert v.deadline.d_day == 0


def test_t05_not_yet_open_does_not_change_verdict():
    body = BODY.replace("2026.10.15", "2026.10.25")
    v = _run(_extraction(apply_start={"value": "2026-10-25", "quote": "2026.10.25"}), body=body)
    assert v.verdict == "가능"
    assert _reason(v, "apply_start").result == "not_yet"


def test_t05b_unverifiable_start_date_is_ignored_in_verdict():
    """apply_start 인용에 그 날짜가 없으면 unknown이지만 판정에는 쓰지 않는다."""
    v = _run(_extraction(apply_start={"value": "2026-10-16", "quote": "2026.10.15"}))
    assert v.verdict == "가능"
    r = _reason(v, "apply_start")
    assert (r.result, r.source) == ("unknown", "unverified_quote")
    assert v.confidence == "verified"


def test_t16c_deadline_quote_without_that_date_is_not_trusted():
    """B 방식: 인용(본문에 있음)에 값의 월·일이 없으면 날짜를 믿지 않는다."""
    v = _run(_extraction(apply_end={"value": "2026-11-06", "quote": "2026.10.31"}))
    assert v.verdict == "확인 필요"
    r = _reason(v, "apply_end")
    assert (r.result, r.source) == ("unknown", "unverified_quote")
    assert v.deadline is None


@pytest.mark.parametrize(
    ("body_date", "value"),
    [
        ("2026.10.31", "2026-10-31"),
        ("10월 31일", "2026-10-31"),
        ("10/31", "2026-10-31"),
        ("2026-10-31", "2026-10-31"),
        ("26.10.31.(금) 18시", "2026-10-31"),
        ("11. 6.(금)", "2026-11-06"),
        ("11월 06일", "2026-11-06"),
    ],
)
def test_t16c_accepts_common_korean_date_formats(body_date, value):
    body = BODY.replace("2026.10.31", body_date)
    v = _run(_extraction(apply_end={"value": value, "quote": body_date}), body=body, today=date(2026, 10, 1))
    assert _reason(v, "apply_end").source == "text_quote"


def test_t16c_does_not_match_day_inside_a_longer_number():
    """10/3을 찾을 때 10.31을 일치로 보지 않는다."""
    v = _run(_extraction(apply_end={"value": "2026-10-03", "quote": "2026.10.31"}), today=date(2026, 10, 1))
    assert _reason(v, "apply_end").source == "unverified_quote"


def test_t16c_image_dates_are_not_cross_checked():
    v = _run_img(_extraction(apply_end={"value": "2026-11-06", "from_image": True}))
    assert _reason(v, "apply_end").source == "image_read"


def test_t06_status_mismatch_is_rejected():
    body = BODY.replace("재학생", "휴학생")
    v = _run(_extraction(statuses={"value": ["휴학"], "quote": "휴학생"}), body=body)
    assert v.verdict == "불가"


def test_t07_image_mismatch_is_rejected_but_not_definite():
    """이미지에서 읽은 값이 맞지 않으면 불가로 판정하되, 확정이 아니라 확인 필요라고 함께 안내한다(결정 2026-12-05)."""
    v = _run(_extraction(departments={"value": ["경영학과"], "from_image": True}), images=True)
    assert v.verdict == "불가"
    assert v.confidence == "image_unverified"
    assert "원본" in _reason(v, "departments").evidence
    assert "확정이 아니" in v.answer_guide and "확인 필요" in v.answer_guide


def test_t08_all_from_image_match():
    fields = {
        name: {"value": spec, "from_image": True}
        for name, spec in {
            "grades": [2],
            "departments": ["정보통신공학과"],
            "statuses": ["재학"],
            "apply_start": "2026-10-15",
            "apply_end": "2026-10-31",
        }.items()
    }
    v = _run_img(Extraction.model_validate(fields))
    assert v.verdict == "가능"
    assert v.confidence == "image_unverified"


def test_t09_text_mismatch_wins_over_image_mismatch():
    body = BODY.replace("2학년", "3학년")
    v = _run(
        _extraction(
            grades={"value": [3], "quote": "3학년"},
            departments={"value": ["경영학과"], "from_image": True},
        ),
        body=body,
        images=True,
    )
    assert (v.verdict, v.confidence) == ("불가", "verified")
    assert "이미지에서 읽은 값으로 맞지 않은 항목" in v.answer_guide


def test_t10_text_match_with_image_mismatch_is_rejected():
    v = _run(_extraction(departments={"value": ["경영학과"], "from_image": True}), images=True)
    assert v.verdict == "불가"


def test_image_value_without_body_images_does_not_reject():
    """본문에 이미지가 없는 공지에서 '이미지에서 읽었다'는 값은 불가를 만들지 않는다(확인 필요)."""
    v = _run(_extraction(departments={"value": ["경영학과"], "from_image": True}), images=False)
    assert v.verdict == "확인 필요"


def test_text_deadline_passed_with_image_mismatch_keeps_next_round_and_flags_image_reason():
    """본문 인용으로 마감이 지났고 학년만 이미지 값으로 맞지 않으면, 확정 불가지만 다음 차수 재판정과
    이미지 사유가 확정이 아니라는 안내를 함께 붙인다."""
    v = _run(_extraction(grades={"value": [3], "from_image": True}), today=date(2026, 11, 5), images=True)
    assert (v.verdict, v.confidence) == ("불가", "verified")
    assert v.answer_guide.startswith("먼저: 기간이 지나서") and "다음 차수" in v.answer_guide
    assert "이미지에서 읽은 값으로 맞지 않은 항목" in v.answer_guide


def test_text_quote_rejection_stays_verified_even_with_image_mismatch():
    body = BODY.replace("2학년", "3학년")
    v = _run(
        _extraction(grades={"value": [3], "quote": "3학년"}, departments={"value": ["경영학과"], "from_image": True}),
        body=body,
        images=True,
    )
    assert (v.verdict, v.confidence) == ("불가", "verified")
    assert "나온 불가라 확정이 아니다" not in v.answer_guide  # 이미지로만 난 불가의 안내는 붙지 않는다
    assert "이미지에서 읽은 값으로 맞지 않은 항목" in v.answer_guide  # 섞인 이미지 사유는 확정이 아니라고 안내


def test_assumed_mismatch_still_does_not_reject():
    """추정한 대상(공지에 적히지 않은 값)과 맞지 않는 것은 불가로 만들지 않는다."""
    v = _run(_extraction(statuses={"value": None}, organizer="school"), profile={**PROFILE, "status": "휴학"})
    assert _reason(v, "statuses").source == "assumed"
    assert v.verdict == "확인 필요"


def test_t11_quote_not_in_body_is_not_trusted():
    v = _run(_extraction(grades={"value": [2], "quote": "2학년 이상 누구나"}))
    assert v.verdict == "확인 필요"
    r = _reason(v, "grades")
    assert (r.result, r.source) == ("unknown", "unverified_quote")
    assert v.confidence == "partial"


def test_t12_quote_whitespace_differences_are_ignored():
    v = _run(_extraction(apply_end={"value": "2026-10-31", "quote": "2026.10.15  ~\n2026.10.31"}))
    assert v.verdict == "가능"


def test_t13_missing_deadline_is_check_needed():
    v = _run(_extraction(apply_end={"value": None}))
    assert v.verdict == "확인 필요"
    assert _reason(v, "apply_end").source == "missing"
    assert v.deadline is None


def test_t14_all_fields_missing_is_check_needed():
    v = _run(Extraction())
    assert v.verdict == "확인 필요"


def test_t15_any_without_quote_is_not_trusted():
    v = _run(_extraction(departments={"value": "ANY"}))
    assert v.verdict == "확인 필요"
    assert _reason(v, "departments").source == "unverified_quote"
    assert v.confidence == "partial"


def test_t15b_any_with_quote_in_body_matches():
    v = _run(_extraction(departments={"value": "ANY", "quote": "전 학과"}))
    assert v.verdict == "가능"
    assert v.confidence == "verified"


def test_t17_value_without_any_evidence_is_not_trusted():
    v = _run(_extraction(grades={"value": [2]}))
    assert v.verdict == "확인 필요"
    assert _reason(v, "grades").source == "unverified_quote"


def test_t18_unknown_profile_department_is_an_error():
    with pytest.raises(ToolError):
        parse_profile({**PROFILE, "department": "정통과"})


def test_t19_missing_profile_field_is_an_error():
    with pytest.raises(ToolError):
        parse_profile({"department": "정보통신공학과", "grade": 2})


def test_t20_same_input_same_result():
    assert _run() == _run()


def test_t23_unrecognized_status_value_is_not_used():
    v = _run(_extraction(statuses={"value": ["복학생"], "quote": "재학생"}))
    assert v.verdict == "확인 필요"
    r = _reason(v, "statuses")
    assert (r.result, r.source) == ("unknown", "unrecognized_value")


@pytest.mark.parametrize("status", ["복학", "", "enrolled"])
def test_t24_profile_status_outside_allowed_values_is_an_error(status):
    with pytest.raises(ToolError):
        parse_profile({**PROFILE, "status": status})


@pytest.mark.parametrize("grade", [0, 5])
def test_t25_profile_grade_out_of_range_is_an_error(grade):
    with pytest.raises(ToolError):
        parse_profile({**PROFILE, "grade": grade})


def test_t26_unrecognized_department_value_is_not_used():
    v = _run(_extraction(departments={"value": ["정통과"], "quote": "전 학과"}))
    assert v.verdict == "확인 필요"
    r = _reason(v, "departments")
    assert (r.result, r.source) == ("unknown", "unrecognized_value")


def test_errors_do_not_echo_profile_values():
    """오류 문구에 학생이 입력한 값을 되풀이하지 않는다(개인정보 비저장 방침)."""
    with pytest.raises(ToolError) as info:
        parse_profile({**PROFILE, "department": "비밀학과"})
    assert "비밀학과" not in str(info.value)


def test_t27_any_from_image_without_body_quote_is_not_trusted():
    """이미지에서 읽은 "ANY"는 인정하지 않는다. "ANY"는 본문에서 확인된 인용이 있을 때만 일치다."""
    v = _run(_extraction(departments={"value": "ANY", "from_image": True}))
    assert v.verdict == "확인 필요"
    r = _reason(v, "departments")
    assert (r.result, r.source) == ("unknown", "unverified_quote")


def test_t27_any_with_quote_not_in_body_and_from_image_is_not_trusted():
    v = _run(_extraction(departments={"value": "ANY", "quote": "포스터의 전 학과", "from_image": True}))
    assert _reason(v, "departments").source == "unverified_quote"


def test_t28_quote_not_in_body_with_from_image_is_an_image_value():
    """본문에 없는 인용이라도 from_image가 true면 이미지에서 읽은 값으로 쓴다(3절 4번 우선)."""
    v = _run(_extraction(grades={"value": [3], "quote": "3학년 재학생(포스터)", "from_image": True}), images=True)
    r = _reason(v, "grades")
    assert (r.result, r.source) == ("mismatch", "image_read")
    assert v.verdict == "불가"


@pytest.mark.parametrize("field", ["grades", "departments", "statuses"])
def test_t29_empty_list_is_an_input_error(field):
    """빈 목록은 뜻이 정해지지 않은 입력이라 거절한다. 못 찾은 값은 null로 보낸다."""
    with pytest.raises(ValidationError):
        _extraction(**{field: {"value": [], "quote": "2학년"}})


def test_t27_any_with_body_quote_and_from_image_matches():
    """본문에서 확인된 인용이 있으면 from_image가 함께 있어도 본문 근거로 인정한다(3절 2·6번이 4번보다 먼저)."""
    v = _run(_extraction(departments={"value": "ANY", "quote": "전 학과", "from_image": True}))
    r = _reason(v, "departments")
    assert (r.result, r.source) == ("match", "text_quote")
    assert v.confidence == "verified"


# ---- mj-06 보강: 7절 표의 케이스를 경계값과 덜 확인된 결과까지 넓힌다 ----


def test_t02_department_mismatch_with_text_quote_is_rejected():
    """본문 인용으로 확인된 다른 학과는 학년·상태와 같이 불가다(4절 1번)."""
    body = BODY.replace("전 학과", "경영학과")
    v = _run(_extraction(departments={"value": ["경영학과"], "quote": "경영학과"}), body=body)
    assert v.verdict == "불가"
    r = _reason(v, "departments")
    assert (r.result, r.source) == ("mismatch", "text_quote")


@pytest.mark.parametrize(
    ("grades", "quote", "expected"),
    [([1, 3], "1·3학년", "불가"), ([2, 3], "2·3학년", "가능")],
)
def test_t02_grade_list_matches_only_when_profile_grade_is_listed(grades, quote, expected):
    body = BODY.replace("2학년", quote)
    v = _run(_extraction(grades={"value": grades, "quote": quote}), body=body)
    assert v.verdict == expected


def test_t05_start_date_today_is_not_not_yet():
    """not_yet은 apply_start > today일 때만이다(3절 8번). 시작일 당일은 신청 전이 아니다."""
    body = BODY.replace("2026.10.15", "2026.10.20")
    v = _run(_extraction(apply_start={"value": "2026-10-20", "quote": "2026.10.20"}), body=body)
    assert v.verdict == "가능"
    assert _reason(v, "apply_start").result != "not_yet"


def test_t05b_missing_start_date_is_ignored_in_verdict():
    """apply_start가 null이어도 판정에서 무시하고 reasons에만 표시한다(4절)."""
    v = _run(_extraction(apply_start={"value": None}))
    assert v.verdict == "가능"
    assert _reason(v, "apply_start").source == "missing"


def test_t08_image_match_reasons_tell_to_check_original():
    """이미지 유래 값이 판정에 쓰이면 reasons에 원본 확인 안내가 들어간다(5절)."""
    v = _run_img(_extraction(grades={"value": [2], "from_image": True}))
    assert v.verdict == "가능"
    assert v.confidence == "image_unverified"
    assert "원본" in _reason(v, "grades").evidence


def test_t10_confidence_is_image_unverified():
    v = _run(_extraction(departments={"value": ["경영학과"], "from_image": True}), images=True)
    assert (v.verdict, v.confidence) == ("불가", "image_unverified")


def test_no_body_images_text_rejection_does_not_ask_to_check_an_image():
    """본문 이미지가 없는 공지에서는 이미지 값 불일치가 섞여도 원본 이미지를 확인하라는 안내를 붙이지 않는다."""
    body = BODY.replace("2학년", "3학년")
    v = _run(
        _extraction(grades={"value": [3], "quote": "3학년"}, departments={"value": ["경영학과"], "from_image": True}),
        body=body,
        images=False,
    )
    assert (v.verdict, v.confidence) == ("불가", "verified")
    assert "이미지에서 읽은 값으로 맞지 않은 항목" not in v.answer_guide


def test_image_unverified_wins_over_partial():
    """image_read와 unverified_quote가 함께 있으면 confidence는 image_unverified다(4절)."""
    v = _run_img(
        _extraction(
            grades={"value": [2], "from_image": True},
            statuses={"value": ["재학"], "quote": "본문에 없는 인용"},
        )
    )
    assert v.verdict == "확인 필요"
    assert v.confidence == "image_unverified"


def test_t12_quote_is_nfkc_normalized():
    """전각 숫자 인용도 NFKC 정규화 뒤 본문과 비교한다(3절 7번)."""
    v = _run(_extraction(grades={"value": [2], "quote": "２학년"}))
    assert _reason(v, "grades").source == "text_quote"
    assert v.verdict == "가능"


def test_t13_missing_deadline_confidence_is_partial():
    v = _run(_extraction(apply_end={"value": None}))
    assert v.confidence == "partial"


def test_t14_all_fields_missing_confidence_is_partial():
    v = _run(Extraction())
    assert v.confidence == "partial"
    assert v.deadline is None


@pytest.mark.parametrize("missing", ["department", "grade", "status"])
def test_t19_each_missing_profile_field_is_an_error(missing):
    profile = {k: val for k, val in PROFILE.items() if k != missing}
    with pytest.raises(ToolError):
        parse_profile(profile)


@pytest.mark.parametrize("grade", [1, 4])
def test_t25_profile_grade_boundaries_are_accepted(grade):
    assert parse_profile({**PROFILE, "grade": grade}).grade == grade


def test_t23_allowed_list_check_comes_before_quote_check():
    """허용 목록 밖의 값은 인용이 본문에 없어도 unrecognized_value다(3절 10번: 인용 검증보다 먼저)."""
    v = _run(_extraction(statuses={"value": ["복학생"], "quote": "본문에 없는 인용"}))
    r = _reason(v, "statuses")
    assert (r.result, r.source) == ("unknown", "unrecognized_value")


def test_t64_deadline_passed_guide_asks_to_recheck_with_the_next_round():
    """차수가 나뉜 공지는 1차를 넣는다. 1차가 지나 불가면 다음 차수로 다시 판정하라고 안내한다(AI는 서버 날짜를 모른다)."""
    body = BODY.replace("2026.10.31", "2026.10.19")
    v = _run(_extraction(apply_end={"value": "2026-10-19", "quote": "2026.10.19"}), body=body)
    assert v.verdict == "불가"
    assert "다음 차수" in v.answer_guide and "다시 판정" in v.answer_guide


def test_t65_mismatch_not_about_dates_does_not_ask_for_another_round():
    body = BODY.replace("2학년", "3학년")
    v = _run(_extraction(grades={"value": [3], "quote": "3학년"}), body=body)
    assert v.verdict == "불가"
    assert "다시 판정" not in v.answer_guide


def test_t65b_deadline_and_grade_both_mismatch_does_not_ask_for_another_round():
    body = BODY.replace("2학년", "3학년").replace("2026.10.31", "2026.10.19")
    v = _run(
        _extraction(grades={"value": [3], "quote": "3학년"}, apply_end={"value": "2026-10-19", "quote": "2026.10.19"}),
        body=body,
    )
    assert v.verdict == "불가"
    assert "다시 판정" not in v.answer_guide


def test_t66_possible_before_start_says_it_has_not_started():
    body = BODY.replace("2026.10.15", "2026.10.25")
    v = _run(_extraction(apply_start={"value": "2026-10-25", "quote": "2026.10.25"}), body=body)
    assert v.verdict == "가능"
    assert "아직 기간 전" in v.answer_guide


def test_t65c_image_deadline_only_mismatch_also_asks_to_recheck_first():
    v = _run(_extraction(apply_end={"value": "2026-10-19", "from_image": True}), images=True)
    assert (v.verdict, v.confidence) == ("불가", "image_unverified")
    assert v.answer_guide.startswith("먼저:") and "다음 차수" in v.answer_guide


def test_t66b_unsure_before_start_does_not_say_can_do():
    body = BODY.replace("2026.10.15", "2026.10.25")
    v = _run(_extraction(apply_start={"value": "2026-10-25", "quote": "2026.10.25"}, grades={"value": [2], "quote": "본문에 없는 문장"}), body=body)
    assert v.verdict == "확인 필요"
    assert "기간 시작 전" in v.answer_guide and "시작일부터 할 수 있다" not in v.answer_guide


def test_t66c_image_based_possible_before_start_does_not_say_can_do():
    fields = {
        name: {"value": spec, "from_image": True}
        for name, spec in {
            "grades": [2],
            "departments": ["정보통신공학과"],
            "statuses": ["재학"],
            "apply_start": "2026-10-25",
            "apply_end": "2026-10-31",
        }.items()
    }
    v = _run_img(Extraction.model_validate(fields))
    assert (v.verdict, v.confidence) == ("가능", "image_unverified")
    assert "기간 시작 전" in v.answer_guide and "시작일부터 할 수 있다" not in v.answer_guide



def test_t66d_start_read_from_image_does_not_say_can_do():
    v = _run_img(_extraction(apply_start={"value": "2026-10-25", "from_image": True}))
    assert v.verdict == "가능"
    assert "시작일부터 할 수 있다" not in v.answer_guide and "기간 시작 전" in v.answer_guide



# --- 답변 안내 조건표(판정 명세 5절) 행마다 하나씩 ---

from mjc_connector.eligibility import Reason, answer_guide  # noqa: E402


def _r(field, result, source="text_quote"):
    return Reason(field=field, result=result, source=source, evidence="")


def _reasons(**over):
    base = {
        "grades": ("match", "text_quote"),
        "departments": ("match", "text_quote"),
        "statuses": ("match", "text_quote"),
        "apply_start": ("match", "text_quote"),
        "apply_end": ("match", "text_quote"),
    }
    base.update(over)
    return [_r(f, res, src) for f, (res, src) in base.items()]


@pytest.mark.parametrize(
    "verdict, confidence, over, attach, has, lacks",
    [
        # 행 1: 마감만 불일치 → 재판정(본문 인용은 단정형, 이미지는 "보인다")
        ("불가", "verified", {"apply_end": ("mismatch", "text_quote")}, False, ["먼저: 기간이 지나서", "다음 차수"], []),
        ("불가", "image_unverified", {"apply_end": ("mismatch", "image_read")}, False, ["먼저: 이미지에서 읽은 기간", "확정이 아니"], []),
        # 행 1 아님: 다른 필드도 불일치(본문 인용·이미지·추정 모두)
        ("불가", "verified", {"apply_end": ("mismatch", "text_quote"), "grades": ("mismatch", "text_quote")}, False, [], ["다시 판정"]),
        # 본문 인용 불일치가 있는 불가는 본문 인용 불일치만 센다. 섞인 이미지 사유는 확정이 아니라고 안내한다
        ("불가", "verified", {"apply_end": ("mismatch", "text_quote"), "grades": ("mismatch", "image_read")}, False, ["다시 판정", "이미지에서 읽은 값으로 맞지 않은 항목"], []),
        ("불가", "verified", {"apply_end": ("mismatch", "text_quote"), "statuses": ("mismatch", "assumed")}, False, ["다시 판정"], []),
        ("불가", "image_unverified", {"apply_end": ("mismatch", "image_read"), "statuses": ("mismatch", "assumed")}, False, ["다시 판정"], []),
        ("확인 필요", "assumed", {"statuses": ("mismatch", "assumed")}, False, [], ["다시 판정"]),
        # 행 3: 추정
        ("가능", "assumed", {"grades": ("match", "assumed")}, False, ["추정"], []),
        ("불가", "verified", {"grades": ("mismatch", "text_quote"), "statuses": ("match", "assumed")}, False, [], ["추정했으니"]),
        # 행 4: 이미지에 기댄 가능
        ("가능", "image_unverified", {"grades": ("match", "image_read")}, False, ["확정이 아니"], []),
        # 행 5: 기간 전
        ("가능", "verified", {"apply_start": ("not_yet", "text_quote")}, False, ["시작일부터 할 수 있다"], []),
        ("가능", "verified", {"apply_start": ("not_yet", "image_read")}, False, ["기간 시작 전"], ["시작일부터 할 수 있다"]),
        ("가능", "assumed", {"apply_start": ("not_yet", "text_quote"), "grades": ("match", "assumed")}, False, ["기간 시작 전"], ["시작일부터 할 수 있다"]),
        ("가능", "image_unverified", {"apply_start": ("not_yet", "text_quote"), "grades": ("match", "image_read")}, False, ["기간 시작 전"], ["시작일부터 할 수 있다"]),
        ("확인 필요", "partial", {"apply_start": ("not_yet", "text_quote"), "grades": ("unknown", "missing")}, False, ["기간 시작 전"], ["시작일부터 할 수 있다"]),
        # 행 5 아님: 마감이 지났는데 시작일이 아직(날짜 뒤바뀜) / 불가에는 기간 전 안내 없음
        ("불가", "image_unverified", {"apply_start": ("not_yet", "image_read"), "apply_end": ("mismatch", "image_read")}, False, ["다음 차수"], ["기간 시작 전"]),
        # 이미지 불일치로 나온 불가는 확정이 아니라고 안내한다. 본문 인용 불가에는 붙이지 않는다
        ("불가", "image_unverified", {"statuses": ("mismatch", "image_read")}, False, ["확정이 아니", "확인 필요"], []),
        ("불가", "verified", {"statuses": ("mismatch", "text_quote")}, False, [], ["확정이 아니"]),
        ("불가", "verified", {"apply_start": ("not_yet", "text_quote"), "grades": ("mismatch", "text_quote")}, False, [], ["기간 시작 전", "시작일부터"]),
        # 행 6: 첨부
        ("가능", "verified", {}, True, ["첨부"], []),
        # 행 7: notice는 항상
        ("불가", "verified", {"grades": ("mismatch", "text_quote")}, False, ["notice"], []),
    ],
)
def test_answer_guide_table(verdict, confidence, over, attach, has, lacks):
    guide = answer_guide(verdict, confidence, _reasons(**over), attach, has_body_images=True)  # 이미지 행은 본문 이미지가 있는 공지
    assert guide.find(_GUIDE_HEAD[verdict]) >= 0
    for text in has:
        assert text in guide, text
    for text in lacks:
        assert text not in guide, text


_GUIDE_HEAD = {"가능": "해당된다고", "불가": "해당되지 않거나", "확인 필요": "가능을 암시하는"}


def test_verdict_carries_the_disclaimer_and_guide_mentions_it():
    """학교 조건: 판정 결과에 학교 공식 서비스가 아니며 최종 확인은 원문·담당 부서라는 문구를 함께 보인다."""
    from mjc_connector.disclaimer import DISCLAIMER

    v = _run()
    assert v.notice == DISCLAIMER
    assert "notice" in v.answer_guide



# --- 날짜 교차 검증 C(명세 3절 9번) ---

from mjc_connector.eligibility import body_dates  # noqa: E402


def test_t16_value_not_among_body_dates_is_unverified():
    body = BODY.replace("2026.10.31", "10.31")
    v = evaluate(parse_profile(PROFILE), _extraction(apply_end={"value": "2026-11-06", "quote": "10.31"}), body, TODAY, posted_on=date(2026, 10, 1))
    assert _reason(v, "apply_end").source == "unverified_quote"
    assert v.verdict == "확인 필요"


def test_t16b_year_is_filled_from_posted_date():
    body = BODY.replace("2026.10.31", "10.31")
    v = evaluate(parse_profile(PROFILE), _extraction(apply_end={"value": "2026-10-31", "quote": "10.31"}), body, TODAY, posted_on=date(2026, 10, 1))
    assert v.verdict == "가능"
    # 작성일이 12월이고 날짜가 1월이면 다음 해로 본다
    assert date(2027, 1, 5) in body_dates("마감 1.5", date(2026, 12, 20))
    # 공지가 기간 중에 올라오면 작성일보다 앞선 날짜도 그해 날짜로 후보에 있다
    assert date(2026, 9, 25) in body_dates("신청기간 9.25 ~ 10.10", date(2026, 10, 1))


def test_t16d_wrong_year_is_caught():
    body = BODY.replace("2026.10.31", "10.31")
    v = evaluate(parse_profile(PROFILE), _extraction(apply_end={"value": "2025-10-31", "quote": "10.31"}), body, TODAY, posted_on=date(2026, 10, 1))
    assert _reason(v, "apply_end").source == "unverified_quote"


def test_t16e_range_end_with_day_only():
    assert {date(2026, 1, 12), date(2026, 1, 23)} <= body_dates("접수기간 : 2026. 1. 12.(월) ~ 23.(금)", date(2026, 1, 5))
    assert date(2026, 11, 30) in body_dates("2026. 11. 19.(목) 12:00 ~ 30.(월)", date(2026, 11, 1))
    assert date(2027, 1, 3) in body_dates("접수 12. 28.(월) ~ 3.(목)", date(2026, 12, 20))  # 해를 넘기는 기간 끝
    assert date(2027, 1, 23) in body_dates("접수 1. 12. ~ 23." + chr(10) + "제출처: 학생처", date(2027, 1, 5))  # 줄 끝(마침표가 붙은 일)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026.9.23.(수)~10.31.(토) 23시", {"2026-09-23", "2026-10-31"}),
        ("26.8.12.(수) 9시∼9.9.(수) 18시", {"2026-08-12", "2026-09-09"}),
        ("2026년 5월 20일(수) ~ 5월 29일(금)", {"2026-05-20", "2026-05-29"}),
        ("문의 02-300-1045", set()),
        ("13.40 같은 숫자", set()),
        ("평점 3.5 이상", set()),
        ("마감 10. 31. 18:00", {"2026-10-31"}),
        ("11.6. 9시", {"2026-11-06"}),
    ],
)
def test_body_dates_formats(text, expected):
    assert {d.isoformat() for d in body_dates(text, date(2026, 8, 1))} == expected


def test_without_posted_date_only_the_quote_is_checked():
    v = _run()  # posted_on 없음: 기존처럼 인용 안의 월·일만 본다
    assert v.verdict == "가능"



@pytest.mark.parametrize(
    "text, posted, expected",
    [
        ("접수 12. 28.(월) ~ 1. 10.(일)", date(2027, 1, 3), {"2026-12-28", "2027-01-10"}),  # 1월 작성, 지난해 12월 시작
        ("10. 26. 9시 ~ 30.", date(2026, 10, 20), {"2026-10-26", "2026-10-30"}),
        ("10. 26. 10:00 ~ 30.(금)", date(2026, 10, 20), {"2026-10-26", "2026-10-30"}),
        ("접수기간 10월 26일(월) 오전 9시 ~ 30일(금)", date(2026, 10, 20), {"2026-10-26", "2026-10-30"}),
        ("접수 1. 12. - 23.", date(2027, 1, 5), {"2027-01-12", "2027-01-23"}),
        ("마감 10.30", date(2026, 10, 30), {"2026-10-30"}),  # 마감이 작성일 30일 전 이후인 가장 이른 해 하나만
    ],
)
def test_body_dates_ranges_and_years(text, posted, expected):
    assert {d.isoformat() for d in body_dates(text, posted)} == expected



def test_range_end_takes_the_year_of_the_range_start():
    # 작성일이 멀어도 기간 앞 날짜에 연도가 있으면 끝 날짜도 그 해로 본다
    assert date(2026, 10, 31) in body_dates("공모기간 : 2026.9.23.(수)~10.31.(토)", date(2026, 3, 2))



@pytest.mark.parametrize(
    "text, posted, expected",
    [
        ("10.26-10.30", date(2026, 10, 1), {"2026-10-26", "2026-10-30"}),
        ("10/26-10/30", date(2026, 10, 1), {"2026-10-26", "2026-10-30"}),
        ("11.6.(금) 18:00 - 11.10", date(2026, 10, 1), {"2026-11-06", "2026-11-10"}),
        ("10.26-30", date(2026, 10, 1), {"2026-10-26", "2026-10-30"}),
        ("1. 10.31 마감", date(2026, 10, 1), {"2026-10-31"}),
        ("2. 11. 6.(목)까지 제출", date(2026, 10, 1), {"2026-11-06"}),
        ("마감 10.31", date(2026, 4, 30), {"2026-10-31"}),  # 반년쯤 뒤 마감: 맞는 해만, 지난해는 넣지 않음
        ("문의 02-300-1045", date(2026, 10, 1), set()),
    ],
)
def test_body_dates_hyphen_lists_and_window(text, posted, expected):
    assert {d.isoformat() for d in body_dates(text, posted)} == expected



@pytest.mark.parametrize(
    "text, posted, expected",
    [
        ("1. 신청기간: 2026.10.31." + chr(10) + "2. 제출서류", date(2026, 3, 1), {"2026-10-31"}),  # 다음 목록 번호에 막히지 않음
        ("A 2026.10.31. 2. B", date(2026, 3, 1), {"2026-10-31"}),
        ("2026.10.1.~2026.10.31." + chr(10) + "3. 대상", date(2026, 9, 1), {"2026-10-01", "2026-10-31"}),
        ("2026.6.1. - 7.15.", date(2026, 11, 20), {"2026-06-01", "2026-07-15"}),  # 하이픈 기간도 연도를 이어받음
        ("2026. 1. 12.(월) 〜 23.(금)", date(2026, 1, 5), {"2026-01-12", "2026-01-23"}),
        ("10.26 ~ 3 명", date(2026, 10, 1), {"2026-10-26"}),  # 맨 숫자는 기간 끝으로 보지 않음
    ],
)
def test_body_dates_lists_hyphen_years_and_wave_dash(text, posted, expected):
    assert {d.isoformat() for d in body_dates(text, posted)} == expected



def test_t16f_value_year_must_match_the_year_in_the_quote():
    body = "작년 마감 2025.10.31. 올해 신청 10.31까지. 대상: 전 학과 2학년 재학생."
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_end={"value": "2026-10-31", "quote": "2025.10.31"}, apply_start={"value": None}),
        body, TODAY, posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_end").source == "unverified_quote"


def test_t16g_unread_format_does_not_reject_a_quoted_date():
    # 날짜 추출이 읽지 못하는 표기('10-26(월)')여도 인용에 월·일이 있으면 걸러내지 않고, 연도는 작성일 규칙으로 맞춘다
    # (명세 3절 9번 C의 '읽지 못한 표기' 경로). 인용 '10. 26.'은 추출이 읽어 버려 이 경로를 지나지 않았다.
    assert body_dates("10-26(월)", date(2026, 10, 1)) == set()
    body = BODY.replace("2026.10.15", "10-26(월)")
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": "2026-10-26", "quote": "10-26(월)"}),
        body, TODAY, posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_start").source == "text_quote"
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": "2025-10-26", "quote": "10-26(월)"}),
        body, TODAY, posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_start").source == "unverified_quote"



def test_t16f2_past_year_elsewhere_in_body_does_not_rescue_a_wrong_year():
    body = "작년 마감 2025.10.31. 올해 신청 10.31까지. 대상: 전 학과 2학년 재학생."
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_end={"value": "2025-10-31", "quote": "10.31"}, apply_start={"value": None}),
        body, TODAY, posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_end").source == "unverified_quote"


def test_t16e_day_only_range_end_needs_the_month_in_the_quote():
    # 인용에 마감의 월·일이 직접 없으면 추출기가 읽어 내도 근거로 쓰지 않는다(추출기의 오독이 통과 근거가 되지 않게)
    body = BODY + " 접수기간 : 2027. 1. 12.(월) ~ 23.(금)"
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_end={"value": "2027-01-23", "quote": "2027. 1. 12.(월) ~ 23.(금)"}, apply_start={"value": None}),
        body, date(2027, 1, 15), posted_on=date(2027, 1, 5),
    )
    assert _reason(v, "apply_end").source == "unverified_quote" and v.verdict == "확인 필요"



def test_year_window_gives_one_year_per_month_day():
    # 연도 없는 날짜는 해가 하나만 나와야 한다(두 해가 다 후보면 틀린 연도가 통과한다)
    for posted in (date(2026, 1, 10), date(2026, 3, 1), date(2026, 10, 1), date(2026, 12, 20)):
        for month, day in ((1, 5), (3, 31), (8, 1), (12, 1), (12, 24)):
            assert len(body_dates(f"마감 {month}.{day}", posted)) == 1, (posted, month, day)



@pytest.mark.parametrize("text", ["신청 10.15 - 2. 대상", "10.31.(금) ~ 5. 제출"])
def test_list_number_after_a_range_mark_is_not_a_range_end(text):
    # 기간 표시 뒤의 목록 번호를 끝 일로 읽으면 공지에 없는 날짜가 근거로 통과한다
    found = {d.isoformat() for d in body_dates(text, date(2026, 10, 1))}
    assert "2026-11-02" not in found and "2026-11-05" not in found


# --- 연도 규칙 (라): 기간의 마감이 작성일 30일 전 이후인 가장 이른 해. 시작일은 그 마감에 맞춘다 ---


@pytest.mark.parametrize(
    "text, posted, expected",
    [
        ("신청 10. 1. ~ 10. 31.", date(2026, 1, 15), {"2026-10-01", "2026-10-31"}),  # 연초에 올린 연간 계획
        ("신청 9. 1. ~ 12. 31.", date(2026, 12, 1), {"2026-09-01", "2026-12-31"}),  # 기간 중 공지: 시작은 마감의 해를 따른다
        ("신청 9.25 ~ 10.10", date(2026, 10, 1), {"2026-09-25", "2026-10-10"}),
        ("접수 12. 28. ~ 1. 10.", date(2027, 1, 3), {"2026-12-28", "2027-01-10"}),  # 해를 걸친 기간 중 공지
        ("마감 1.5", date(2026, 12, 20), {"2027-01-05"}),
        ("마감 10. 20.", date(2026, 11, 1), {"2026-10-20"}),  # 마감 직후(30일 안) 공지는 그해
        ("마감 9. 15.", date(2026, 11, 1), {"2027-09-15"}),  # 마감이 30일 넘게 지난 날짜는 다음 해로 본다(규칙의 한계)
    ],
)
def test_year_rule_uses_the_period_deadline(text, posted, expected):
    assert {d.isoformat() for d in body_dates(text, posted)} == expected


def test_annual_plan_deadline_posted_early_in_the_year_is_trusted():
    body = "대상: 전 학과 2학년 재학생. 신청 10. 1. ~ 10. 31."
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": None}, apply_end={"value": "2026-10-31", "quote": "10. 1. ~ 10. 31."}),
        body, date(2026, 1, 20), posted_on=date(2026, 1, 15),
    )
    assert _reason(v, "apply_end").source == "text_quote"


@pytest.mark.parametrize(
    "text",
    ["접수 10.15 ~ 20(명 선착순)", "접수 10.15 - 20", "접수 10.15 ~ 20" + chr(10) + "문의 학생처"],
)
def test_bare_number_after_a_range_mark_is_not_a_date(text):
    # 사람 수 같은 맨 숫자를 기간 끝 일로 읽으면 공지에 없는 날짜가 근거로 통과한다
    assert {d.isoformat() for d in body_dates(text, date(2026, 10, 1))} == {"2026-10-15"}


@pytest.mark.parametrize("text", ["접수 10.15 ~ 20.(화)", "접수 10.15 ~ 20일", "접수 10.15 ~ 20." + chr(10) + "문의"])
def test_day_with_weekday_or_unit_after_a_range_mark_is_a_date(text):
    assert {d.isoformat() for d in body_dates(text, date(2026, 10, 1))} == {"2026-10-15", "2026-10-20"}


# --- 추출기가 지어낸 날짜는 근거가 되지 않는다(B는 인용 안의 월·일만 본다) ---


@pytest.mark.parametrize(
    "quote, value",
    [
        ("신청 10.15 ~ 20(일반 10명)", "2026-10-20"),
        ("10.15 - 3일간 운영", "2026-11-03"),
        ("마감 10.31.(금)" + chr(10) + "- 5(목) 면접", "2026-11-05"),
        ("접수 10.15(목) 14:00~16", "2026-10-16"),
    ],
)
def test_dates_not_written_in_the_quote_are_not_trusted(quote, value):
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": None}, apply_end={"value": value, "quote": quote}),
        quote + " 대상: 전 학과 2학년 재학생.", date(2026, 10, 2), posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_end").source == "unverified_quote"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("신청 10.15 ~ 20(일반 10명)", {"2026-10-15"}),
        ("10.15 - 3일간 운영", {"2026-10-15"}),
        ("마감 10.15 ~ 20일 이내 발표", {"2026-10-15"}),
        ("마감 10.31.(금)" + chr(10) + "- 5(목) 면접", {"2026-10-31"}),
        ("접수 10.15(목) 14:00~16", {"2026-10-15"}),
    ],
)
def test_extractor_does_not_make_up_range_ends(text, expected):
    assert {d.isoformat() for d in body_dates(text, date(2026, 10, 1))} == expected


def _year_ok(quote, value, posted):
    from mjc_connector.eligibility import _year_is_consistent

    return _year_is_consistent(quote, date.fromisoformat(value), posted)


def test_misread_quote_still_checks_the_year_by_the_rule():
    # '10. 11.6'(10번 항목)에서 날짜를 잘못 읽어도 값의 월·일에 연도 규칙을 적용해 틀린 연도를 잡는다
    assert not _year_ok("10. 11.6 마감", "2025-11-06", date(2026, 10, 1))
    assert _year_ok("10. 11.6 마감", "2026-11-06", date(2026, 10, 1))


def test_bullets_on_separate_lines_are_not_one_range():
    quote = "- 3. 2. 개강" + chr(10) + "- 1. 10. 신청 마감"
    assert _year_ok(quote, "2027-03-02", date(2026, 12, 1))
    assert not _year_ok(quote, "2026-03-02", date(2026, 12, 1))


def test_yearless_start_next_to_a_written_year_is_not_guessed():
    # 인용에 연도가 적혀 있으면 그 날짜 앞에 연도가 직접 적힌 값만 통과한다(작성일로 추정하지 않는다)
    assert not _year_ok("3. 2. ~ 2026. 12. 31.", "2026-03-02", date(2026, 5, 1))
    assert not _year_ok("3. 2. ~ 2026. 12. 31.", "2027-03-02", date(2026, 5, 1))
    assert _year_ok("3. 2. ~ 2026. 12. 31.", "2026-12-31", date(2026, 5, 1))


# --- 연도 확인은 확실할 때만 통과한다(연도가 적혀 있는데 못 읽었거나 해가 둘이면 확인 필요) ---


@pytest.mark.parametrize("quote", ["마감:2025.10.31", "2025.10.31 시상식", "2025.10.31 점검", "24.10.31"])
def test_a_written_year_that_was_not_read_does_not_let_another_year_pass(quote):
    assert not _year_ok(quote, "2026-10-31", date(2026, 10, 1))


def test_two_years_for_the_same_month_day_is_not_confirmed():
    quote = "3. 2. ~ 12. 31. (개강 3. 2.)"
    assert not _year_ok(quote, "2025-03-02", date(2026, 1, 10))
    assert not _year_ok(quote, "2026-03-02", date(2026, 1, 10))


def test_month_day_check_ignores_numbers_with_units():
    from mjc_connector.eligibility import _quote_has_date

    assert not _quote_has_date("평점 3.5 이상, 마감 10.31", date(2026, 3, 5))
    assert _quote_has_date("평점 3.5 이상, 마감 10.31", date(2026, 10, 31))


@pytest.mark.parametrize(
    "quote",
    ["2025년도 11월 6일", "2025학년도 11월 6일", "2025 11.6", "'25 11.6", "11월 6일(2025년)", "작년(2025) 마감 11.6",
     "2025.10.31 발표, 이의신청 11.6까지", "2025. 10. 31. 공고 / 11. 6. 마감"],
)
def test_any_written_year_blocks_a_guessed_year(quote):
    assert not _year_ok(quote, "2026-11-06", date(2026, 10, 1))


@pytest.mark.parametrize("quote", ["면접 10.26/11.6", "10.26. 11.6 마감"])
def test_day_of_an_earlier_date_is_not_a_two_digit_year(quote):
    assert not _year_ok(quote, "2026-11-06", date(2025, 10, 1))


@pytest.mark.parametrize(
    "quote, value",
    [
        ("근로시간 2.5시간, 마감 10.31", "2027-02-05"),
        ("거리 1.5km 이내", "2027-01-05"),
        ("10.31까지 3.15호 강의실", "2027-03-15"),
        ("평점 3.5/4.5", "2027-03-05"),
        ("평점 4.5 만점", "2027-04-05"),
        ("2. 5명 선발", "2027-02-05"),
        ("공문 제11-6호", "2026-11-06"),
    ],
)
def test_numbers_with_units_are_not_month_day(quote, value):
    from mjc_connector.eligibility import _quote_has_date

    assert not _quote_has_date(quote, date.fromisoformat(value))


def test_range_end_takes_a_two_digit_year_written_on_the_start():
    # 시작에만 두 자리 연도를 적은 기간(G3 실제 공지 표기): 마감은 그 연도를 이어받는다
    quote = "신청 접수 기간 : 26.8.12.(수) 9시∼9.9.(수) 18시"
    assert _year_ok(quote, "2026-09-09", date(2026, 8, 1))
    assert not _year_ok(quote, "2027-09-09", date(2026, 8, 1))


@pytest.mark.parametrize(
    "quote, value",
    [
        ("주 4.5일제", "2027-04-05"),
        ("1.2학년 재학생", "2027-01-02"),
        ("첨부파일 10.5MB 이하", "2026-10-05"),
        ("2-3학년", "2027-02-03"),
        ("3-1반", "2027-03-01"),
        ("2. 1학기", "2027-02-01"),
        ("경쟁률 3.2:1", "2027-03-02"),
        ("무게 2.5kg", "2027-02-05"),
        ("길이 3.5mm", "2027-03-05"),
    ],
)
def test_more_numbers_with_units_are_not_month_day(quote, value):
    from mjc_connector.eligibility import _quote_has_date

    assert not _quote_has_date(quote, date.fromisoformat(value))


@pytest.mark.parametrize("quote", ["’25 11.6 마감", "‘25 11.6", "25학년도 2학기 11.6 마감", "25년도 11.6 마감"])
def test_more_written_year_forms_block_a_guessed_year(quote):
    assert not _year_ok(quote, "2026-11-06", date(2026, 10, 1))


def test_typographic_apostrophe_year_written_on_the_date_passes():
    assert _year_ok("’26. 10. 31.(금) 마감", "2026-10-31", date(2026, 10, 1))
    assert not _year_ok("’26. 10. 31.(금) 마감", "2025-10-31", date(2026, 10, 1))


# --- B는 점·슬래시·하이픈 월·일 뒤에 날짜다운 말이 올 때만 인정한다(허용 목록) ---


@pytest.mark.parametrize(
    "quote, value",
    [
        ("평균평점 2.5 또는 백분위 70", "2026-02-05"),  # G3 09번 원문 표기
        ("평점 3.5(B+) 이상", "2027-03-05"),
        ("수업일수 1/3 경과 전 등록금 반환", "2027-01-03"),
        ("3-4교시 수업", "2027-03-04"),
        ("결과는 2-3일 이내 통보", "2027-02-03"),
        ("1-2월 중 실시", "2027-01-02"),
        ("평점 3.5, B+", "2027-03-05"),
    ],
)
def test_month_day_needs_a_date_like_tail(quote, value):
    from mjc_connector.eligibility import _quote_has_date

    assert not _quote_has_date(quote, date.fromisoformat(value))


@pytest.mark.parametrize(
    "quote, value",
    [
        ("마감 10.31.", "2026-10-31"),
        ("10.31.(금) 18:00까지", "2026-10-31"),
        ("10.31(금)", "2026-10-31"),
        ("10.31까지 제출", "2026-10-31"),
        ("10.15 ~ 10.31", "2026-10-15"),
        ("10.15~10.31", "2026-10-31"),
        ("10.31 18:00 마감", "2026-10-31"),
        ("11.6 마감", "2026-11-06"),
        ("10/31", "2026-10-31"),
        ("2026-11-06", "2026-11-06"),
        ("10월 31일 신청", "2026-10-31"),
        ("10월 31일까지", "2026-10-31"),
        ("2026. 10. 31.(토)", "2026-10-31"),
    ],
)
def test_month_day_with_a_date_like_tail_is_accepted(quote, value):
    from mjc_connector.eligibility import _quote_has_date

    assert _quote_has_date(quote, date.fromisoformat(value))


@pytest.mark.parametrize("quote", ["작년(25년) 마감 11.6", "25년 2학기 11월 6일 마감", "25-2학기 성적 정정 11.6까지", "2025학년도 10월 26-11월 6일"])
def test_rare_written_year_forms_block_a_guessed_year(quote):
    assert not _year_ok(quote, "2026-11-06", date(2026, 10, 1))


# --- 인용은 본문에서 찾은 자리의 앞뒤 글자와 함께 본다(인용을 어디서 잘랐는지에 흔들리지 않게) ---


def _end_reason(body, quote, value, posted, today=None):
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": None}, apply_end={"value": value, "quote": quote}),
        body, today or posted, posted_on=posted,
    )
    return _reason(v, "apply_end")


@pytest.mark.parametrize(
    "body, quote, value, posted",
    [
        ("대상: 직전학기 평균평점 2.5 또는 백분위 70 이상", "직전학기 평균평점 2.5", "2026-02-05", date(2026, 2, 6)),  # G3 09
        ("자격심사 : 11월 1주 중", "자격심사 : 11월 1", "2026-11-01", date(2026, 10, 16)),  # G3 31
        ("신청 2/6~2/11 학생처", "2/6~2/1", "2025-02-06", date(2026, 2, 6)),  # G3 09: 숫자 중간에서 자른 인용
        ("국가장학부-4262(2025.10.15.) 관련", "10.15", "2026-10-15", date(2026, 2, 23)),  # G3 08: 연도만 빼고 자른 인용
        ("신청: 2026.2.9.(월) ~ 2027.02.20.(금)", "02.20", "2026-02-20", date(2026, 3, 18)),  # G3 07
    ],
)
def test_cut_quotes_are_judged_with_the_text_around_them(body, quote, value, posted):
    assert _end_reason(body, quote, value, posted).source == "unverified_quote"


def test_a_cleanly_cut_quote_still_passes():
    body = "신청기간: 2026.10.15 ~ 2026.10.31. 접수 방법은 학과 사무실 방문."
    assert _end_reason(body, "2026.10.31", "2026-10-31", date(2026, 10, 1)).source == "text_quote"
    assert _end_reason("마감 10.31까지 제출", "10.31", "2026-10-31", date(2026, 10, 1)).source == "text_quote"


def test_a_quote_found_twice_must_hold_at_every_place():
    body = "작년 마감 2025.10.31. 올해 신청 10.31까지."
    assert _end_reason(body, "10.31", "2026-10-31", date(2026, 10, 1)).source == "unverified_quote"


def test_day_range_tail_is_not_a_month_day():
    from mjc_connector.eligibility import _quote_has_date

    assert not _quote_has_date("접수 9.1-15 학생처", date(2027, 1, 15))
    assert not _quote_has_date("신청 3.10-15", date(2026, 10, 15))


def test_line_breaks_inside_a_sentence_keep_the_range_year():
    # HTML에서 옮긴 본문은 괄호 안에도 줄바꿈이 들어간다(G3 17). 마감은 시작일의 연도를 이어받는다
    body = "신청기간" + chr(10) + ": 2026.03.18.(" + chr(10) + "수" + chr(10) + ") ~ 03.24.(" + chr(10) + "화" + chr(10) + ")"
    quote = "신청기간 : 2026.03.18.(수) ~ 03.24.(화)"
    assert _end_reason(body, quote, "2026-03-24", date(2026, 3, 17)).source == "text_quote"
    assert _end_reason(body, quote, "2025-03-24", date(2026, 3, 17)).source == "unverified_quote"


def test_t08b_all_image_values_without_body_images_are_not_trusted():
    """본문 이미지가 없는 공지에서 '이미지에서 읽었다'는 값은 근거로 쓰지 않는다. 맞아도 가능이 아니라 확인 필요."""
    fields = {
        name: {"value": spec, "from_image": True}
        for name, spec in {
            "grades": [2],
            "departments": ["정보통신공학과"],
            "statuses": ["재학"],
            "apply_start": "2026-10-15",
            "apply_end": "2026-10-31",
        }.items()
    }
    v = _run(Extraction.model_validate(fields), images=False)
    assert v.verdict == "확인 필요" and v.deadline is None
    for name in ("grades", "departments", "statuses", "apply_end"):
        assert (_reason(v, name).result, _reason(v, name).source) == ("unknown", "unverified_quote")
    assert "원본 이미지" not in v.answer_guide


def test_t65d_image_deadline_without_body_images_does_not_mention_an_image():
    v = _run(_extraction(apply_end={"value": "2026-10-19", "from_image": True}), images=False)
    assert v.verdict == "확인 필요"
    assert "이미지에서 읽은 기간" not in v.answer_guide


# --- T16~T16g 보강(mj-07): 판정 함수 수준에서 연도 규칙의 경계와 빠진 방향 ---


def _start_reason(body, quote, value, posted, today):
    v = evaluate(
        parse_profile(PROFILE),
        _extraction(apply_start={"value": value, "quote": quote}, apply_end={"value": None}),
        body, today, posted_on=posted,
    )
    return _reason(v, "apply_start")


def test_t16b_december_post_january_deadline_is_next_year():
    body = "대상: 전 학과 2학년 재학생. 신청 마감 1. 5.(화)"
    assert _end_reason(body, "1. 5.(화)", "2027-01-05", date(2026, 12, 20)).source == "text_quote"
    assert _end_reason(body, "1. 5.(화)", "2026-01-05", date(2026, 12, 20)).source == "unverified_quote"


def test_t16b_january_post_december_start_is_last_year_only_for_the_start():
    body = "대상: 전 학과 2학년 재학생. 접수 12. 28.(월) ~ 1. 10.(일)"
    quote = "12. 28.(월) ~ 1. 10.(일)"
    assert _start_reason(body, quote, "2026-12-28", date(2027, 1, 3), date(2027, 1, 4)).source == "text_quote"
    assert _start_reason(body, quote, "2027-12-28", date(2027, 1, 3), date(2027, 1, 4)).source == "unverified_quote"
    assert _end_reason(body, quote, "2027-01-10", date(2027, 1, 3)).source == "text_quote"
    assert _end_reason(body, quote, "2026-01-10", date(2027, 1, 3)).source == "unverified_quote"


@pytest.mark.parametrize(
    "deadline, expected_year",
    [("10. 2.", 2026), ("10. 1.", 2027)],  # 작성일 11/1 기준 30일 전은 그해, 31일 전은 다음 해
)
def test_t16b_grace_window_boundary_is_30_days(deadline, expected_year):
    month, day = (int(x) for x in deadline.rstrip(".").split("."))
    assert body_dates(f"마감 {deadline}", date(2026, 11, 1)) == {date(expected_year, month, day)}


def test_t16d_wrong_future_year_is_caught():
    body = BODY.replace("2026.10.31", "10.31")
    v = evaluate(
        parse_profile(PROFILE), _extraction(apply_end={"value": "2027-10-31", "quote": "10.31"}),
        body, TODAY, posted_on=date(2026, 10, 1),
    )
    assert _reason(v, "apply_end").source == "unverified_quote"
    assert v.verdict == "확인 필요"


def test_t16f_year_in_the_quote_is_checked_without_a_posted_date():
    body = "대상: 전 학과 2학년 재학생. 마감 2025.10.31."
    extraction = lambda value: _extraction(apply_start={"value": None}, apply_end={"value": value, "quote": "2025.10.31"})
    v = evaluate(parse_profile(PROFILE), extraction("2026-10-31"), body, TODAY)
    assert _reason(v, "apply_end").source == "unverified_quote"
    v = evaluate(parse_profile(PROFILE), extraction("2025-10-31"), body, TODAY)
    assert _reason(v, "apply_end").source == "text_quote" and _reason(v, "apply_end").result == "mismatch"


def test_t16g_unread_format_still_rejects_a_wrong_year():
    # 날짜 추출이 읽지 못하는 표기('1-5(화)')는 명세 3절 9번 C의 '읽지 못한 표기' 경로로 간다.
    # 그 경로에서도 연도 규칙이 해를 넘겨 적용되는지 본다(12월 작성 공지의 1월 마감은 다음 해).
    assert body_dates("1-5(화)", date(2026, 12, 20)) == set()
    body = "대상: 전 학과 2학년 재학생. 신청 마감 1-5(화)"
    assert _end_reason(body, "1-5(화)", "2027-01-05", date(2026, 12, 20)).source == "text_quote"
    assert _end_reason(body, "1-5(화)", "2026-01-05", date(2026, 12, 20)).source == "unverified_quote"
