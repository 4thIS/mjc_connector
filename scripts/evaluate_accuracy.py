"""라벨링한 공지로 AI 추출·판정 정확도를 잰다(진행도 dh-12).

정답 라벨과 AI 추출값(라벨링 때 AI가 쓴 초안)을 필드마다 비교하고, 고정한 학생 프로필로 두 값의 판정이 같은지 본다.
텍스트 공지와 이미지가 있는 공지(이미지 전용·혼합)를 나눠 센다. 판정일은 공지 작성일로 고정해 같은 입력이면 같은 결과가 나온다.
공지 원문·라벨은 비공개 자료라 이 리포에 두지 않고, 실행할 때 경로를 받는다.

사용:
    python scripts/evaluate_accuracy.py --gold <정답.json> --drafts <초안.json ...> --originals <원문 폴더 ...> [--out <결과.md>]

- 정답: {번호: 라벨} 형태. 라벨 칸은 notice_id, 작성일, 본문 형태, organizer, refers_elsewhere, 첨부 확인, 범위 밖 조건,
  grades·departments·statuses·apply_start·apply_end({value, 근거(본문/이미지/첨부/없음), 근거 문장})
- 초안: 라벨과 같은 칸의 목록(JSON 배열). 여러 파일을 줄 수 있다
- 원문 폴더(여러 개 가능): 공지마다 하위 폴더에 notice.json({id, detail: {body, attachments, body_images, truncated, posted_on}})
"""

import argparse
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mjc_connector.eligibility import (  # noqa: E402
    _quote_has_date,
    DateCondition,
    Extraction,
    GradeCondition,
    NameCondition,
    OtherCondition,
    Profile,
    evaluate,
)
from mjc_connector.tool import _PLACEHOLDER_BODIES  # noqa: E402

FIELDS = ("grades", "departments", "statuses", "apply_start", "apply_end")
FIELD_NAMES = {"grades": "대상 학년", "departments": "대상 학과", "statuses": "재학 상태", "apply_start": "시작일", "apply_end": "마감일"}
OUTCOMES = ("맞음", "틀림", "AI만 비움", "AI만 채움")
KINDS = ("텍스트", "이미지 포함")
VERDICTS = ("가능", "불가", "확인 필요")


@dataclass(frozen=True)
class NamedProfile:
    name: str
    profile: Profile
    query_date: date  # 이 학생이 공지를 조회한 날. 이날을 판정일로 쓰고, 이날까지 올라온 공지만 본다


# 팀장 결정(2026-12-04): 학과·학년·재학 상태와 조회일이 서로 다른 학생 셋.
# 판정 코드는 학과·학년·재학 상태와 판정일만 쓴다. 소득·수상·평점 같은 정보는 범위 밖 조건이라 AI가 판단하므로
# 이 평가에는 넣지 않고 시연 시나리오로 따로 확인한다. 휴학생 학년은 복학하면 다닐 학년으로 본다.
PROFILES = (
    NamedProfile("정보통신공학과 3학년 재학", Profile(department="정보통신공학과", grade=3, status="재학"), date(2026, 10, 18)),
    NamedProfile("커뮤니케이션디자인과 1학년 재학", Profile(department="커뮤니케이션디자인과", grade=1, status="재학"), date(2026, 9, 3)),
    NamedProfile("사회체육과 2학년 휴학", Profile(department="사회체육과", grade=2, status="휴학"), date(2026, 8, 18)),
)


def _normalized(value):
    if isinstance(value, list):
        return frozenset(str(v) for v in value)
    return value


def compare(gold, ai) -> str:
    """정답과 AI 값을 비교한다. 목록은 순서와 관계없이, 둘 다 비어 있으면 맞음으로 본다."""
    gold, ai = _normalized(gold), _normalized(ai)
    if gold == ai:
        return "맞음"
    if ai is None:
        return "AI만 비움"
    if gold is None:
        return "AI만 채움"
    return "틀림"


