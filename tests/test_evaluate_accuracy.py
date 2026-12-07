"""정확도 평가 스크립트(scripts/evaluate_accuracy.py) 테스트. 비공개 자료 대신 직접 만든 작은 예시를 쓴다."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("evaluate_accuracy", ROOT / "scripts" / "evaluate_accuracy.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

BODY = "대상: 재학생. 신청기간: 2026.10.15.(목) ~ 2026.10.31.(토)"


def _label(**override):
    base = {
        "notice_id": "1:BM1:BD1",
        "작성일": "2026-10-10",
        "본문 형태": "텍스트",
        "organizer": "school",
        "refers_elsewhere": None,
        "첨부 확인": "첨부 없음",
        "범위 밖 조건": [],
        "grades": {"value": None, "근거": "없음", "근거 문장": None},
        "departments": {"value": None, "근거": "없음", "근거 문장": None},
        "statuses": {"value": ["재학"], "근거": "본문", "근거 문장": "대상: 재학생"},
        "apply_start": {"value": "2026-10-15", "근거": "본문", "근거 문장": "2026.10.15.(목)"},
        "apply_end": {"value": "2026-10-31", "근거": "본문", "근거 문장": "2026.10.31.(토)"},
    }
    base.update(override)
    return base


@pytest.mark.parametrize(
    "gold, ai, expected",
    [
        (None, None, "맞음"),
        (["재학"], ["재학"], "맞음"),
        (["재학", "휴학"], ["휴학", "재학"], "맞음"),  # 목록은 순서와 관계없이 같은지 본다
        ("2026-10-31", "2026-10-31", "맞음"),
        ("2026-10-31", "2026-11-01", "틀림"),
        (["재학"], None, "AI만 비움"),
        (None, ["재학"], "AI만 채움"),
        ("ANY", "ANY", "맞음"),
    ],
)
def test_compare_field(gold, ai, expected):
    assert ev.compare(gold, ai) == expected


def test_label_becomes_an_extraction_with_quotes_and_image_flags():
    label = _label(apply_end={"value": "2026-10-31", "근거": "이미지", "근거 문장": "10.31까지"})
    extraction = ev.to_extraction(label)
    assert extraction.statuses.value == ["재학"] and extraction.statuses.quote == "대상: 재학생"
    assert extraction.apply_end.from_image and extraction.apply_end.quote is None
    assert extraction.grades.value is None


def test_image_kind_follows_the_body_form():
    assert ev.kind(_label(**{"본문 형태": "텍스트"})) == "텍스트"
    assert ev.kind(_label(**{"본문 형태": "혼합"})) == "이미지 포함"
    assert ev.kind(_label(**{"본문 형태": "이미지 전용"})) == "이미지 포함"


def _write_inputs(tmp_path, gold_labels, ai_labels):
    gold = tmp_path / "gold.json"
    gold.write_text(json.dumps({str(i + 1): g for i, g in enumerate(gold_labels)}, ensure_ascii=False), encoding="utf-8")
    drafts = tmp_path / "drafts.json"
    drafts.write_text(json.dumps(ai_labels, ensure_ascii=False), encoding="utf-8")
    originals = tmp_path / "originals"
    for i, g in enumerate(gold_labels):
        folder = originals / f"{i + 1:02d}"
        folder.mkdir(parents=True)
        detail = {"body": BODY, "attachments": [], "body_images": [], "truncated": False, "posted_on": g["작성일"]}
        (folder / "notice.json").write_text(json.dumps({"id": g["notice_id"], "detail": detail}, ensure_ascii=False), encoding="utf-8")
    return gold, [drafts], originals


def test_report_counts_fields_and_verdicts(tmp_path):
    gold = _label()
    ai = _label(apply_end={"value": "2026-11-01", "근거": "본문", "근거 문장": "2026.10.31.(토)"})
    paths = _write_inputs(tmp_path, [gold], [ai])
    result = ev.evaluate_all(*paths)
    assert result["fields"]["텍스트"]["apply_end"]["틀림"] == 1
    assert result["fields"]["텍스트"]["statuses"]["맞음"] == 1
    # 정답으로 낸 판정과 AI 추출값으로 낸 판정이 프로필마다 기록된다
    assert set(result["verdicts"]) == {p.name for p in ev.PROFILES}


def test_same_input_gives_the_same_report(tmp_path):
    paths = _write_inputs(tmp_path, [_label()], [_label()])
    assert ev.render(ev.evaluate_all(*paths)) == ev.render(ev.evaluate_all(*paths))


def test_profiles_carry_a_query_date():
    dates = {p.name: p.query_date for p in ev.PROFILES}
    assert dates == {
        "정보통신공학과 3학년 재학": __import__("datetime").date(2026, 10, 18),
        "커뮤니케이션디자인과 1학년 재학": __import__("datetime").date(2026, 9, 3),
        "사회체육과 2학년 휴학": __import__("datetime").date(2026, 8, 18),
    }


def test_query_date_view_skips_notices_posted_later_and_judges_on_that_day(tmp_path):
    early = _label(notice_id="1:BM1:BD1", 작성일="2026-08-01",
                   apply_end={"value": "2026-08-20", "근거": "본문", "근거 문장": "2026.08.20.(목)"})
    late = _label(notice_id="1:BM1:BD2", 작성일="2026-12-01")
    gold, drafts, originals = _write_inputs(tmp_path, [early, late], [early, late])
    for folder, body in (("01", "마감 2026.08.20.(목)"), ("02", BODY)):
        path = originals / folder / "notice.json"
        data = __import__("json").loads(path.read_text(encoding="utf-8"))
        data["detail"]["body"] = body
        path.write_text(__import__("json").dumps(data, ensure_ascii=False), encoding="utf-8")
    result = ev.evaluate_all(gold, drafts, originals)
    by_date = result["by_query_date"]
    # 8/18 조회: 8/1 공지만 본다(12/1 공지는 아직 없다). 마감 8/20이라 아직 지나지 않았다
    assert by_date["사회체육과 2학년 휴학"]["공지"] == 1
    # 10/18 조회: 8/1 공지의 마감 8/20이 지났으므로 정답 판정이 '불가'가 될 수 있는 날로 판정한다
    assert by_date["정보통신공학과 3학년 재학"]["공지"] == 1
    assert by_date["정보통신공학과 3학년 재학"]["일치"]["같음"] == 1


def test_originals_can_come_from_several_folders(tmp_path):
    first = _label(notice_id="1:BM1:BD1")
    second = _label(notice_id="1:BM1:BD2")
    gold, drafts, originals = _write_inputs(tmp_path, [first, second], [first, second])
    other = tmp_path / "other"
    other.mkdir()
    (originals / "02").rename(other / "02")
    result = ev.evaluate_all(gold, drafts, [originals, other])
    assert sum(result["counts"].values()) == 2 and result["missing"] == []


def test_evidence_not_in_the_body_is_read_from_an_image_only_when_the_notice_has_images():
    """실제 도구처럼, 본문에 없는 근거는 공지에 본문 이미지가 있을 때만 이미지에서 읽은 값으로 넘긴다."""
    label = _label(refers_elsewhere="센터 홈페이지 게시글 확인 후")
    with_images = ev.to_extraction(label, BODY, has_images=True)
    assert with_images.refers_elsewhere.from_image and with_images.refers_elsewhere.quote is None
    text_only = ev.to_extraction(label, BODY, has_images=False)
    assert text_only.refers_elsewhere.quote == "센터 홈페이지 게시글 확인 후" and not text_only.refers_elsewhere.from_image
    assert ev.to_extraction(_label(refers_elsewhere="대상: 재학생"), BODY).refers_elsewhere.quote == "대상: 재학생"


def test_empty_evidence_sentence_is_no_evidence():
    cell = {"value": ["재학"], "근거": "본문", "근거 문장": "  "}
    extraction = ev.to_extraction(_label(statuses=cell), BODY, has_images=True)
    assert extraction.statuses.quote is None and not extraction.statuses.from_image


def test_whole_sentence_in_the_body_is_kept_even_with_a_slash():
    body = "신청 기간: 11. 3.(월) / 마감: 11. 7.(금)"
    cell = {"value": "2026-11-07", "근거": "본문", "근거 문장": body}
    assert ev.to_extraction(_label(apply_end=cell), body).apply_end.quote == body


def test_combined_evidence_picks_the_body_part_with_the_value():
    body = "신청 기간: 11. 3.(월) 접수. 마감: 11. 7.(금) 18시"
    cell = {"value": "2026-11-07", "근거": "본문", "근거 문장": "[본문] 신청 기간: 11. 3.(월) / [본문] 마감: 11. 7.(금)"}
    assert ev.to_extraction(_label(apply_end=cell), body).apply_end.quote == "마감: 11. 7.(금)"


def test_image_marked_part_is_not_used_as_a_quote():
    body = "[이미지 안내] 대상: 재학생"
    cell = {"value": ["재학"], "근거": "본문", "근거 문장": "[이미지] 대상: 재학생"}
    extraction = ev.to_extraction(_label(statuses=cell), body)
    assert extraction.statuses.from_image and extraction.statuses.quote is None
    combined = {"value": ["재학"], "근거": "본문", "근거 문장": "[본문] 대상: 재학생 / [이미지] 모든 대학생"}
    assert ev.to_extraction(_label(statuses=combined), BODY).statuses.quote == "대상: 재학생"


def test_date_only_in_the_image_part_is_read_from_the_image():
    body = "신청 안내: 아래 포스터 참고"
    cell = {"value": "2026-11-07", "근거": "본문", "근거 문장": "[본문] 신청 안내 / [이미지] 마감 11월 7일"}
    extraction = ev.to_extraction(_label(apply_end=cell), body, has_images=True)
    assert extraction.apply_end.from_image and extraction.apply_end.quote is None


def test_untagged_piece_after_an_image_part_stays_an_image_part():
    cell = {"value": ["재학"], "근거": "본문", "근거 문장": "[이미지] 포스터 문구 / 대상: 재학생"}
    extraction = ev.to_extraction(_label(statuses=cell), "대상: 재학생 안내")
    assert extraction.statuses.from_image and extraction.statuses.quote is None


@pytest.mark.parametrize("placeholder", sorted(ev._PLACEHOLDER_BODIES))
def test_placeholder_body_is_judged_like_the_tool(monkeypatch, placeholder):
    """글자 없는 공지의 안내 문구는 실제 도구처럼 본문으로 쓰지 않고, 글자가 없다는 사실을 판정에 넘긴다."""
    seen = {}
    real = ev.evaluate

    def spy(profile, extraction, body, *args, **kwargs):
        seen.update(kwargs, body=body, extraction=extraction)
        return real(profile, extraction, body, *args, **kwargs)

    monkeypatch.setattr(ev, "evaluate", spy)
    cell = {"value": ["재학"], "근거": "본문", "근거 문장": "재학생 대상"}
    label = _label(**{"본문 형태": "이미지 전용", "statuses": cell})
    detail = {"body": placeholder, "body_images": ["https://example.com/a.png"], "attachments": [], "truncated": False}
    ev._verdict(label, detail, ev.PROFILES[0].profile)
    assert seen["body"] == "" and seen["body_has_no_text"] is True
    # 글자가 없으므로 본문 인용이 아니라 이미지에서 읽은 값으로 넘어간다
    assert seen["extraction"].statuses.from_image and seen["extraction"].statuses.quote is None


def test_text_body_is_passed_as_it_is(monkeypatch):
    seen = {}
    real = ev.evaluate

    def spy(profile, extraction, body, *args, **kwargs):
        seen.update(kwargs, body=body)
        return real(profile, extraction, body, *args, **kwargs)

    monkeypatch.setattr(ev, "evaluate", spy)
    ev._verdict(_label(), {"body": BODY}, ev.PROFILES[0].profile)
    assert seen["body"] == BODY and seen["body_has_no_text"] is False
