"""LLM Wiki 보유 정보 대조: 공고의 참여자격 항목마다 필요한 회사 정보가 위키(llm-wiki)에 있는지 값 단위로 판정합니다.

위키(ff/llm-wiki/wiki)의 엔티티 페이지에는 '## 핵심 값' 표(항목 | 값 | 상태 | 근거)가 있고, 상태 열에 위키가 원자료를 대조한
결과(확인 / 문서 간 일치 / 단일 근거 / ⚠ 충돌 / ⚠ 미확인 / ⚠ 재확인)가 적혀 있습니다. 이 모듈은 그 표를 값 하나씩 읽습니다.
정합성 확인 앱(Firestore facts)에서 사람이 확정한 값({{fact:ID}}가 붙은 행)은 위키 상태보다 우선합니다.

값 하나의 분류
    확인       위키가 원자료로 확인했거나(확인·일치·단일 근거) 정합성 확인 앱에서 확정됨
    확인 필요  문서끼리 값이 다르거나(충돌) 근거가 약함(미확인·재확인) → 정합성 확인 앱에서 결정 필요
    자료 없음  위키가 '없음'으로 적은 값(증빙 파일 미보유 등)

자격 항목 하나의 판정(level)
    있음        필요한 회사 정보 중 '확인' 값이 있고 '자료 없음'이 없음(충돌·미확인은 note에 건수로)
    일부 있음   '확인' 값도 있지만 '자료 없음'(미보유 증빙 등)도 있음
    확인 필요   관련 값은 있으나 모두 충돌·미확인
    없음        위키·원자료에 관련 회사 정보가 없거나 모두 '자료 없음'
    공고 조건   공고 쪽 조건이라 회사 정보와 대조하지 않음(공동수급, 보증, 평가 기준 등)

유사 실적: 회사 사업 라인 키워드(config/keywords.json)가 공고명과 실적·지난 입찰·커리큘럼 페이지에 함께 나오는지로 고릅니다(추정).
위키 위치: 환경변수·.env의 LLM_WIKI_DIR (기본: 저장소 옆 ../ff/llm-wiki)
"""

from __future__ import annotations

import json
import os
import re
import sys
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402

FACTS_PATH = s01.DATA_DIR / "step00_facts.json"

# 자격 항목 → 볼 위키 페이지(경로 접두어)와 행(항목 이름 정규식). None = 공고 조건. pages=[] = 위키에 없는 주제(note로 이유)
RULES: dict[str, dict | None] = {
    "Q1": {"pages": ["entities/company/"], "rows": r"대표|설립", "what": "회사 기본정보(대표·설립)"},
    "Q2": {"pages": [], "note": "부정당업자 제재 이력은 위키·원자료에 없습니다. 조달청(나라장터)에서 직접 조회해야 합니다"},
    "Q3": {"pages": [], "note": "업종·면허 등록 정보(업종코드)가 위키·원자료에 없습니다. 사업자등록증·조달청 경쟁입찰참가자격등록증을 받아 등록해야 합니다"},
    "Q4": {"pages": [], "note": "직접생산확인증명서가 위키·원자료에 없습니다"},
    "Q5": {"pages": [], "note": "본사 소재지가 원자료에 '교육용 가상 주소'로만 적혀 있어 지역 조건을 판단할 수 없습니다"},
    "Q6": {"pages": ["entities/projects/"], "rows": r"금액|기간|시기|인원|발주처|규모|^[^`]*사$|기업|기관", "what": "수행 실적(금액·기간)", "per_page": True},
    "Q7": {"pages": ["entities/certs/credit-rating"], "rows": None, "what": "신용평가등급"},
    "Q8": {"pages": ["entities/certs/"], "exclude": ["entities/certs/credit-rating"], "rows": None, "what": "인증·등록", "per_page": True,
           "narrow": {r"ISO|품질": "iso9001", r"벤처": "venture", r"연구소|연구개발": "rnd-lab", r"수상|경진": "ai-contest"}},
    "Q9": None,
    "Q10": None,
    "D1": {"pages": ["syntheses/missing-evidence"], "rows": None, "what": "제출 증빙 보유 현황", "table": "## 분석"},
    "D2": {"pages": ["conflicts/perf-certificate-issue-date", "entities/certs/"], "exclude": ["entities/certs/credit-rating"],
           "rows": r"발급일|유효기간", "what": "증빙 발급일·유효기간"},
    "D3": {"pages": ["entities/people/"], "rows": None, "what": "투입 인력(이력서)", "per_page": True},
    "D4": None,
    "D5": None,
}
SIMILAR_DIRS = ("entities/projects/", "entities/bids/", "entities/curriculum/")
SIMILAR_SKIP = re.compile(r"^예시 공고")  # 위키에 정리된 시연 공고 자체는 회사 실적이 아님
MISSING_VALUES = re.compile(r"^(없음|기록 없음|적혀 있지 않음|-|—)$")