def kind(label: dict) -> str:
    return "텍스트" if label.get("본문 형태") == "텍스트" else "이미지 포함"


def _flat(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def _quote_or_image(sentence: str, body: str | None, has_images: bool = False, value=None) -> dict:
    """근거 문장을 실제 도구가 받는 근거로 바꾼다.

    1. 문장이 비면 근거 없음
    2. 본문을 모르면, 또는 문장 전체가 본문에 있으면 그대로 인용
    3. 라벨이 여러 출처를 합쳐 적은 경우('[본문] … / [이미지] …')는 나눈다. '[이미지]' 부분은 인용 후보에서 빼고,
       본문에 있는 부분 중 값(날짜)이 들어 있는 부분을 인용으로 쓴다
    4. 본문에 있는 부분이 없으면, '[이미지]' 표시가 있거나 공지에 본문 이미지가 있을 때만 이미지에서 읽은 값으로 넘긴다.
       그 밖에는 문장을 그대로 넘긴다(실제 도구처럼 '근거 확인 안 됨'이 된다)
    """
    sentence = (sentence or "").strip()
    if not sentence:
        return {}
    if body is None or _flat(sentence) in _flat(body):
        return {"quote": sentence}
    marked_image, candidates, current = False, [], ""
    for part in re.split(r"\s/\s", sentence):
        tag = re.match(r"^\s*\[([^\]]*)\]\s*", part)
        if tag:
            current = tag.group(1)  # 표시가 없는 조각은 앞 조각의 표시를 이어받는다
        text = (part[tag.end():] if tag else part).strip()
        if "이미지" in current:
            marked_image = True
            continue
        if text and _flat(text) in _flat(body):
            candidates.append(text)
    is_date = isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is not None
    if candidates and is_date:
        for text in candidates:
            if _quote_has_date(text, date.fromisoformat(value)):
                return {"quote": text}
        # 날짜가 본문 부분에 없으면 이미지에서 읽은 날짜다(이미지가 있을 때). 없으면 아래에서 첫 후보로
        if marked_image or has_images:
            return {"from_image": True}
    if candidates:
        return {"quote": candidates[0]}
    if marked_image or has_images:
        return {"from_image": True}
    return {"quote": sentence}


def _evidence(cell: dict, body: str | None = None, has_images: bool = False) -> dict:
    """라벨의 근거를 판정 입력의 근거로 바꾼다. 본문이면 인용(_quote_or_image), 이미지면 이미지에서 읽음, 첨부·없음이면 근거 없음."""
    source = cell.get("근거")
    if source == "본문":
        return _quote_or_image(cell.get("근거 문장") or "", body, has_images, cell.get("value"))
    if source == "이미지":
        return {"from_image": True}
    return {}


def to_extraction(label: dict, body: str | None = None, has_images: bool = False) -> Extraction:
    """라벨(정답 또는 AI 초안)을 판정 함수의 입력으로 바꾼다. body(공지 본문)를 주면 근거 문장을 본문과 대조한다.

    has_images는 공지에 본문 이미지가 있는지다. 본문에 없는 근거를 이미지에서 읽은 값으로 볼지 정할 때 쓴다.
    """
    def cell(name):
        return label.get(name) or {"value": None}

    def ev(name):
        return _evidence(cell(name), body, has_images)

    others = []
    for item in label.get("범위 밖 조건") or []:
        others.append(OtherCondition(text=item.get("조건") or "", **_evidence(item, body, has_images)))
    refers = label.get("refers_elsewhere")
    return Extraction(
        organizer=label.get("organizer"),
        grades=GradeCondition(value=cell("grades").get("value"), **ev("grades")),
        departments=NameCondition(value=cell("departments").get("value"), **ev("departments")),
        statuses=NameCondition(value=cell("statuses").get("value"), **ev("statuses")),
        apply_start=DateCondition(value=cell("apply_start").get("value"), **ev("apply_start")),
        apply_end=DateCondition(value=cell("apply_end").get("value"), **ev("apply_end")),
        other_conditions=others,
        images_checked=kind(label) == "이미지 포함",
        refers_elsewhere=_quote_or_image(refers, body, has_images) if refers else None,
    )


def _verdict(label: dict, detail: dict, profile: Profile, today: date | None = None) -> str:
    """판정일(today)을 주지 않으면 작성일로 고정한다(같은 입력이면 같은 결과).

    글자 없는 공지의 안내 문구는 evaluate_eligibility 도구와 똑같이 본문으로 쓰지 않는다.
    """
    posted = date.fromisoformat(label["작성일"])
    body = detail.get("body") or ""
    no_text = body in _PLACEHOLDER_BODIES
    if no_text:
        body = ""
    return evaluate(
        profile,
        to_extraction(label, body, bool(detail.get("body_images"))),
        body,
        today or posted,
        posted,
        has_attachments=bool(detail.get("attachments")),
        body_truncated=bool(detail.get("truncated")),
        body_has_no_text=no_text,
        has_body_images=bool(detail.get("body_images")),
    ).verdict


def _load(gold_path: Path, draft_paths: list[Path], originals: Path):
    gold = json.loads(Path(gold_path).read_text(encoding="utf-8"))
    drafts = {}
    for path in draft_paths:
        for item in json.loads(Path(path).read_text(encoding="utf-8")):
            drafts[item["notice_id"]] = item
    details = {}
    folders = [originals] if isinstance(originals, (str, Path)) else originals  # 원문 폴더를 여러 개 받을 수 있다
    for folder in folders:
        for path in sorted(Path(folder).glob("*/notice.json")):
            notice = json.loads(path.read_text(encoding="utf-8"))
            details[notice["id"]] = notice.get("detail") or {}
    return gold, drafts, details


def evaluate_all(gold_path: Path, draft_paths: list[Path], originals: Path) -> dict:
    gold, drafts, details = _load(gold_path, draft_paths, originals)
    fields = {k: {f: Counter() for f in FIELDS} for k in KINDS}
    counts = Counter()
    verdicts = {p.name: {k: Counter() for k in KINDS} for p in PROFILES}
    unsure = {p.name: {k: Counter() for k in KINDS} for p in PROFILES}
    by_query_date = {p.name: {"공지": 0, "일치": Counter(), "AI 판정": Counter()} for p in PROFILES}
    missing = []
    for key in sorted(gold, key=lambda k: int(k) if str(k).isdigit() else str(k)):
        label = gold[key]
        ai = drafts.get(label["notice_id"])
        detail = details.get(label["notice_id"])
        if ai is None or detail is None:
            missing.append(str(key))
            continue
        group = kind(label)
        counts[group] += 1
        for field in FIELDS:
            fields[group][field][compare((label.get(field) or {}).get("value"), (ai.get(field) or {}).get("value"))] += 1
        for named in PROFILES:
            expected = _verdict(label, detail, named.profile)
            got = _verdict(ai, detail, named.profile)
            verdicts[named.name][group]["같음" if expected == got else "다름"] += 1
            unsure[named.name][group][got] += 1
            # 조회일 기준: 조회일까지 올라온 공지만, 조회일을 판정일로 본다
            if date.fromisoformat(label["작성일"]) <= named.query_date:
                view = by_query_date[named.name]
                expected = _verdict(label, detail, named.profile, named.query_date)
                got = _verdict(ai, detail, named.profile, named.query_date)
                view["공지"] += 1
                view["일치"]["같음" if expected == got else "다름"] += 1
                view["AI 판정"][got] += 1
    return {
        "counts": dict(counts), "fields": fields, "verdicts": verdicts, "ai_verdicts": unsure,
        "by_query_date": by_query_date, "missing": missing,
    }


def _rate(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole * 100:.0f}%)" if whole else "-"


