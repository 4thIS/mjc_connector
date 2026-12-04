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


def test_evidence_not_in_the_body_is_passed_as_read_from_an_image():
    """실제 도구처럼, 본문에 없는 근거는 이미지에서 읽은 값으로 넘긴다."""
    label = _label(refers_elsewhere="센터 홈페이지 게시글 확인 후")
    extraction = ev.to_extraction(label, BODY)
    assert extraction.refers_elsewhere.from_image and extraction.refers_elsewhere.quote is None
    extraction = ev.to_extraction(_label(refers_elsewhere="대상: 재학생"), BODY)
    assert extraction.refers_elsewhere.quote == "대상: 재학생"


def test_combined_evidence_uses_the_part_found_in_the_body():
    combined = {"value": ["재학"], "근거": "본문", "근거 문장": "[본문] 대상: 재학생 / [이미지] 모든 대학생"}
    extraction = ev.to_extraction(_label(statuses=combined), BODY)
    assert extraction.statuses.quote == "대상: 재학생" and not extraction.statuses.from_image
    only_image = {"value": ["재학"], "근거": "본문", "근거 문장": "[본문] 본문에 없는 문장 / [이미지] 모든 대학생"}
    extraction = ev.to_extraction(_label(statuses=only_image), BODY)
    assert extraction.statuses.from_image and extraction.statuses.quote is None