def wiki_dir() -> Path:
    v = os.environ.get("LLM_WIKI_DIR") or s01._read_env_file().get("LLM_WIKI_DIR")
    return Path(v).expanduser() if v else s01.PROJECT.parent / "ff" / "llm-wiki"


def _front(text: str) -> tuple[dict, str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    meta = {}
    for line in text[3:end].splitlines():
        m = re.match(r"^(\w+):\s*(.*)$", line.strip())
        if m:
            k, v = m.groups()
            if v.startswith("[") and v.endswith("]"):
                v = [x.strip() for x in v[1:-1].split(",") if x.strip()]
            meta[k] = v
    return meta, text[end + 4:]


def _clean(s: str) -> str:
    s = re.sub(r"\[\^\d+\]", "", s)
    s = re.sub(r"\[\[([^\]|]+)(\|([^\]]+))?\]\]", lambda m: m.group(3) or m.group(1).split("/")[-1], s)
    return re.sub(r"\s+", " ", s).strip()


def _summary(body: str) -> str:
    m = re.search(r"##\s*(개요|질문|요약)\s*\n+(.+?)(\n\n|\Z)", body, re.S)
    para = m.group(2) if m else next((p for p in body.split("\n\n") if p.strip() and not p.lstrip().startswith(("#", "|", "-"))), "")
    return _clean(para)[:160]


def _table(body: str, heading: str = "## 핵심 값") -> list[list[str]]:
    """heading 아래 첫 표의 데이터 행(머리글·구분선 제외)."""
    i = body.find(heading)
    if i < 0:
        return []
    rows, started = [], False
    for line in body[i + len(heading):].splitlines():
        if line.startswith("|"):
            started = True
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if not all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                rows.append(cells)
        elif started:
            break
        elif line.startswith("## "):
            break
    return rows[1:]  # 머리글 제외


def classify(value: str, status: str, fact_status: str | None) -> str:
    """값 하나 → 확인 / 확인 필요 / 자료 없음."""
    if fact_status == "확정":
        return "확인"
    v, st = _clean(value), _clean(status)
    if MISSING_VALUES.match(v) or v.startswith("없음"):
        return "자료 없음"
    if "⚠" in status or re.search(r"충돌|미확인|재확인|누락|의심", st):
        return "확인 필요"
    if re.search(r"없음|뿐", st):  # '2건뿐, 발급일 없음'처럼 일부만 있는 상태
        return "확인 필요"
    return "확인"


@lru_cache(maxsize=1)
def load_pages() -> tuple[dict, ...]:
    root = wiki_dir() / "wiki"
    if not root.exists():
        return ()
    pages = []
    for p in sorted(root.rglob("*.md")):
        meta, body = _front(p.read_text(encoding="utf-8"))
        if str(meta.get("deprecated", "")).lower() == "true":
            continue
        facts = meta.get("facts") or []
        pages.append({"path": p.relative_to(root).with_suffix("").as_posix(), "title": meta.get("title") or p.stem,
                      "type": meta.get("type", ""), "confidence": meta.get("confidence", ""),
                      "facts": facts if isinstance(facts, list) else [facts], "summary": _summary(body), "body": body})
    return tuple(pages)


def load_fact_status() -> dict[str, str]:
    if not FACTS_PATH.exists():
        return {}
    data = json.loads(FACTS_PATH.read_text(encoding="utf-8"))
    return {f["fact_id"]: f.get("fact_status") or f.get("status") for f in data.get("facts", []) if f.get("fact_id")}


def page_items(pg: dict, fstat: dict, row_re: str | None = None, heading: str = "## 핵심 값") -> list[dict]:
    """페이지 표의 값들(항목·값·상태·분류). row_re가 있으면 항목 이름이 맞는 행만."""
    items = []
    for cells in _table(pg["body"], heading):
        if len(cells) < 2:
            continue
        label, value = cells[0], cells[1]
        status = cells[2] if len(cells) > 2 else ""
        fid = (re.search(r"\{\{fact:([\w.]+)\}\}", label) or [None, None])[1]
        clean_label = _clean(re.sub(r"`?\{\{fact:[\w.]+\}\}`?", "", label))
        if row_re and not re.search(row_re, clean_label):
            continue
        if heading == "## 분석":  # 종합 페이지 표: 필요한 것 | 왜 | 폴더 상태
            value, status = cells[-1], cells[-1]
        cls = classify(value, status, fstat.get(fid) if fid else None)
        items.append({"label": clean_label[:40], "value": _clean(value)[:60], "status": _clean(status)[:40], "cls": cls,
                      **({"fact": fid, "fact_status": fstat.get(fid, "미등록")} if fid else {})})
    return items


def _count(items: list[dict]) -> dict:
    c = {"확인": 0, "확인 필요": 0, "자료 없음": 0}
    for it in items:
        c[it["cls"]] += 1
    return c


def judge(check: dict, pages=None, fstat=None) -> dict:
    """자격 항목 하나의 위키 보유 판정. check: {id, reason, basis …}"""
    pages = load_pages() if pages is None else pages
    fstat = load_fact_status() if fstat is None else fstat
    rule = RULES.get(check["id"])
    if rule is None:
        return {"level": "공고 조건", "pages": [], "note": "공고 쪽 조건이라 회사 정보와 대조하지 않습니다"}
    if not rule["pages"]:
        return {"level": "없음", "pages": [], "note": rule["note"]}
    hits = [pg for pg in pages if any(pg["path"].startswith(t) for t in rule["pages"]) and pg["path"] not in rule.get("exclude", [])]
    text = f"{check.get('reason', '')} {check.get('basis', '')} {check.get('name', '')}"
    for pat, slug in (rule.get("narrow") or {}).items():  # 공고가 특정 인증을 요구하면 그 페이지만
        if re.search(pat, text):
            hits = [pg for pg in hits if slug in pg["path"]] or hits
            break
    views = []
    for pg in hits:
        items = page_items(pg, fstat, rule.get("rows"), rule.get("table", "## 핵심 값"))
        if not items and pg["path"].startswith("conflicts/"):
            items = [{"label": pg["title"][:40], "value": "", "status": "충돌 페이지", "cls": "확인 필요"}]
        if items:
            views.append({"path": pg["path"], "title": pg["title"], "summary": pg["summary"], "items": items, "counts": _count(items)})
    total = _count([it for v in views for it in v["items"]])
    pending = sorted({it["fact"] for v in views for it in v["items"] if it.get("fact") and it["cls"] != "확인"})
    what = rule.get("what", "")
    if total["확인"]:
        level = "일부 있음" if total["자료 없음"] else "있음"
        if rule.get("per_page"):
            ok_pages = sum(1 for v in views if v["counts"]["확인"])
            note = f"{what}: 위키에서 확인된 {ok_pages}건(값 {total['확인']}개)"
        else:
            note = f"{what}: 확인된 값 {total['확인']}개"
        if total["확인 필요"]:
            note += f" · 충돌·미확인 {total['확인 필요']}개는 정합성 확인 앱에서 결정 필요"
        if total["자료 없음"]:
            note += f" · 자료 없음 {total['자료 없음']}개"
    elif total["확인 필요"] and total["확인 필요"] >= total["자료 없음"]:
        level, note = "확인 필요", f"{what}: 위키에 값이 있으나 충돌·미확인 {total['확인 필요']}개 — 정합성 확인 앱에서 결정해야 쓸 수 있습니다"
        if total["자료 없음"]:
            note += f" · 자료 없음 {total['자료 없음']}개"
    elif total["확인 필요"]:  # 대부분 미보유, 일부만 불완전하게 있음
        level, note = "없음", f"{what}: 자료 없음 {total['자료 없음']}개 · 일부만 있음 {total['확인 필요']}개 — 발급·수집이 필요합니다"
    else:
        level, note = "없음", f"{what}: 위키에 '없음'으로 적힌 자료 {total['자료 없음']}개 — 발급·수집이 필요합니다" if total["자료 없음"] else f"{what}: 위키에 관련 값이 없습니다"
    return {"level": level, "note": note, "pages": views, "counts": total, "pending_facts": pending}


# ---------------------------------------------------------------------------
# 유사 실적
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _vocab() -> tuple[str, ...]:
    kw = s01.load_keywords()
    words = set()
    for ln in kw["business_lines"]:
        words |= set(ln.get("signals", [])) | set(ln.get("topic", []))
    words |= set(kw["targets"]["words"]) | {"대학", "해커톤", "컨설팅", "플랫폼", "진단", "바우처", "공공", "신규 직원", "실무", "분석"}
    return tuple(sorted(words, key=len, reverse=True))


def _broad() -> set[str]:
    """혼자서는 유사하다고 보기 어려운 넓은 말: 교육 대상·기관 유형과 'AI'·'데이터' 같은 일반 주제어."""
    kw = s01.load_keywords()
    return set(kw["targets"]["words"]) | {"대학", "공공", "실무", "분석", "신규 직원", "AI", "인공지능", "데이터", "생성형"}


BROAD = _broad()


def _terms(text: str) -> set[str]:
    """사업 라인 단어 중 text에 나오는 것. 영문 약어(AI, IT, GPT 등)는 대소문자·단어 경계까지 맞아야 함."""
    text = text or ""
    t = re.sub(r"\s+", "", text)
    out = set()
    for w in _vocab():
        if re.fullmatch(r"[A-Za-z]+", w):
            if re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", text):
                out.add(w)
        elif re.sub(r"\s+", "", w) in t:
            out.add(w)
    return out


def similar(name: str, pages=None, limit: int = 3) -> list[dict]:
    pages = load_pages() if pages is None else pages
    q = _terms(name)
    if not q:
        return []
    scored = []
    for pg in pages:
        if not pg["path"].startswith(SIMILAR_DIRS) or SIMILAR_SKIP.match(pg["title"]):
            continue
        common = q & _terms(pg["title"] + " " + pg["summary"] + " " + pg["body"][:800])
        # 사업 내용을 가리키는 핵심어가 겹쳐야 함. 'AI'·'데이터' 같은 넓은 말이나 '대학'·'공공' 같은 대상만 겹치면 제외
        core = common - BROAD
        if core or len(common & {"AI", "인공지능", "데이터", "생성형"}) >= 2:
            scored.append((len(core) * 2 + len(common), pg, sorted(common)))
    scored.sort(key=lambda x: (-x[0], x[1]["path"]))
    return [{"path": pg["path"], "title": pg["title"], "summary": pg["summary"], "match": common} for _, pg, common in scored[:limit]]


def for_notice(name: str, checks: list[dict]) -> dict:
    """공고 하나의 위키 대조 결과: {available, checks: {Q1: 판정…}, counts, similar}."""
    pages, fstat = load_pages(), load_fact_status()
    if not pages:
        return {"available": False, "note": f"위키를 찾지 못했습니다({wiki_dir()})", "checks": {}, "counts": {}, "similar": []}
    res = {c["id"]: judge(c, pages, fstat) for c in checks}
    counts: dict[str, int] = {}
    for c in checks:
        if c.get("status") == "해당 없음":
            continue
        lv = res[c["id"]]["level"]
        counts[lv] = counts.get(lv, 0) + 1
    return {"available": True, "checks": res, "counts": counts, "similar": similar(name, pages)}