def render(result: dict) -> str:
    counts = result["counts"]
    total = sum(counts.values())
    lines = [
        "# 추출·판정 정확도",
        "",
        f"- 공지 {total}건: " + ", ".join(f"{k} {counts.get(k, 0)}건" for k in KINDS),
        "- AI 추출값은 라벨링 때 AI가 쓴 초안이다. 정답은 그 초안을 검토해 확정했으므로 실제보다 높게 나올 수 있다.",
        "- 판정일은 공지 작성일로 고정했다.",
        "- 한계: 본문 형태가 텍스트인 공지는 본문 이미지가 있어도 AI가 이미지를 읽지 않은 것으로 넘긴다. '학생 대상 아님' 공지도 판정 통계에 들어간다.",
    ]
    if result["missing"]:
        lines.append(f"- 초안이나 원문이 없어 뺀 라벨: {', '.join(result['missing'])}")
    lines += ["", "## 필드별 추출 정확도", "", "| 필드 | 공지 | " + " | ".join(OUTCOMES) + " | 맞음 비율 |", "|---|---|" + "---|" * len(OUTCOMES) + "---|"]
    for field in FIELDS:
        for group in KINDS + ("전체",):
            counter = Counter()
            for g in (KINDS if group == "전체" else (group,)):
                counter.update(result["fields"][g][field])
            whole = sum(counter.values())
            lines.append(
                f"| {FIELD_NAMES[field]} | {group} | " + " | ".join(str(counter[o]) for o in OUTCOMES) + f" | {_rate(counter['맞음'], whole)} |"
            )
    lines += ["", "## 판정 일치율(AI 추출값으로 낸 판정 = 정답으로 낸 판정)", "", "| 프로필 | 텍스트 | 이미지 포함 | 전체 |", "|---|---|---|---|"]
    for named in PROFILES:
        row = result["verdicts"][named.name]
        both = row["텍스트"] + row["이미지 포함"]
        lines.append(
            f"| {named.name} | {_rate(row['텍스트']['같음'], sum(row['텍스트'].values()))} | "
            f"{_rate(row['이미지 포함']['같음'], sum(row['이미지 포함'].values()))} | {_rate(both['같음'], sum(both.values()))} |"
        )
    lines += ["", "## AI 추출값으로 낸 판정 분포(\"확인 필요\" 비율)", "", "| 프로필 | 공지 | " + " | ".join(VERDICTS) + " | 확인 필요 비율 |", "|---|---|" + "---|" * len(VERDICTS) + "---|"]
    for named in PROFILES:
        for group in KINDS:
            counter = result["ai_verdicts"][named.name][group]
            whole = sum(counter.values())
            lines.append(f"| {named.name} | {group} | " + " | ".join(str(counter[v]) for v in VERDICTS) + f" | {_rate(counter['확인 필요'], whole)} |")
    lines += [
        "", "## 조회일 기준(조회일까지 올라온 공지만, 조회일을 판정일로)", "",
        "| 프로필 | 조회일 | 공지 | 판정 일치 | " + " | ".join(VERDICTS) + " |", "|---|---|---|---|" + "---|" * len(VERDICTS),
    ]
    for named in PROFILES:
        view = result["by_query_date"][named.name]
        lines.append(
            f"| {named.name} | {named.query_date.isoformat()} | {view['공지']} | {_rate(view['일치']['같음'], view['공지'])} | "
            + " | ".join(str(view["AI 판정"][v]) for v in VERDICTS) + " |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="라벨링한 공지로 AI 추출·판정 정확도를 잰다(진행도 dh-12)")
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--drafts", type=Path, nargs="+", required=True)
    parser.add_argument("--originals", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    text = render(evaluate_all(args.gold, args.drafts, args.originals))
    if args.out:
        args.out.write_bytes(text.encode("utf-8"))
    else:
        sys.stdout.buffer.write(text.encode("utf-8"))


if __name__ == "__main__":
    main()
