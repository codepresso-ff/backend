"""STEP 03 · A04 RFP 분석 Agent

대표가 '참여'를 정한 공고의 제안요청서·공고문을 구조화합니다.
  1. 평가기준표(영역·항목·정량/정성·배점·세부 기준) + 배점 합계 검산
  2. 제안서 목차(발주처 제시)
  3. 과업 요구사항(ID, 맥락, 분류, 수치)
  4. 평가항목 ↔ 목차 ↔ 요구사항 매핑
  5. 제출 규격(분량·용지·글꼴·부수·전자파일·블라인드·발표), 일정
  6. 제출 체크리스트(STEP 04-2·06이 같은 것을 씀)
  7. 발주처 질의 목록(초안) — 해석이 갈리거나 문서끼리 다른 곳
  8. 담당자별 요청(04-1 교육기획 · 04-2 경영지원 · 04-3 사업운영)

원칙
- 정해진 규칙으로만 뽑습니다(생성형 AI 미사용). 모든 항목에 파일·줄 번호 근거를 붙입니다.
- 매핑은 단어 겹침으로 추정한 것이라 '추정'으로 표시하고, 약하면 '매핑 불확실'로 남깁니다.
- 질의는 문안만 만듭니다. 발주처에 보내는 일은 사업운영팀 매니저가 직접 합니다.

사용법
    python agent/step03_rfp_analyzer.py data/01_예시공고
    python agent/step03_rfp_analyzer.py --bid R26BK01852744
    (대표 결정: python agent/step02_qualification.py decide <공고번호> 참여 --by 이름  → 자동으로 이 Agent 실행)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import unicodedata
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step02_doc_converter as conv  # noqa: E402
import step02_qualification as q2  # noqa: E402

OUTPUT_DIR = conv.DATA_DIR / "output"
Doc, Evidence = q2.Doc, q2.Evidence

ROMAN = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"
NUM_ONLY = re.compile(r"^\d+(\.\d+)?$")
TOC_LINE = re.compile(r"(\t\s*\d+\s*$)|(·{3,}|…{2,}|\.{4,})\s*\d+\s*$")
UNIT_NUM = re.compile(r"\d[\d,\.]*\s*(?:개사|개 기업|개기업|회|명|시간|건|%|개월|주|일간|부|개|차시|과정)\s*(?:이상|이내|이하|내외|미만)?")


# ---------------------------------------------------------------------------
# 표 읽기
# ---------------------------------------------------------------------------


@dataclass
class Table:
    doc: Doc
    rows: list  # [(줄번호, [셀...])]


def _cells(line: str) -> list[str]:
    parts = re.split(r"(?<!\\)\|", line.strip())[1:-1]
    return [p.replace("\\|", "|").replace("<br>", "\n").strip() for p in parts]


def tables(doc: Doc) -> list[Table]:
    out, cur = [], []
    for i, ln in enumerate(doc.lines):
        if ln.startswith("|"):
            if re.match(r"^\|(\s*-+\s*\|)+\s*$", ln):
                continue
            cur.append((i + 1, _cells(ln)))
        elif cur:
            out.append(Table(doc, cur))
            cur = []
    if cur:
        out.append(Table(doc, cur))
    return out


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\n", " ")).strip()


# ---------------------------------------------------------------------------
# 1. 평가기준표
# ---------------------------------------------------------------------------


@dataclass
class EvalItem:
    id: str
    path: list[str]
    name: str
    kind: str          # 정량 / 정성 / -
    score: float | None
    area_score: float | None
    shared: bool       # 영역 배점을 여러 세부기준이 함께 씀(세부 배분 미공개)
    details: list[str]
    evidence: Evidence


def _is_eval_table(t: Table) -> bool:
    head = " ".join(" ".join(c) for _, c in t.rows[:3])
    return bool(re.search(r"배\s*점|점\s*수", head)) and sum(1 for _, c in t.rows if any(NUM_ONLY.match(x) for x in c)) >= 2


def parse_eval(t: Table) -> tuple[list[EvalItem], float | None, list[str]]:
    rows = t.rows
    hdr = []
    for ln, c in rows[:3]:
        if any(NUM_ONLY.match(x) for x in c):
            break
        hdr.append(c)
    data = rows[len(hdr):]
    ncol = max(len(c) for _, c in rows)

    def col_for(rx):
        for h in reversed(hdr):
            for j, x in enumerate(h):
                if re.search(rx, x):
                    return j
        return None

    detail = col_for(r"평가\s*요소|세부\s*평가|평가\s*내용|세부\s*내용|심사\s*항목|평가\s*지표")
    if detail is None:
        detail = col_for(r"평가\s*항목|항목")
    if detail is None:  # 머리글이 없으면 글이 가장 긴 열
        avg = [sum(len(c[j]) for _, c in data if j < len(c)) for j in range(ncol)]
        detail = max(range(ncol), key=lambda j: avg[j])
    score_col = None
    for h in hdr:
        for j, x in enumerate(h):
            if j > detail and re.search(r"배\s*점|점\s*수", x) and score_col is None:
                score_col = j

    items, total, notes, groups = [], None, [], []
    for ln, c in data:
        c = c + [""] * (ncol - len(c))
        head2 = " ".join(c[:2])
        nums = [x for x in (c[score_col:] if score_col is not None else c[detail + 1:]) if NUM_ONLY.match(x)]
        score = float(nums[0]) if nums else None
        c0 = _clean(c[0])
        if re.match(r"^(총\s*계|합\s*계|총\s*점|총\s*합|계)(\s|\(|$)", c0) or re.search(r"^(총\s*계|합\s*계)", head2.strip()):
            if re.search(r"총|합", head2) and score is not None:
                total = score
            continue
        if re.search(r"(합\s*계|소\s*계)$", c0):
            continue  # '기술평가 합계'처럼 영역 소계 줄
        if all(_clean(x) in ("", "계", "소계") for x in c[1:detail + 1]) and re.search(r"계", " ".join(c[1:detail + 1])):
            continue  # '기술평가 | 계 | 계 | 계 | 80' 같은 소계 줄
        hier = tuple(_clean(x) for x in c[:detail])
        extra = " ".join(_clean(x) for x in c[detail + 1:(score_col if score_col is not None else ncol)] if x and not NUM_ONLY.match(x))
        det = c[detail]
        # 같은 영역·같은 배점이 이어질 때: 채점 구간 줄('10건 이상 : 5점')이면 앞 항목에 합치고,
        # 서로 다른 세부기준(도로교통공단 '교육과정' 아래 10점짜리 3개)이면 별도 항목으로 셉니다.
        rubric = bool(re.search(r"(이상|미만|이하|초과)\s*[:：]?\s*$|[:：]\s*$", _clean(det))
                      or re.search(r"\d+(\.\d+)?\s*점", extra))
        if groups and groups[-1]["hier"] == hier and groups[-1]["score"] == score and rubric:
            g = groups[-1]
        else:
            g = {"hier": hier, "score": score, "details": [], "line": ln}
            groups.append(g)
        for part in re.split(r"\n|⋄", det):
            part = _clean(part)
            if part:
                g["details"].append(part + (f" {extra}" if extra and part.endswith(":") else ""))
        if extra and not det.strip().endswith(":"):
            g["details"].append(extra)

    for k, g in enumerate(groups, 1):
        path = []
        for x in g["hier"]:
            if x and (not path or path[-1] != x):
                path.append(x)
        if not path and not g["details"]:
            continue
        text = " ".join(path + g["details"])
        flat = re.sub(r"\s", "", text)
        kind = "정성" if re.search(r"정성|비계량", flat) else "정량" if re.search(r"정량|계량", flat) else "-"
        area = next((float(m.group(1)) for p in path for m in [re.search(r"\((\d+)\s*점\)", p)] if m), None)
        name = path[-1] if path else (g["details"][0] if g["details"] else "")
        name = re.sub(r"\s*\((정량|정성)\s*평가\)", "", name)
        items.append(EvalItem(f"E{k:02d}", path, name, kind, g["score"], area, False,
                              list(dict.fromkeys(g["details"])), Evidence(t.doc.name, g["line"], text[:200], t.doc.md)))
    names = Counter(it.name for it in items)
    for it in items:  # 같은 이름이 여러 개면('교육 과정 (30)' ×3) 첫 세부 기준을 붙여 구분
        if names[it.name] > 1 and it.details:
            it.name = f"{re.sub(r'\s*\(\d+(점)?\)$', '', it.name)}: {it.details[0].lstrip('- ')}"[:60]
    # 영역 배점 공유: 같은 영역 안 여러 세부기준이 영역 점수(예: 25점)를 똑같이 표시하면 세부 배분이 공개되지 않은 것
    by_area = Counter((it.area_score, tuple(it.path[:-1])) for it in items if it.area_score and it.score == it.area_score)
    for it in items:
        if it.area_score and it.score == it.area_score and by_area[(it.area_score, tuple(it.path[:-1]))] > 1:
            it.shared = True
    seen_shared, computed = set(), 0.0
    for it in items:
        if it.score is None:
            continue
        if it.shared:
            key = (it.area_score, tuple(it.path[:-1]))
            if key in seen_shared:
                continue
            seen_shared.add(key)
        computed += it.score
    if total is not None and abs(computed - total) > 0.01:
        notes.append(f"항목 배점 합계 {computed:g}점이 표의 총계 {total:g}점과 다릅니다(표 해석 오류이거나 공고 오류). 원문 확인 필요")
    elif total is None:
        notes.append(f"표에 총계가 없어 검산하지 못했습니다(항목 합계 {computed:g}점)")
    return items, total, notes


def find_eval(docs: list[Doc]) -> tuple[list[EvalItem], float | None, list[str]]:
    cands = [t for d in docs for t in tables(d) if _is_eval_table(t)]
    if not cands:
        return [], None, ["평가기준표(배점 표)를 찾지 못했습니다"]
    best = max(cands, key=lambda t: (bool(re.search(r"총|합", " ".join(" ".join(c) for _, c in t.rows))), len(t.rows)))
    return parse_eval(best)


# ---------------------------------------------------------------------------
# 2. 제안서 목차
# ---------------------------------------------------------------------------


@dataclass
class TocEntry:
    id: str
    level: int
    title: str
    guide: list[str]
    parent: str
    evidence: Evidence
    ctx: list = field(default_factory=list)  # 같은 칸에 묶인 작성 지침(매핑 단서로만 씀)


def _toc_level(title: str) -> int:
    return 1 if re.match(rf"^[{ROMAN}]+\.", title) else 3 if re.match(r"^[가-하]\.", title) else 2


def find_toc(docs: list[Doc]) -> list[TocEntry]:
    """발주처 목차. ① '작성 항목 | 작성 방법(지침)' 표(한 칸에 여러 목차가 <br>로 들어간 경우 포함) ② '<제안서 목차>' 아래 글 목록."""
    for d in docs:
        for t in tables(d):
            h = t.rows[0][1] if t.rows else []
            if len(h) >= 2 and re.search(r"작\s*성\s*항\s*목|목\s*차|구\s*성\s*항\s*목|제안\s*항목", _clean(h[0])) \
                    and re.search(r"작\s*성\s*방\s*법|작\s*성\s*내\s*용|지\s*침|주요\s*내용|내\s*용|세부", _clean(h[1])):
                out, parents, prev = [], {}, None
                for ln, c in t.rows[1:]:
                    cell0 = c[0] if c else ""
                    if not _clean(cell0) or (prev and prev == (cell0, c[1] if len(c) > 1 else "")):
                        continue
                    prev = (cell0, c[1] if len(c) > 1 else "")
                    guide = [_clean(x).lstrip("ㆍ·-• ") for x in (c[1] if len(c) > 1 else "").split("\n") if _clean(x)]
                    # 한 칸에 'Ⅰ. 제안개요\n1. 개요\n2. …'처럼 여러 목차가 있으면 나눔(작성 지침은 맨 위 항목에 붙임)
                    titles = [_clean(x) for x in cell0.split("\n") if _clean(x)]
                    merged = []
                    for x in titles:  # '3. 주요 사업영역 및' + '관련사업 실적'처럼 줄바꿈으로 끊긴 제목을 이어 붙임
                        if merged and not re.match(rf"^([{ROMAN}]+|\d+|[가-하])\.", x):
                            merged[-1] += " " + x
                        else:
                            merged.append(x)
                    for k, title in enumerate(merged):
                        lvl = _toc_level(title)
                        parents[lvl] = title
                        parent = parents.get(lvl - 1, "") if lvl > 1 else ""
                        out.append(TocEntry(f"T{len(out) + 1:02d}", lvl, title, guide if k == 0 else [], parent,
                                            Evidence(d.name, ln, title, d.md), guide if k > 0 else []))
                if out:
                    return out
    for d in docs:  # 글로 적힌 목차: '<제안서 목차>' 다음 줄들
        for i, ln in enumerate(d.lines):
            if not re.match(r"^\s*[<〈【\[]?\s*제안서\s*(목차|구성)\s*[>〉】\]]?\s*$", ln.strip()):
                continue
            out, parents, miss = [], {}, 0
            for j in range(i + 1, min(i + 80, len(d.lines))):
                s = d.lines[j].strip()
                if not s:
                    continue
                if re.match(r"^[<〈【※]", s) or TOC_LINE.search(s):
                    break
                if re.match(rf"^([{ROMAN}]+|\d+|[가-하])\.\s*\S", s):
                    lvl = _toc_level(s)
                    parents[lvl] = s
                    out.append(TocEntry(f"T{len(out) + 1:02d}", lvl, _clean(s), [], parents.get(lvl - 1, "") if lvl > 1 else "",
                                        Evidence(d.name, j + 1, s, d.md)))
                    miss = 0
                elif s.startswith("-") and out:
                    out[-1].guide.append(_clean(s.lstrip("- ")))
                else:
                    miss += 1
                    if miss > 2:
                        break
            if len(out) >= 3:
                return out
    return []


# ---------------------------------------------------------------------------
# 3. 과업 요구사항
# ---------------------------------------------------------------------------

START = re.compile(r"과업|제안\s*요청\s*(내용|사항)|요구\s*사항|세부\s*과업|운영\s*요구")
BACKGROUND = re.compile(r"배경|필요성|추진\s*목적|사업\s*목적|기대\s*효과")
STOP = re.compile(r"제안서\s*(작성|구성|평가|목차|제출)|작성\s*방법|사업자\s*선정|입찰\s*참가|참가\s*자격|평가\s*(기준|방법)|낙찰|^붙임")
CATS = [("교육", r"교육|강사|교안|커리큘럼|과정|강의|실습|수강|이수|수료|연수"),
        ("진단·평가", r"진단|역량평가|측정|분석|조사"),
        ("운영", r"운영|모집|관리|출결|안전|섭외|세팅"),
        ("보고·협의", r"보고|협의|승인|검수|착수"),
        ("산출물", r"산출물|결과물|보고서|제출|DB|자료|원본|파일"),
        ("인력", r"인력|PM|책임자|투입|전문가|강사진"),
        ("보안·개인정보", r"보안|개인정보|비밀"),
        ("성과", r"성과|만족도|지표|목표|이수율")]


@dataclass
class Req:
    id: str
    context: str
    text: str
    categories: list[str]
    numbers: list[str]
    evidence: Evidence
    toc: str = ""
    toc_score: float = 0.0


def _heading(line: str) -> tuple[int, str] | None:
    m = re.match(rf"^\|\s*([{ROMAN}]+|\d+)\s*\|\s*\|?\s*([^|]+?)\s*\|\s*$", line)
    if m:
        return (0 if m.group(1)[0] in ROMAN else 1), _clean(m.group(2))
    m = re.match(rf"^([{ROMAN}]+)\.\s*(.{{1,40}})$", line)
    if m:
        return 0, _clean(m.group(2))
    m = re.match(r"^(\d+)\.\s*(.{1,40})$", line)
    if m and not re.search(r"[다함음됨임]\.?$", line):
        return 2, _clean(m.group(2))
    m = re.match(r"^([가-하])\.\s*(.{1,40})$", line)
    if m and not re.search(r"[다함음됨임]\.?$", line) and not re.match(r"^\(.+?\)\s*\S", m.group(2)):
        return 3, _clean(m.group(2))  # '다. (운영 기간) 계약일부터 2개월'처럼 '(항목) 내용' 꼴은 제목이 아니라 내용
    m = re.match(r"^[■□◆◇▶]\s*(.{1,50})$", line)
    if m:
        return 4, _clean(m.group(1))
    return None


def _rfp_docs(docs: list[Doc]) -> list[Doc]:
    r = [d for d in docs if re.search(r"제안\s*요청|과업\s*(지시|내용)|RFP|규격서", d.name, re.I)]
    return r or docs


def find_requirements(docs: list[Doc]) -> list[Req]:
    reqs, seen = [], set()
    for d in _rfp_docs(docs):
        on, ctx = False, {}
        for i, raw in enumerate(d.lines):
            ln = raw.strip()
            if not ln or ln.startswith(("source:", "sha256:", "---", "<!--")) or TOC_LINE.search(ln):
                continue
            h = _heading(ln)
            if h:
                lvl, title = h
                if on and STOP.search(title) and lvl <= 2:
                    on = False
                if not on and START.search(title) and not STOP.search(title):
                    on = True
                ctx = {k: v for k, v in ctx.items() if k < lvl}
                ctx[lvl] = title
                continue
            if not on:
                continue
            context = " > ".join(ctx[k] for k in sorted(ctx))
            if BACKGROUND.search(context) or BACKGROUND.search(ln[:20]):
                continue  # 배경·필요성·목적·기대효과는 요구사항이 아님
            texts = []
            if ln.startswith("|"):
                c = _cells(ln)
                if len(c) >= 2 and not all(len(_clean(x)) <= 8 for x in c):
                    label = _clean(c[0]) if len(_clean(c[0])) <= 20 else ""
                    for cell in (c[1:] if label else c):
                        texts += [(_clean(x), label) for x in cell.split("\n")]
            else:
                texts = [(ln, "")]
            for text, label in texts:
                text = re.sub(r"^[-ㆍ·•○◦▪]\s*", "", text).strip()
                if len(text) < 12 or not re.search(r"[가-힣]{2}", text) or text in seen:
                    continue
                seen.add(text)
                cats = [n for n, rx in CATS if re.search(rx, text)] or ["기타"]
                reqs.append(Req(f"R{len(reqs) + 1:03d}", context + (f" > {label}" if label else ""), text, cats,
                                list(dict.fromkeys(m.group(0).strip() for m in UNIT_NUM.finditer(text))),
                                Evidence(d.name, i + 1, text, d.md)))
    return reqs


# ---------------------------------------------------------------------------
# ③-2. 발주처 담당자·연락처, 질의 방법·마감
#   나라장터 API의 '공고기관 담당자'는 공고를 올린 사람이라, 실제 문의·질의 상대는 공고문·제안요청서의 문의처에서 뽑습니다.
# ---------------------------------------------------------------------------

PHONE = re.compile(r"(?<![\d\-])(0\d{1,2})[\-\.\)\s]{1,2}(\d{3,4})[\-\.\s](\d{4})(?!\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
CONTACT_HINT = re.compile(r"문의|담당|연락|관련|질의|Tel|TEL|☎|수요기관|이메일|E-?mail|전자우편")
CONTACT_SKIP = re.compile(r"신고|비리|콜센터|조달신문고|공익")
ORG_SUFFIX = re.compile(r"(팀|센터|단|과|실|부|처|원|청|교|소|국|본부|캠퍼스|공단|재단|협회|기관|대학|학교|시|도|군|구)$")
TITLES = re.compile(r"^(책임연구원|선임연구원|연구원|주무관|사무관|팀장|과장|대리|주임|차장|부장|실장|센터장|담당|담당자|선생님|교수|매니저|행정원|직원)$")
NAME_STOP = set("문의 관련 연락처 연락 이메일 담당자 담당 계약 제안서 제안 사업 입찰 사항 바람 본건 수요기관 전화 기타 일반 등록 절차 이용안내 "
                "질의 서면 내용 과업 기술 계약관련 제안관련 사업관련 입찰관련 문의처 유선 공고 공고문 제안요청서".split())


@dataclass
class Contact:
    id: str
    purpose: str      # 사업·제안 / 계약·입찰 / 질의 접수 / 문의
    label: str        # 공고 원문의 구분(예: '제안서 관련', '계약담당자')
    org: str
    name: str
    title: str
    phone: str
    email: str
    evidence: list = field(default_factory=list)


def _purpose(text: str) -> str:
    if re.search(r"질의|서면|전자우편", text) and not re.search(r"담당|관련\s*[:：]", text):
        return "질의 접수"
    if re.search(r"계약|입찰|조달청|개찰", text):
        return "계약·입찰"
    if re.search(r"사업|제안|과업|수요기관|내용|기술", text):
        return "사업·제안"
    return "문의"


def _parse_contact(raw: str) -> dict | None:
    line = raw.strip()
    if line.startswith("|"):  # 표 줄: 첫 칸이 구분, 나머지를 이어 붙임
        cells = [_clean(c) for c in _cells(line) if _clean(c)]
        if len(cells) < 2:
            return None
        label, rest = cells[0].lstrip("○•·- "), ", ".join(cells[1:])
    else:
        line = re.sub(r"^[\-\*\s·•○※]*(?:[가-하\d]+[\.\)]\s*)?", "", line)
        m = re.match(r"^([^:：]{2,40}?)\s*[:：]\s*(.+)$", line)
        label, rest = (m.group(1), m.group(2)) if m else ("", line)
    phones = []
    for m in PHONE.finditer(rest):
        if not re.search(r"(FAX|팩스|Fax)\s*[:：]?\s*$", rest[max(0, m.start() - 8):m.start()]):
            phones.append(f"{m.group(1)}-{m.group(2)}-{m.group(3)}")
    emails = EMAIL.findall(rest)
    if not phones and not emails:
        return None
    body = EMAIL.sub(" ", PHONE.sub(" ", rest))
    body = re.sub(r"☎|Tel\.?|TEL\.?|E-?mail|FAX[^,)]*|팩스[^,)]*|[()（）\[\]:：/]", " ", body)
    toks_ = [t for t in re.split(r"[\s,·]+", body) if t]
    name, title = "", ""
    for k, t in enumerate(toks_):  # 직함이 뒤따르는 2~4자 한글을 먼저 이름으로
        if re.fullmatch(r"[가-힣]{2,4}", t) and k + 1 < len(toks_) and TITLES.match(toks_[k + 1]) and t not in NAME_STOP:
            name, title = t, toks_[k + 1]
    if not name:
        cands = [t for t in toks_ if re.fullmatch(r"[가-힣]{2,4}", t) and not ORG_SUFFIX.search(t)
                 and t not in NAME_STOP and not TITLES.match(t) and not re.search(r"(은|는|을|를|의|로|에)$", t)]
        name = cands[-1] if cands else ""
    org_toks = [t for t in toks_ if t not in (name, title) and not TITLES.match(t) and t not in NAME_STOP]
    start = next((k for k, t in enumerate(org_toks) if re.search(r"대학교|대학|공단|재단|청|협회|진흥원|센터|사업단|협력단|본부|처$|팀$|과$", t)), 0)
    org = " ".join(org_toks[start:])
    org = re.sub(r"(로|으로)?\s*문의\S*$", "", org).strip(" ,.")[:50]
    return {"label": _clean(label), "org": org, "name": name, "title": title, "phones": phones, "emails": emails}


def find_contacts(docs: list[Doc]) -> list[Contact]:
    found: list[Contact] = []
    for d in docs:
        if re.search(r"서식|양식", d.name):
            continue  # 제출서식의 빈칸(전화번호 칸 등)은 연락처가 아님
        pend = None  # '담당자 연락처' 다음 줄의 '담당자 이메일'처럼 나뉜 경우를 합침
        for i, raw_ln in enumerate(d.lines):
            if raw_ln.startswith(("source:", "sha256:")) or not CONTACT_HINT.search(raw_ln):
                continue
            ln = raw_ln
            sk = CONTACT_SKIP.search(ln)
            if sk:  # '…콜센터로 문의하여 주시고, 본건의 제안서 관련 사항은 …(담당자: 정유선 ☎ …)' → 콜센터 뒤 절만 씀
                tail = re.split(r",|시고\s|하고\s", ln[sk.end():], maxsplit=1)
                ln = tail[1] if len(tail) > 1 else ""
                if not (PHONE.search(ln) or EMAIL.search(ln)) or not re.search(r"담당|관련", ln):
                    continue
            p = _parse_contact(ln)
            if not p or re.search(r"FAX|팩스", p["label"], re.I):
                continue
            ev = Evidence(d.name, i + 1, raw_ln.strip(), d.md)
            purpose = _purpose(p["label"] + " " + ln)
            if purpose == "질의 접수" and not p["label"]:
                p["org"], p["name"], p["title"] = "", "", ""  # 질의 접수 메일만 적힌 문장: 소속·이름 없음
            if not p["org"]:  # 바로 위 '문의처: ○○대학교 ○○센터' 줄에서 소속을 가져옴
                for j in range(i - 1, max(i - 4, 0), -1):
                    m = re.search(r"문의처\s*[:：]\s*(.+)$", d.lines[j])
                    if m:
                        p["org"] = _clean(m.group(1))[:50]
                        break
            if pend is not None and not p["phones"] and p["emails"] and not pend.email and i - pend.evidence[-1].line <= 3 \
                    and re.search(r"이메일|E-?mail|메일", p["label"], re.I):  # '담당자 이메일 :' 줄만 앞 연락처에 합침
                pend.email = p["emails"][0]
                pend.evidence.append(ev)
                continue
            for k in range(max(len(p["phones"]), 1)):
                phone = p["phones"][k] if k < len(p["phones"]) else ""
                email = p["emails"][k] if k < len(p["emails"]) else (p["emails"][0] if p["emails"] and len(p["phones"]) <= 1 else "")
                same = next((c for c in found if (phone and c.phone == phone) or (email and c.email == email)), None)
                if same:  # 같은 사람이 여러 문서·줄에 나오면 하나로 합치고 빈 정보를 채움
                    same.email = same.email or email
                    same.phone = same.phone or phone
                    same.name = same.name or p["name"]
                    same.title = same.title or p["title"]
                    same.org = same.org if len(same.org) >= len(p["org"]) else p["org"]
                    if same.purpose in ("문의", "질의 접수") and purpose not in ("문의", "질의 접수"):
                        same.purpose, same.label = purpose, p["label"]
                    if p["label"] and (not same.label or re.fullmatch(r"(담당자?\s*)?(연락처|이메일)", same.label)):
                        same.label = p["label"]  # '담당자 연락처'보다 '제안서 관련'처럼 구체적인 구분을 남김
                    same.evidence.append(ev)
                    pend = same
                    continue
                c = Contact(f"C{len(found) + 1:02d}", purpose, p["label"], p["org"], p["name"], p["title"],
                            phone, email, [ev])
                found.append(c)
                pend = c
    return found


def find_inquiry_rules(docs: list[Doc]) -> list[dict]:
    """질의 방법·마감(예: '12. 4.(금) 18:00까지 전자우편으로 서면 질의')."""
    out, seen = [], set()
    for e in q2.find(docs, r"(질의|질문|문의)"):
        qx = e.quote
        if TOC_LINE.search(qx) or CONTACT_SKIP.search(qx):
            continue
        if not (re.search(r"질의|질문", qx) and re.search(r"서면|메일|E-?mail|이메일|전자우편|유선|전화|구두|나라장터|공문", qx)) \
                and not (re.search(r"문의", qx) and re.search(r"서면|메일|E-?mail|전자우편", qx)):
            continue
        if re.search(r"질의\s*응답|발표", qx) and not re.search(r"서면|메일|전자우편", qx):
            continue
        if qx.startswith("|") and not re.search(r"질의[^|]{0,40}(메일|서면|전자우편)|(메일|서면|전자우편)[^|]{0,40}질의", qx):
            continue  # 표 줄은 질의 방법이 분명할 때만
        key =re.sub(r"^[\W\d가-하]{0,4}[\.\)]\s*|^○\s*", "", e.short(80))[:50]
        if key in seen:
            continue
        seen.add(key)
        d = q2.parse_date(e.quote)
        t = re.search(r"(\d{1,2}:\d{2})", e.quote)
        out.append({"rule": e.short(160), "deadline": (d.isoformat() + (f" {t.group(1)}" if t else "")) if d else "",
                    "emails": EMAIL.findall(e.quote), "evidence": asdict(e)})
    return out[:5]


# ---------------------------------------------------------------------------
# 4. 매핑 (단어 겹침, idf 가중)
# ---------------------------------------------------------------------------

STOPWORDS = set("제시 방안 계획 수립 적절성 우수성 구체성 타당성 적정성 여부 위한 관련 사업 본 용역 제안 내용 방법 제안서 대한 따른 통한 "
                "필요 사항 기준 평가 항목 세부 수행 능력 부문 분야 및 등 의 작성 운영방안 내 해당 추진 계획서".split())
SUFFIX = ("에서", "으로", "에게", "하는", "하여", "적인", "의", "을", "를", "이", "가", "은", "는", "에", "과", "와", "로", "한", "할", "적", "화")


def toks(text: str) -> set[str]:
    text = re.sub(r"과업\s*(\d)", r"과업\1", text or "")
    out = set()
    for w in re.findall(r"[가-힣A-Za-z0-9]+", text):
        for s in SUFFIX:
            if w.endswith(s) and len(w) - len(s) >= 2:
                w = w[: -len(s)]
                break
        if len(w) >= 2 and w not in STOPWORDS and not w.isdigit():
            out.add(w.lower())
            if len(w) >= 4 and re.fullmatch(r"[가-힣]+", w):  # 복합어 '전문인력' → '전문', '인력'도 비교
                out |= {p for p in (w[:2], w[-2:]) if p not in STOPWORDS}
    return out


def map_all(evals: list[EvalItem], toc: list[TocEntry], reqs: list[Req]) -> dict:
    units = [toks(" ".join(e.path + e.details)) for e in evals] + [toks(t.title + " " + " ".join(t.guide)) for t in toc] \
        + [toks(r.context + " " + r.text) for r in reqs]
    df = Counter(w for u in units for w in u)
    n = max(len(units), 1)
    idf = {w: math.log(1 + n / c) for w, c in df.items()}
    # 목차 단서: 상위 제목 + 제목 + 작성 지침(A). 같은 칸에 묶인 지침(C)은 약한 단서(0.3배)로만 씀
    tt = [(t, toks(t.parent + " " + t.title + " " + " ".join(t.guide)), toks(" ".join(t.ctx))) for t in toc]
    targets = [x for x in tt if x[0].level >= 2] or tt

    def best(tk: set[str]):
        # 점수 = 겹치는 단어 수 ÷ log2(2+목차 단어 수) + 희귀도(동점 가르기). 설명이 긴 목차가 단어 수만으로 이기지 않게,
        # 희귀한 단어 하나가 여러 공통 단어를 이기지 않게. 겹치는 단어가 2개 미만이면 매핑하지 않음.
        scored = []
        for t, ttk, ctk in targets:
            ov, ovc = tk & ttk, (tk & ctk) - ttk
            if ov and len(ov) + len(ovc) >= 2:
                scored.append(((len(ov) + 0.3 * len(ovc)) / math.log2(2 + len(ttk)) + 0.01 * sum(idf[w] for w in ov), len(ov), t))
        scored.sort(key=lambda x: -x[0])
        return (round(scored[0][0], 2), scored[0][2]) if scored else (0.0, None)

    eval_map = {}
    for e in evals:
        s, t = best(toks(" ".join(e.path + e.details)))
        eval_map[e.id] = (t.id if t else "", s)
    for r in reqs:
        s, t = best(toks(r.context + " " + r.text))
        r.toc, r.toc_score = (t.id if t else ""), s
    return eval_map


# ---------------------------------------------------------------------------
# 5. 제출 규격·일정
# ---------------------------------------------------------------------------

SPECS = [  # ⑦ 제출 규격(앞 4개가 핵심: 페이지 수·글자 크기·용량·블라인드) + ② 제출 형식·부수·방식
    ("페이지 수", r"\d+\s*(페이지|쪽|매|page)\s*(이내|이하|내외)|분량\s*(에\s*)?(제한|제약)\s*(없|이\s*없)|분량"),
    ("글자 크기", r"글\s*자\s*크기|글꼴|폰트|\d+\s*(pt|포인트)|자간|줄\s*간격"),
    ("용량", r"\d+\s*MB|용량"),
    ("블라인드", r"블라인드|업체명[^.]{0,20}(표기|기재|노출|표시)|회사명[^.]{0,20}(표기|기재|노출|표시)|익명"),
    ("용지·인쇄", r"A4|단면|양면|컬러|흑백|바인더|제본|철하"),
    ("부수", r"제안서[^.]{0,20}\d+\s*부|\d+\s*부\s*\(|사본\s*\d+\s*부"),
    ("파일 형식", r"USB|PDF|전자\s*파일|파일\s*형식|HWP\s*파일"),
    ("제출 방법", r"전자\s*제출|방문\s*제출|우편|나라장터를\s*통한|직접\s*방문|온라인\s*제출"),
    ("발표", r"발표[^.]{0,30}\d+\s*분|PT[^.]{0,30}\d+\s*분|질의\s*응답[^.]{0,20}\d+\s*분|발표자"),
    ("언어·표현", r"한글\s*작성|모호한\s*표현|영문[^.]{0,20}풀어"),
]
CORE_SPECS = ("페이지 수", "글자 크기", "용량", "블라인드")


def find_specs(docs: list[Doc]) -> dict[str, list[Evidence]]:
    out = {}
    for name, rx in SPECS:
        hits = [e for e in q2.find(docs, rx) if not e.quote.startswith(("source:", "sha256:")) and not TOC_LINE.search(e.quote)]
        uniq, seen = [], set()
        for e in hits:
            k = e.short(80)
            if k not in seen:
                seen.add(k)
                uniq.append(e)
        if uniq:
            out[name] = uniq[:4]
    return out


def find_schedule(docs: list[Doc]) -> list[dict]:
    rows, seen = [], set()
    for d in docs:
        for t in tables(d):
            for ln, c in t.rows:
                if len(c) >= 2 and q2.parse_date(" ".join(c[1:])) and len(_clean(c[0])) <= 40:
                    key = (_clean(c[0]), _clean(c[1]))
                    if key not in seen:
                        seen.add(key)
                        rows.append({"구분": _clean(c[0]), "일시": _clean(c[1]), "evidence": asdict(Evidence(d.name, ln, " | ".join(c), d.md))})
    return rows


# ---------------------------------------------------------------------------
# 6~8. 질의·체크리스트·담당자 요청
# ---------------------------------------------------------------------------

AMBIG = re.compile(r"협의하여\s*(결정|확정|정함)|협의\s*후\s*(결정|확정)|필요\s*시|추후\s*(결정|안내|통보)|별도\s*(협의|정함)|적정\s*수준")
BOILERPLATE = re.compile(r"명시되지\s*않은|해석이\s*애매|이의를?\s*제기|본교의\s*해석")


def find_questions(docs, evals, total, eval_notes, toc, eval_map, reqs, specs, name) -> list[dict]:
    qs = []

    def add(prio, kind, why, ev, text):
        qs.append({"id": f"Q{len(qs) + 1:02d}", "priority": prio, "type": kind, "why": why,
                   "evidence": [asdict(e) for e in ev], "draft": text})

    # 배점 합계 불일치 · 영역 배점 세부 배분 미공개
    for note in eval_notes:
        if "다릅니다" in note:
            add("높음", "배점 합계 불일치", note, [], f"「{name}」 제안서 평가기준표의 항목별 배점 합계와 총점이 일치하지 않는 것으로 보입니다. 항목별 정확한 배점을 확인 부탁드립니다.")
    shared = {}
    for e in evals:
        if e.shared:
            shared.setdefault((e.area_score, " > ".join(e.path[:-1])), []).append(e)
    for (area, path), es in shared.items():
        add("보통", "세부 배점 미공개", f"'{path}' {area:g}점을 세부기준 {len(es)}개가 함께 쓰고 있어 기준별 배점을 알 수 없음",
            [es[0].evidence], f"「{name}」 평가기준표의 '{path}'({area:g}점)에 대해 세부기준({', '.join(x.name for x in es)})별 배점이 정해져 있는지, "
                               "있다면 배점을 알려 주시기 바랍니다.")
    # 문서 사이 금액·기간 불일치
    amounts = {}
    for e in q2.find(docs, r"(사업\s*금액|사업\s*예산|추정\s*가격|기초\s*금액|배정\s*예산)\s*[:：]"):
        m = re.search(r"(\d{1,3}(?:,\d{3})+|\d{6,})\s*원", e.quote)
        if m:
            amounts.setdefault(int(m.group(1).replace(",", "")), []).append(e)
    if len(amounts) > 1:
        add("높음", "문서 간 금액 불일치", "문서마다 사업금액이 다르게 적혀 있음: " + ", ".join(f"{k:,}원" for k in amounts),
            [v[0] for v in amounts.values()], f"「{name}」 공고문과 제안요청서의 사업금액이 서로 다르게 기재되어 있습니다({', '.join(f'{k:,}원' for k in amounts)}). 기준이 되는 금액을 확인 부탁드립니다.")
    # 분량·글꼴 미지정
    if "페이지 수" not in specs:
        add("보통", "분량 미지정", "제안서 분량(쪽수) 제한을 찾지 못함", [], f"「{name}」 제안서 분량(쪽수) 제한이 있는지 확인 부탁드립니다.")
    if "글자 크기" not in specs:
        add("낮음", "글꼴 미지정", "글꼴·글자 크기 지정을 찾지 못함", [], f"「{name}」 제안서의 글꼴·글자 크기 등 작성 서식 기준이 있는지 확인 부탁드립니다.")
    # 목차에 대응하지 않는 평가항목
    if toc:
        for e in evals:
            if e.kind == "정량" or re.search(r"가격", " ".join(e.path + [e.name])):
                continue  # 정량평가(증빙으로 채점)·가격평가는 제안서 본문 목차와 무관
            if not eval_map.get(e.id, ("", 0))[0] and e.score:
                add("보통", "목차-평가항목 불일치", f"평가항목 '{e.name}'({e.score:g}점)에 대응하는 제안서 목차를 찾지 못함", [e.evidence],
                    f"「{name}」 평가항목 '{e.name}'은 제안서 목차 중 어느 항목에 작성하면 되는지 확인 부탁드립니다.")
    else:
        add("보통", "목차 미제시", "발주처 제시 제안서 목차를 찾지 못함", [], f"「{name}」 제안서 목차(구성) 양식이 정해져 있는지 확인 부탁드립니다.")
    # 모호한 요구사항(해석 확인 후보)
    amb = [r for r in reqs if AMBIG.search(r.text) and not BOILERPLATE.search(r.text)]
    for r in amb[:5]:
        phrase = AMBIG.search(r.text).group(0)
        add("낮음", "해석 확인 후보", f"'{phrase}' — 범위·수량·형식이 정해지지 않음 ({r.id})", [r.evidence],
            f"「{name}」 제안요청서의 \"{r.evidence.short(70)}\"와 관련하여, 제안서에 반영할 구체적인 범위(수량·형식·기준)를 알려 주시기 바랍니다.")
    return qs


def build_checklist(docs: list[Doc], specs: dict) -> list[dict]:
    items = []
    forms = sorted(docs, key=lambda d: (0 if re.search(r"서식|양식", d.name) else 1 if re.search(r"제안\s*요청|과업", d.name) else 2))
    for nm, ev, parent in q2.parse_submission_items(docs):
        kind, how = q2.classify_doc(nm, forms, ev)
        items.append({"구분": "제출서류", "항목": re.sub(r"^([①-⑳]|[가-하]\.)\s*", "", nm), "유형": kind,
                      "준비": how or "발급 기관에서 발급", "담당": "경영지원팀" if kind in ("발급", "서식") else "사업운영팀",
                      "근거": ev.loc().replace("`", ""), "확인": False})
    for name, evs in specs.items():
        items.append({"구분": "제출 규격", "항목": name, "유형": "규격", "준비": evs[0].short(100),
                      "담당": "사업운영팀", "근거": evs[0].loc().replace("`", ""), "확인": False})
    return items


def requests_by_owner(evals, toc, reqs, checklist, questions, specs, contacts=(), rules=()) -> dict[str, list[str]]:
    out = _requests_core(evals, toc, reqs, checklist, questions, specs)
    biz = [c for c in contacts if c.purpose in ("사업·제안", "질의 접수")]
    con = [c for c in contacts if c.purpose == "계약·입찰"]
    qd = next((r["deadline"] for r in rules if r["deadline"]), "")
    fmt = lambda c: " ".join(x for x in (c.org, c.name, c.title, c.phone, c.email) if x)  # noqa: E731
    k2 = next(k for k in out if k.startswith("04-2"))
    k3 = next(k for k in out if k.startswith("04-3"))
    if con:
        out[k2].append("서류·계약 문의처: " + "; ".join(f"{c.id} {fmt(c)}" for c in con))
    out[k3].insert(1, "질의·사업 문의처: " + ("; ".join(f"{c.id} {fmt(c)}" for c in biz) or "공고에서 찾지 못함")
                   + (f" · **질의 마감 {qd}**" if qd else ""))
    return out


def _requests_core(evals, toc, reqs, checklist, questions, specs) -> dict[str, list[str]]:
    edu = [r for r in reqs if "교육" in r.categories]
    nums = sorted({n for r in reqs for n in r.numbers})
    ppl = [r for r in reqs if "인력" in r.categories]
    quant = [e for e in evals if e.kind == "정량"]
    issued = [c for c in checklist if c["유형"] == "발급"]
    out = {
        "04-1 교육기획팀장 (커리큘럼·강사)": [
            f"교육 관련 요구사항 {len(edu)}건: " + "; ".join(f"{r.id} {r.evidence.short(50)}" for r in edu[:6]) + (" …" if len(edu) > 6 else ""),
            "과업 수치: " + (", ".join(nums[:15]) or "없음"),
            "요청: 위 요구사항에 맞춘 커리큘럼 초안(대상·시간·회차·실습)과 강사 후보. 같은 조건의 확정본이 있으면 그 판을 알려 주세요.",
        ],
        "04-2 경영지원팀장 (서류·인력·실적 증빙)": [
            f"발급 서류 {len(issued)}건: " + ", ".join(c["항목"] for c in issued),
            "정량평가 항목: " + ("; ".join(f"{e.name}({e.score:g}점) — " + " / ".join(e.details[:3]) for e in quant) or "없음"),
            f"인력 요건 {len(ppl)}건: " + "; ".join(f"{r.id} {r.evidence.short(50)}" for r in ppl[:4]),
            "요청: 유효기간이 남은 서류는 재사용, 만료·미보유만 발급. 실적은 STEP 00 확정값 기준으로 정량평가 구간에 맞춰 집계.",
        ],
        "04-3 사업운영팀 매니저 (목차·작성·질의)": [
            f"평가항목 {len(evals)}개, 목차 {len(toc)}항목, 요구사항 {len(reqs)}건(목차 미배정 {sum(1 for r in reqs if not r.toc)}건)",
            f"발주처 질의 초안 {len(questions)}건(높음 {sum(1 for x in questions if x['priority'] == '높음')}) — 질의 마감일 확인 후 직접 발송",
            "제출 규격: " + ", ".join(f"{k}" for k in specs) + (" (분량 지정 없음)" if "페이지 수" not in specs else ""),
            "요청: 차별화 방향을 정하고(사람 몫), 04-1·04-2 결과가 확정되면 04-3 초안 작성 시작.",
        ],
    }
    return out


# ---------------------------------------------------------------------------
# 실행과 출력
# ---------------------------------------------------------------------------


def _md(s) -> str:
    return conv._md_cell(str(s or ""))


# 근거 위치를 원본 파일 링크로 만들 때 쓰는 정보(analyze가 채움): 파일명 → 원본 경로, 문서가 저장되는 폴더
_LINKS: dict = {"srcmap": {}, "md_dir": None}


def _loc(e: Evidence) -> str:
    """근거 위치. 원본 파일을 알면 파일명을 원본 링크로(줄 번호는 변환본 기준)."""
    src = _LINKS["srcmap"].get(e.file)
    if src and _LINKS["md_dir"] is not None:
        return q2.md_link(e.file, src, _LINKS["md_dir"]) + (f" L{e.line}" if e.line else "")
    return e.loc().replace("`", "")


def source_links(folder: Path, docs: list[Doc], api: dict | None) -> dict:
    """원문 확인용 링크: 나라장터 공고 화면 + 첨부별 원본(내 PC)·변환본·나라장터 내려받기 주소."""
    raw = (api or {}).get("raw", {}) if api else {}
    notice_url = raw.get("bidNtceDtlUrl") or raw.get("bidNtceUrl") or ""
    m = re.fullmatch(r"(R\d{2}[A-Z]{2}\d+)-(\d{3})", folder.name)
    by_path = {}
    if m:
        try:
            import step01_bid_collector as s01
            con = s01.connect()
            con.executescript(conv.ATTACH_SCHEMA)
            row = con.execute("SELECT url FROM notices WHERE bid_no=?", (m.group(1),)).fetchone()
            notice_url = notice_url or (row["url"] if row else "") or \
                f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={m.group(1)}&bidPbancOrd={m.group(2)}"
            for a in con.execute("SELECT * FROM attachments WHERE bid_no=? AND bid_ord=? AND status='ok'", m.groups()):
                by_path[a["local_path"]] = dict(a)
            con.close()
        except Exception:
            pass
    files = []
    for p in sorted(x for x in folder.iterdir() if x.is_file() and not x.name.startswith((".", "~$"))):
        a = by_path.get(conv._rel(p), {})
        files.append({"name": unicodedata.normalize("NFC", p.name), "local": conv._rel(p), "converted": conv._rel(conv._out_path(p, conv.DEFAULT_OUT)),
                      "url": a.get("url", ""), "source": a.get("source", ""), "doc_div": a.get("doc_div", "")})
    main = [f for f in files if re.search(r"공고|제안\s*요청|과업|규격|RFP", f["name"], re.I)] or files
    return {"notice_url": notice_url, "files": files, "main": [f["local"] for f in main[:3]]}


def _src_line(R: dict, md_dir: Path) -> str:
    """'원문 확인' 문구 옆에 붙이는 공고문·제안요청서 링크."""
    s = R.get("sources") or {}
    parts = [q2.md_link(Path(p).name, p, md_dir) for p in s.get("main", [])]
    if s.get("notice_url"):
        parts.append(q2.md_link("나라장터 공고 화면", s["notice_url"], md_dir))
    return " · ".join(parts)


def render(R: dict, objs: dict, issued: bool) -> str:
    """RFP 분석서. ①~⑧ 순서(대표 결정 전에는 ⑧이 '대표 승인 후 생성'으로 남음)."""
    evals, toc, reqs, eval_map = objs["evals"], objs["toc"], objs["reqs"], objs["eval_map"]
    specs, contacts, rules = objs["specs"], objs["contacts"], objs["rules"]
    info, total, notes = R["info"], R["evaluation"]["total"], R["evaluation"]["notes"]
    L = [f"# RFP 분석서: {R['name']}", "",
         f"> 생성 {R['generated_at']} · 공고 자료 `{R['notice_folder']}` · STEP 03 RFP 분석 Agent · "
         + ("**대표 참여 확정 → 담당자 요청 발송됨**" if issued else "**대표 결정 전 추출본** (⑧ 담당자 요청은 대표 승인 후 생성)"),
         "> 정해진 규칙으로 뽑은 결과입니다. 매핑은 단어 겹침으로 **추정**한 것이니 작성 전에 사업운영팀이 확인하세요. 질의는 문안이며 발송은 사람이 합니다.", ""]
    L += ["## 한눈에 보기", "", "| 항목 | 내용 |", "|---|---|"]
    for k in ("공고명", "사업금액", "사업기간", "계약방식", "평가비율", "제출마감"):
        if k in info:
            L.append(f"| {k} | {_md(info[k]['value'])} |")
    qd = next((r["deadline"] for r in rules if r["deadline"]), "")
    biz = [c for c in contacts if c.purpose == "사업·제안"]
    L += [f"| 평가기준 | 항목 {len(evals)}개" + (f" · 총점 {total:g}점" + (" ⚠ 검산 확인" if any('다릅니다' in n for n in notes) else " (검산 일치)") if total else "") + " |",
          f"| 발주처 사업 담당 | {_md('; '.join(f'{c.org} {c.name} {c.phone} {c.email}'.strip() for c in biz)) or '(찾지 못함)'} |",
          f"| 질의 마감 | {qd or '(명시 없음)'} |",
          f"| 분량 | {_md(specs['페이지 수'][0].short(80)) if '페이지 수' in specs else '지정 없음(질의 대상)'} |", ""]

    # 원문
    md_dir, src = _LINKS["md_dir"], R.get("sources") or {}
    L += ["## 원문 (공고 화면·첨부파일)", "",
          "> 아래 표의 '근거'에 적힌 파일명을 누르면 원본이 열립니다. 줄 번호(L)는 변환본(텍스트) 기준입니다.", ""]
    if src.get("notice_url"):
        L += [f"- 공고 화면: {q2.md_link('나라장터 공고 열기', src['notice_url'], md_dir)}", ""]
    if src.get("files"):
        L += ["| 파일 | 문서 구분 | 원본(내 PC) | 변환본(텍스트) | 나라장터 내려받기 |", "|---|---|---|---|---|"]
        L += [f"| {_md(f['name'])} | {_md(f['doc_div'] or f['source'] or '-')} | {q2.md_link('열기', f['local'], md_dir)} | "
              f"{q2.md_link('텍스트', f['converted'], md_dir)} | {q2.md_link('내려받기', f['url'], md_dir) if f['url'] else '-'} |" for f in src["files"]]
    L.append("")

    # ① 평가기준표
    L += ["## ① 평가기준표", "", "| # | 평가 영역 | 평가항목 | 정량/정성 | 배점 | 세부 기준 | 근거 |", "|---|---|---|---|---|---|---|"]
    for e in evals:
        sc = f"(영역 {e.area_score:g} 공유)" if e.shared else (f"{e.score:g}" if e.score is not None else "-")
        L.append(f"| {e.id} | {_md(' > '.join(e.path[:-1]))} | {_md(e.name)} | {e.kind} | {sc} | {_md(' / '.join(e.details[:4]))} | {_loc(e.evidence)} |")
    L += [""] + [f"> {n}" for n in notes]
    if total and not any("다릅니다" in n for n in notes):
        L.append(f"> 배점 검산: 항목 합계가 총계 {total:g}점과 일치합니다.")
    L.append("")

    # ② 제출서류 목록
    L += ["## ② 제출서류 목록 (형식·부수·제출 방식)", ""]
    docs_items = [c for c in R["submission_checklist"] if c["구분"] == "제출서류"]
    if not docs_items:
        L += [f"> ⚠ 제출서류 목록을 찾지 못했습니다(표 안에만 있거나 형식이 다름). 원문에서 확인하세요: {_src_line(R, md_dir)}", ""]
    L += ["| 확인 | 서류 | 형식 | 준비 | 담당 | 근거 |", "|---|---|---|---|---|---|"]
    L += [f"| ☐ | {_md(c['항목'])} | {c['유형']} | {_md(c['준비'])} | {c['담당']} | {c['근거_링크']} |" for c in docs_items]
    for k in ("부수", "제출 방법", "파일 형식"):
        for e in specs.get(k, [])[:2]:
            L.append(f"| ☐ | ({k}) | 규격 | {_md(e.short(110))} | 사업운영팀 | {_loc(e)} |")
    L.append("")

    # ③ 과업 요구사항 · 발주처 담당자
    L += ["## ③ 과업 요구사항 · 발주처 담당자·연락처", "", "### 발주처 담당자·연락처", "",
          "> 나라장터 '공고기관 담당자'는 공고를 올린 사람이라, 실제 문의·질의 상대는 공고문·제안요청서의 문의처에서 뽑았습니다.", ""]
    if contacts:
        L += ["| ID | 구분 | 공고 표기 | 소속 | 이름·직함 | 전화 | 이메일 | 근거 |", "|---|---|---|---|---|---|---|---|"]
        L += [f"| {c.id} | {c.purpose} | {_md(c.label)} | {_md(c.org)} | {_md((c.name + ' ' + c.title).strip()) or '-'} | {c.phone or '-'} | {c.email or '-'} | "
              f"{_md(', '.join(_loc(e) for e in c.evidence[:2]))} |" for c in contacts]
    else:
        L.append(f"공고 문서에서 문의처를 찾지 못했습니다. 원문에서 확인하세요: {_src_line(R, md_dir)}")
    if rules:
        L += ["", "**질의 방법·마감**", ""] + [f"- {_md(r['rule'])}" + (f" — **마감 {r['deadline']}**" if r["deadline"] else "") + f" ({_loc(Evidence(**r['evidence']))})" for r in rules]
    L += ["", "### 과업 요구사항", "", "| ID | 맥락 | 요구사항 | 분류 | 수치 | 목차 | 근거 |", "|---|---|---|---|---|---|---|"]
    L += [f"| {r.id} | {_md(r.context[-40:])} | {_md(r.text)} | {', '.join(r.categories)} | {_md(', '.join(r.numbers))} | {r.toc or '⚠ 미배정'} | {_loc(r.evidence)} |" for r in reqs]
    nums = Counter(n for r in reqs for n in r.numbers)
    if nums:
        L += ["", "**과업 수치** (발주처 요구치. 제안서의 회사 숫자는 STEP 00 DB에서만 씀): " + ", ".join(f"{n}({', '.join(r.id for r in reqs if n in r.numbers)[:30]})" for n in nums)]
    L.append("")

    # ④ 제안서 목차
    L += ["## ④ 제안서 목차 (발주처 제공 우선)", ""]
    if toc:
        L += ["| ID | 목차 | 작성 방법(발주처) | 근거 |", "|---|---|---|---|"]
        L += [f"| {t.id} | {'　' * (t.level - 1)}{_md(t.title)} | {_md(' / '.join(t.guide[:3]))} | {_loc(t.evidence)} |" for t in toc]
    else:
        L.append(f"발주처가 제시한 목차를 찾지 못했습니다. 원문을 확인하고, 없으면 평가항목 순서대로 목차를 구성하기를 권합니다(질의 목록 참고). 원문: {_src_line(R, md_dir)}")
    L.append("")

    # ⑤ 매핑
    L += ["## ⑤ 평가항목 ↔ 요구사항 ↔ 목차 매핑 (추정)", ""]
    if toc:
        L += ["| 목차 | 관련 평가항목(배점) | 관련 요구사항 |", "|---|---|---|"]
        for t in toc:
            es = [e for e in evals if eval_map.get(e.id, ("",))[0] == t.id]
            rs = [r.id for r in reqs if r.toc == t.id]
            L.append(f"| {'　' * (t.level - 1)}{t.id} {_md(t.title)} | {_md(', '.join(f'{e.id} {e.name}({e.score:g})' if e.score else e.id for e in es)) or '-'} | "
                     f"{_md(', '.join(rs[:12]) + (' …' if len(rs) > 12 else '')) or '-'} |")
        um = [e for e in evals if not eval_map.get(e.id, ("",))[0]]
        body = [e for e in um if not (e.kind == "정량" or re.search(r"가격", " ".join(e.path + [e.name])))]
        side = [e for e in um if e not in body]
        if body:
            L += ["", "> ⚠ 목차와 연결되지 않은 평가항목: " + ", ".join(f"{e.id} {e.name}" for e in body) + " — 어느 목차에 쓸지 정하세요."]
        if side:
            L += ["", "> 정량·가격 평가항목(" + ", ".join(f"{e.id} {e.name}" for e in side) + ")은 증빙 서류·가격입찰서로 채점되므로 목차와 따로 준비합니다."]
        L += ["", f"> 목차에 배정하지 못한 요구사항 {sum(1 for r in reqs if not r.toc)}건은 ③ 표에서 '⚠ 미배정'으로 표시했습니다."]
    L.append("")

    # ⑥ 발주처 질의 목록
    L += ["## ⑥ 발주처 질의 목록 (초안)", "",
          "> 사업운영팀 매니저가 검토해 **직접** 보냅니다." + (f" **질의 마감 {qd}**." if qd else "") +
          (f" 수신: {R['questions'][0]['to']}" if R["questions"] and R["questions"][0].get("to") else ""), ""]
    if R["questions"]:
        L += ["| ID | 우선 | 유형 | 이유 | 근거 |", "|---|---|---|---|---|"]
        L += [f"| {x['id']} | {x['priority']} | {x['type']} | {_md(x['why'])} | {', '.join(_loc(Evidence(**e)) for e in x['evidence'][:2]) or '-'} |" for x in R["questions"]]
        L += [""] + [f"**{x['id']} ({x['type']})** {x['draft']}\n" for x in R["questions"]]
    else:
        L.append("질의할 항목이 없습니다.")
    L.append("")

    # ⑦ 제출 규격
    L += ["## ⑦ 제출 규격 (페이지 수·글자 크기·용량·블라인드 등)", "", "| 규격 | 공고 내용 | 근거 |", "|---|---|---|"]
    for k in CORE_SPECS:
        if k in specs:
            L += [f"| **{k}** | {_md(e.short(120))} | {_loc(e)} |" for e in specs[k][:2]]
        else:
            L.append(f"| **{k}** | (지정 문구 없음 — 원문 확인) | {_src_line(R, md_dir)} |")
    for k, evs in specs.items():
        if k not in CORE_SPECS and k not in ("부수", "제출 방법", "파일 형식"):
            L += [f"| {k} | {_md(e.short(120))} | {_loc(e)} |" for e in evs[:2]]
    if R["schedule"]:
        L += ["", "**일정**", "", "| 구분 | 일시 | 근거 |", "|---|---|---|"]
        L += [f"| {_md(s['구분'])} | {_md(s['일시'])} | {_loc(Evidence(**s['evidence']))} |" for s in R["schedule"]]
    L.append("")

    # ⑧ 담당자별 요청
    L += ["## ⑧ 담당자별 요청", ""]
    if issued:
        L.append(f"> 대표 참여 확정({R.get('requests_issued_at', '')}) 후 생성해 알림함으로 보냈습니다.")
        L.append("")
        for who, lines in R["requests"].items():
            L += [f"### {who}", ""] + [f"- {x}" for x in lines] + [""]
    else:
        L += ["> **대표 승인 후 생성합니다.** 대표가 `공고요약.md`를 보고 `decide … 참여`로 확정하면 04-1·04-2·04-3 담당자 요청을 만들어 알림을 보냅니다.", ""]
    return "\n".join(L)


def analyze(folder: Path, api: dict | None = None, issued: bool = False) -> tuple[dict, Path]:
    """①~⑦ 추출(대표 결정 전). issued=True면 ⑧ 담당자별 요청까지 만듭니다(대표 승인 후)."""
    folder = folder.resolve()
    q2.ensure_converted([folder])
    docs = q2.load_docs(folder)
    if not docs:
        raise SystemExit(f"공고 문서를 읽지 못했습니다: {folder}")
    info = q2.basic_info(docs, api)
    name = info.get("공고명", {}).get("value", folder.name)
    evals, total, eval_notes = find_eval(docs)
    toc = find_toc(docs)
    reqs = find_requirements(docs)
    contacts = find_contacts(docs)
    rules = find_inquiry_rules(docs)
    eval_map = map_all(evals, toc, reqs)
    specs = find_specs(docs)
    schedule = find_schedule(docs)
    checklist = build_checklist(docs, specs)
    questions = find_questions(docs, evals, total, eval_notes, toc, eval_map, reqs, specs, name)
    sources = source_links(folder, docs, api)
    _LINKS["srcmap"] = {d.name: d.source for d in docs}
    _LINKS["md_dir"] = OUTPUT_DIR / folder.name
    for c in checklist:  # ② 근거 칸: 원본 파일 링크
        fname, _, line = c["근거"].rpartition(" L")
        c["근거_링크"] = (q2.md_link(fname, _LINKS["srcmap"][fname], _LINKS["md_dir"]) + f" L{line}"
                       if fname in _LINKS["srcmap"] else _md(c["근거"]))
    to = next((c for c in contacts if c.purpose == "질의 접수"), None) or next((c for c in contacts if c.purpose == "사업·제안"), None)
    qmail = next((m for r in rules for m in r["emails"]), "")
    for x in questions:  # 질의 수신처: 질의 접수 메일 → 사업·제안 담당
        x["to"] = (f"{qmail} (공고의 질의 접수 메일)" if qmail else
                   f"{to.org} {to.name} {to.email or to.phone}".strip() + f" ({to.id})" if to else "")
    now = dt.datetime.now().isoformat(timespec="seconds")
    out = OUTPUT_DIR / folder.name
    out.mkdir(parents=True, exist_ok=True)
    md_path = out / "step03_RFP분석.md"
    R = {
        "generated_at": now, "notice_folder": conv._rel(folder), "name": name, "info": info, "sources": sources,
        "evaluation": {"items": [asdict(e) | {"toc": eval_map.get(e.id, ("", 0))[0], "toc_score": eval_map.get(e.id, ("", 0))[1]} for e in evals],
                       "total": total, "notes": eval_notes},
        "submission_checklist": checklist,
        "contacts": [asdict(c) for c in contacts],
        "inquiry_rules": rules,
        "requirements": [asdict(r) for r in reqs],
        "toc": [asdict(t) for t in toc],
        "questions": questions,
        "specs": {k: [asdict(e) for e in v] for k, v in specs.items()},
        "schedule": schedule,
        "requests": requests_by_owner(evals, toc, reqs, checklist, questions, specs, contacts, rules) if issued else {},
        "requests_issued_at": now if issued else None,
    }
    objs = {"evals": evals, "toc": toc, "reqs": reqs, "eval_map": eval_map, "specs": specs, "contacts": contacts, "rules": rules}
    md_path.write_text(render(R, objs, issued), encoding="utf-8")
    (out / "step03_RFP분석.json").write_text(json.dumps(R, ensure_ascii=False, indent=2), encoding="utf-8")
    return R, md_path


# ---------------------------------------------------------------------------
# 공고 요약 (대표가 참여를 정할 때 보는 한 장 · 화면 '2-1 공고 상세'의 데이터)
#   맨 위: 한 줄 개요 → 종합 판정 → 유리한 점 / 리스크·부담 / 결정 전 확인할 것 → 제출까지·투입·평가 방식
#   아래: 근거(원문 바로가기, 사업 개요, 자격, 사업 내용, 평가, 준비 부담, 발주처 담당자, 결정 칸)
#   규칙 기반으로 만들며 항목마다 근거(요구사항 ID, 검토 항목 ID, 평가항목)를 붙입니다. 회사 실적 판단은 STEP 00 확정값으로만.
# ---------------------------------------------------------------------------

SUMMARY_MD, SUMMARY_JSON = "공고요약.md", "공고요약.json"
ATTN = ("미충족", "확인필요", "DB 최신화 필요")
TARGET_RE = re.compile(r"(교수|교원|교직원|공무원|직원|임직원|재직자|근로자|대학생|학생|청년|시민|주민|교사|연구원|구직자|소상공인|창업자|관리자|리더)"
                       r"[^\d.\n]{0,8}?(약\s*)?([\d,]{1,7})\s*(명|인)\s*(내외|이상|이내|규모)?")
# 역할 이름과 인원 사이에 다른 숫자가 끼면(예: '멘토링 28h … 1개 트랙 25명') 인원으로 보지 않습니다.
ROLE_RES = [("PM", re.compile(r"(PM|프로젝트\s*책임자|사업\s*책임자|총괄\s*책임자)[^.\n\d]{0,25}?(최소\s*)?(\d+)\s*(인|명)\s*(이상)?")),
            ("운영", re.compile(r"(운영\s*인력|운영\s*요원|운영\s*담당|운영인력|코디네이터|운영진)[^.\n\d]{0,20}?(최소\s*)?(\d+)\s*(인|명)\s*(이상)?")),
            ("보조강사", re.compile(r"(보조\s*강사|튜터|멘토(?!링))[^.\n\d]{0,15}?(최소\s*)?(\d+)\s*(인|명)\s*(이상)?")),
            ("강사", re.compile(r"(?<!보조)(?<!보조 )(강사진|강사)[^.\n\d]{0,15}?(최소\s*)?(\d+)\s*(인|명)\s*(이상)?"))]
EDU_RE = re.compile(r"교육|강의|교안|커리큘럼|교육과정|실습|수료|강사")
# 한 줄 개요의 '무슨 일을 하는가': 요구사항 문장에서 과업 활동을 찾아 많이 나온 순(2건 이상)으로 최대 4개
WORK_ACTS = [("교육과정 설계", re.compile(r"교육과정\s*(설계|개발|기획)|커리큘럼|교수\s*설계|교안\s*(개발|제작)")),
             ("교육 운영", re.compile(r"교육\s*운영|과정\s*운영|운영\s*인력|집합\s*교육|강의\s*운영|출결")),
             ("교육 콘텐츠 제작", re.compile(r"콘텐츠\s*(개발|제작)|이러닝\s*(개발|제작)|동영상\s*(제작|촬영)")),
             ("학습 플랫폼 운영", re.compile(r"플랫폼|LMS|학습\s*관리\s*시스템|사이트\s*운영")),
             ("역량 진단", re.compile(r"역량\s*진단|진단\s*(도구|결과|보고)|사전\s*[·ㆍ\-]?\s*사후\s*진단|수준\s*진단")),
             ("컨설팅", re.compile(r"컨설팅|개선\s*방안|전략\s*수립")),
             ("실습·멘토링 지원", re.compile(r"멘토링|실습\s*(지원|환경|운영)|코칭|프로젝트\s*실습")),
             ("성과 관리·보고", re.compile(r"성과\s*(관리|측정|분석|평가)|만족도\s*(조사|평가)|결과\s*보고")),
             ("사후 관리", re.compile(r"사후\s*(지원|관리)|현업\s*적용|후속\s*지원")),
             ("홍보·모집", re.compile(r"홍보|모집|참여자\s*선발"))]


def _work(reqs: list[dict]) -> tuple[list[str], list[str]]:
    """요구사항에서 과업 활동(많이 나온 순)과 그 근거 요구사항 ID."""
    hits = Counter()
    first = {}
    for r in reqs:
        for name, rx in WORK_ACTS:
            if rx.search(r["text"]):
                hits[name] += 1
                first.setdefault(name, r["id"])
    acts = [n for n, c in hits.most_common() if c >= 2][:4] or [n for n, _ in hits.most_common(2)]
    acts.sort(key=lambda n: WORK_ORDER.index(n))   # 고른 뒤에는 일의 순서대로 읽히게
    return acts, [first[a] for a in acts]


WORK_ORDER = ["홍보·모집", "역량 진단", "교육과정 설계", "교육 콘텐츠 제작", "학습 플랫폼 운영", "교육 운영",
              "실습·멘토링 지원", "컨설팅", "성과 관리·보고", "사후 관리"]


def _topic(name: str, org: str) -> str:
    """공고명에서 과업 주제만: 기관명·연도·기수·괄호 꼬리표·'용역/사업/운영' 같은 끝말 제거."""
    t = re.sub(r"^\s*[\(\[][^)\]]*[\)\]]\s*", "", name)
    t = re.sub(r"\[[^\]]*\]|\((통합|재공고|긴급|변경)\)", "", t)
    t = re.sub(r"(20)?\d{2}\s*년(도)?|제\s*\d+\s*기", "", t)
    for w in filter(None, re.split(r"\s+", org or "")):
        if len(w) >= 3:
            t = t.replace(w, "")
    t = re.sub(r"[「」『』]", "", t)
    for _ in range(3):
        t = re.sub(r"\s*\([^)]*\)\s*$", "", t.strip())                       # 끝 괄호 꼬리표 '(1년차)'
        t = re.sub(r"\s*(통합\s*용역|용역|사업|위탁\s*운영|위탁|운영|과업|추진)\s*$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip(" ·-") or name

def _pt(score) -> str:
    """배점 표시. 평가표에서 배점을 못 읽은 항목(None)은 '배점 미상'으로."""
    return f"{score:g}점" if isinstance(score, (int, float)) else "배점 미상"


def _josa(word: str, pair: tuple[str, str]) -> str:
    """받침 있으면 pair[0], 없으면 pair[1] (예: ('이', '가'))."""
    ch = (word or " ").rstrip(")」』 ")[-1:] or " "
    if "가" <= ch <= "힣":
        return pair[0] if (ord(ch) - 0xAC00) % 28 else pair[1]
    return pair[0] if ch in "013678" else pair[1]


def _won_kr(n: int | None) -> str:
    if not n:
        return ""
    eok, man = divmod(round(n / 1e4), 10000)
    if eok and man:
        return f"{eok}억 {man:,}만 원"
    return f"{eok}억 원" if eok else f"{man:,}만 원"


def _amount(text: str) -> int | None:
    m = re.search(r"([\d,]{5,})\s*원", text or "")
    return int(m.group(1).replace(",", "")) if m else None


def _deadline(info: dict) -> dt.datetime | None:
    v = (info.get("제출마감") or {}).get("value", "")
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2}))?", v)
    if not m:
        return None
    y, mo, d, h, mi = (int(x) if x else 0 for x in m.groups())
    return dt.datetime(y, mo, d, h, mi)


def workdays_until(today: dt.date, deadline: dt.date) -> int:
    """오늘 다음 날부터 마감일까지 평일 수(주말 제외, 공휴일은 반영하지 않음)."""
    return sum(1 for i in range(1, (deadline - today).days + 1) if (today + dt.timedelta(days=i)).weekday() < 5)


def _period(text: str, start: dt.date | None) -> str:
    text = text or ""
    if m := re.search(r"(\d+)\s*개월", text):
        return f"{m.group(1)}개월"
    if m := re.search(r"(?<![\d'’.])(\d{1,2})\s*년\s*(간|이내)", text):   # '2027년' 같은 연도는 제외
        return f"{m.group(1)}년간"
    if (m := re.findall(r"(20\d{2})\s*[.년-]\s*(\d{1,2})\s*[.월-]\s*(\d{1,2})", text)) and start:
        y, mo, d = map(int, m[-1])
        months = max(1, round(((dt.date(y, mo, d) - start).days) / 30.4))
        return f"약 {months}개월(~{y}.{mo:02d}.{d:02d})"
    return ""


def _roles(reqs: list[dict]) -> dict:
    out = {}
    for r in reqs:
        for role, rx in ROLE_RES:
            for m in rx.finditer(r["text"]):
                n, plus = int(m.group(3)), bool(m.group(2) or m.group(5))
                if n and n < 200 and n >= out.get(role, {}).get("n", 0):
                    out[role] = {"n": n, "plus": plus, "basis": r["id"]}
    return out


def _target(reqs: list[dict], extra: str = "") -> tuple[str, str]:
    best = Counter()
    first = {}
    for r in reqs + [{"id": "", "text": extra}]:
        for m in TARGET_RE.finditer(r["text"]):
            who, n = m.group(1), m.group(3).replace(",", "")
            if not n.isdigit() or int(n) < 5:
                continue
            key = f"{who} {'약 ' if m.group(2) else ''}{int(n):,}명{(' ' + m.group(5)) if m.group(5) else ''}"
            best[key] += 1
            first.setdefault(key, r["id"])
    if not best:
        return "", ""
    key = max(best, key=lambda k: (best[k], int(re.search(r"([\d,]+)명", k).group(1).replace(",", ""))))
    return key, first[key]


def _scale(reqs: list[dict]) -> list[str]:
    text = " ".join(r["text"] for r in reqs)
    out = []
    hrs = [int(x.replace(",", "")) for x in re.findall(r"총\s*([\d,]{2,5})\s*시간", text)] or \
          [int(x.replace(",", "")) for x in re.findall(r"([\d,]{2,5})\s*시간", text)]
    if hrs and max(hrs) >= 8:
        out.append(f"{max(hrs):,}시간")
    rnd = [(int(n), u) for n, u in re.findall(r"(\d{1,3})\s*(차수|회차|기수|개\s*과정|개\s*반)", text)]
    if rnd:
        n, u = max(rnd)
        if n >= 2:
            out.append(f"{n}{u.replace(' ', '')}")
    wk = [int(x) for x in re.findall(r"(\d{1,2})\s*주(?:간|차)?(?!년)", text)]
    if wk and 2 <= max(wk) <= 52:
        out.append(f"{max(wk)}주")
    return out


def _notice_row(out_dir: Path) -> dict:
    m = re.search(r"(R\d{2}[A-Z]{2}\d{6,})", out_dir.name) or re.fullmatch(r"D\d{8}-\d{2}", out_dir.name)   # 나라장터 · 직접 추가
    if not m:
        return {}
    try:
        import step01_bid_collector as s01
        con = s01.connect()
        row = con.execute("SELECT * FROM notices WHERE bid_no=?", (m.group(1) if m.groups() else m.group(0),)).fetchone()
        con.close()
        return {k: row[k] for k in row.keys() if k != "raw"} if row else {}
    except Exception:
        return {}


def build_summary(out_dir: Path, rfp: dict | None, review: dict | None, notice: dict | None = None,
                  today: dt.date | None = None) -> dict:
    """공고 요약 데이터(화면 2-1과 공고요약.md가 같이 씁니다)."""
    rv, rfp = review or {}, rfp or {}
    notice = notice if notice is not None else _notice_row(out_dir)
    today = today or dt.date.today()
    info = rfp.get("info") or rv.get("info", {})
    val = lambda k: (info.get(k) or {}).get("value", "")
    org = notice.get("dminstt") or notice.get("ntce_instt") or next((c["org"] for c in rfp.get("contacts", []) if c.get("org")), "")
    name = re.sub(r"\s+", " ", re.sub(r"[|]", " ", notice.get("name") or rfp.get("name") or val("공고명") or out_dir.name)).strip()
    if org and (m := re.match(r"\(([^)]*)\)\s*", name)) and m.group(1).split()[0] in org:   # '(동의대학교 산학협력단) …' 앞 기관명 중복 제거
        name = name[m.end():]
    reqs = rfp.get("requirements", [])
    checks = rv.get("checks", [])
    ev = rfp.get("evaluation") or {"items": [], "total": None, "notes": []}
    budget = notice.get("budget") or _amount(val("사업금액"))
    dl = _deadline(info)
    if not dl and notice.get("bid_clse_dt"):
        dl = dt.datetime.fromisoformat(notice["bid_clse_dt"])

    # 한 줄 개요: 어떤 과업을 하는 공고인지(누구를 대상으로, 무엇을, 규모·기간). 금액은 넣지 않습니다.
    target, target_basis = _target(reqs)
    scale = _scale(reqs)
    period = _period(val("사업기간"), dl.date() if dl else today)
    acts, act_basis = _work(reqs)
    topic = _topic(name, org)
    size = " · ".join(scale + ([period.replace("(", ", ").rstrip(")")] if period else []))
    if acts:
        one = (f"{target} 대상 " if target else "") + f"「{topic}」의 " + ", ".join(acts)
        one += f"{_josa(acts[-1], ('을', '를'))} 맡는 과업" + (f" ({size})" if size else "")
    else:
        one = f"「{name}」 수행" + (f" ({size})" if size else "") + " — 과업 내용은 요구사항에서 찾지 못해 원문 확인 필요"
    if org:
        one += f" · 발주 {org}"

    # 종합 판정
    by = lambda st: [c for c in checks if c["status"] == st]
    verdict = {"label": rv.get("recommendation", "자격 검토 전"),
               "unmet": [c["name"] for c in by("미충족")],
               "check": [c["name"] for c in by("확인필요")],
               "stale": [c["name"] for c in by("DB 최신화 필요")]}

    # 평가 비율·발표
    m = re.search(r"기술\s*(\d+)\s*[:：]\s*가격\s*(\d+)", val("평가비율"))
    tech, price = (int(m.group(1)), int(m.group(2))) if m else (None, None)
    if tech is None and ev.get("total"):   # 공고에 비율이 없으면 평가표의 가격 항목으로 계산
        p = sum(e["score"] or 0 for e in ev["items"] if re.search(r"가격|계약예규", e["name"]))
        if p:
            tech, price = int(ev["total"] - p), int(p)
    qual = sum(e["score"] or 0 for e in ev["items"] if e["kind"] == "정성")
    quant = [e for e in ev["items"] if e["kind"] == "정량" and e.get("score")]
    pres_q = [q for q in (rfp.get("specs") or {}).get("발표", [])] + \
             [{"quote": s["구분"] + " " + s["일시"]} for s in rfp.get("schedule", []) if re.search(r"발표|제안설명", s["구분"])]
    if any(re.search(r"생략|없음|미실시|서면\s*평가로\s*대체", q["quote"]) for q in pres_q):
        pres = "없음"
    elif pres_q:
        pres = "있음"
    else:
        pres = "명시 없음"

    roles = _roles(reqs)
    edu = any(EDU_RE.search(r["text"]) for r in reqs)
    dday = (dl.date() - today).days if dl else None
    wd = workdays_until(today, dl.date()) if dl and dday >= 0 else None

    adv, risk, conf = [], [], []
    if (notice.get("fit") or 0) >= 80 and notice.get("lines"):
        adv.append({"text": f"회사 사업과 맞는 공고 — {notice['lines']} (적합도 {notice.get('fit')} · 추천도 {notice.get('priority') or 0:g})",
                    "basis": "STEP 01 " + (notice.get("matched") or "")})
    free = [lbl for cid, lbl in (("Q3", "면허"), ("Q5", "지역"), ("Q6", "실적"), ("Q7", "신용등급")) if any(c["id"] == cid and c["status"] == "해당 없음" for c in checks)]
    if checks and not verdict["unmet"] and len(free) >= 2:
        adv.append({"text": f"참가 자격 문턱 낮음 — {'·'.join(free)} 제한 없음", "basis": "STEP 02 " + ", ".join(c["id"] for c in checks if c["status"] == "해당 없음")[:60]})
    if tech and qual and qual / tech >= 0.6:
        top = [e["name"] for e in sorted((e for e in ev["items"] if e["kind"] == "정성" and e.get("score")), key=lambda e: -e["score"])[:2]]
        adv.append({"text": f"기술 평가 {tech}점 중 정성 {qual:g}점 — 제안 내용({'·'.join(t[:12] for t in top)})으로 승부 가능", "basis": "① 평가기준표"})
    if price is not None and price <= 10:
        adv.append({"text": f"가격 비중 {price}% — 가격보다 기술 평가가 당락을 가름", "basis": "평가비율"})
    if wd is not None and wd >= 10:
        adv.append({"text": f"제출까지 작업일 {wd}일 — 준비 기간 여유", "basis": "제출마감"})

    if wd is not None and 0 <= wd <= 7:
        risk.append({"text": f"제출까지 작업일 {wd}일 — 일정 촉박", "basis": "제출마감"})
    if (s := roles.get("강사")) and s["n"] >= 3 or (s := roles.get("보조강사")) and s["n"] >= 3:
        parts = [f"{k} {v['n']}명{' 이상' if v['plus'] else ''}" for k, v in roles.items() if k in ("강사", "보조강사")]
        risk.append({"text": f"{' · '.join(parts)} 확보 필요", "basis": ", ".join(v["basis"] for k, v in roles.items() if k in ("강사", "보조강사"))})
    big = [x for x in scale if re.match(r"([\d,]+)시간", x) and int(x.split("시간")[0].replace(",", "")) >= 100 or re.match(r"\d+(차수|회차|기수)", x) and int(re.match(r"\d+", x).group()) >= 10]
    if big:
        risk.append({"text": f"교육 규모 {' · '.join(big)} — 운영 인력·일정 부담", "basis": "③ 과업 요구사항"})
    if len(reqs) >= 80:
        risk.append({"text": f"과업 요구사항 {len(reqs)}건 — 제안서 대응 분량 큼", "basis": "③ 과업 요구사항"})
    for c in checks:
        if c["status"] == "유의" and len(risk) < 5:
            risk.append({"text": f"{c['name']} — {re.split(r'[.。]', c['reason'])[0][:60]}", "basis": f"STEP 02 {c['id']}"})
    if notice.get("caution"):
        risk.append({"text": f"주의 키워드: {notice['caution']}", "basis": "STEP 01"})
    if pres == "있음":
        risk.append({"text": "발표 평가 있음 — 발표 자료·발표자 준비", "basis": "일정·제출 규격"})

    for c in checks:
        if c["status"] in ATTN:
            conf.append({"text": f"{c['name']} ({c['status']})" + (f" — {c['owner']}" if c.get("owner") else ""), "basis": f"STEP 02 {c['id']}"})
    if quant and not rv.get("step00_connected"):
        conf.append({"text": f"정량 실적 {sum(e['score'] or 0 for e in quant):g}점 — 회사 실적(STEP 00)과 채점 구간 대조", "basis": "① " + ", ".join(e["name"][:14] for e in quant[:3])})
    qs = rfp.get("questions", [])
    qd = next((r["deadline"] for r in rfp.get("inquiry_rules", []) if r["deadline"]), "")
    if qs:
        conf.append({"text": f"발주처 질의 {len(qs)}건" + (f" — 질의 마감 {qd[5:].replace('-', '.')}" if qd else ""), "basis": "⑥ 질의 목록"})
    for n in ev.get("notes", []):
        conf.append({"text": f"평가표 확인: {n}", "basis": "① 평가기준표"})
    if rfp and not any(c["구분"] == "제출서류" for c in rfp.get("submission_checklist", [])):
        conf.append({"text": "제출서류 목록을 찾지 못함 — 공고 원문 확인", "basis": "② 제출서류"})

    market = None   # 비슷한 사업 낙찰 이력(수집한 공고의 나라장터 낙찰 결과, step01_award_history)
    try:
        import step01_award_history as aw
        market = aw.find_similar(name, org, notice.get("bid_no", ""), lines=notice.get("lines") or "")
        m_adv, m_risk, m_line = aw.market_lines(market)
        adv[0:0] = m_adv           # 우리 낙찰 이력은 앞쪽에
        risk += m_risk
        market = {"line": m_line, **(market or {})}
    except Exception:
        market = None

    teams = ["사업운영팀"] + (["교육기획팀"] if edu else []) + ["경영지원팀"]
    order = ["PM", "운영", "강사", "보조강사"]
    staff = " · ".join(f"{k} {roles[k]['n']}{'+' if roles[k]['plus'] else ''}" for k in order if k in roles)
    return {
        "title": "공고 요약", "generated_at": dt.datetime.now().isoformat(timespec="seconds"), "basis_date": today.isoformat(),
        "notice": out_dir.name, "name": name, "org": org, "budget": budget, "url": notice.get("url", ""),
        "one_line": one, "one_line_basis": [b for b in (target_basis, *act_basis) if b], "work_acts": acts,
        "verdict": verdict, "market": market,
        "advantages": adv[:4], "risks": risk[:4], "confirm": conf[:4],
        "more": {"advantages": adv[4:], "risks": risk[4:], "confirm": conf[4:]},
        "footer": {
            "deadline": {"at": dl.isoformat(sep=" ", timespec="minutes") if dl else "", "d_day": dday, "workdays": wd,
                         "text": (f"D-{dday} · 작업일 {wd}일" if dday is not None and dday >= 0 else "마감 지남") if dl else "확인 필요"},
            "prep": {"teams": teams, "text": f"{len(teams)}개 팀 · 각 1명"},
            "award": {"roles": roles, "text": staff or "RFP에 인력 수 명시 없음"},
            "evaluation": {"tech": tech, "price": price, "presentation": pres,
                           "text": (f"기술 {tech} : 가격 {price}" if tech is not None else f"총점 {ev['total']:g}" if ev.get("total") else "확인 필요") + f" · 발표 {pres}"},
        },
    }


def _summary_top(S: dict) -> list[str]:
    v, f = S["verdict"], S["footer"]
    cnt = [f"자격 미충족 {len(v['unmet'])}" + (f" ({', '.join(v['unmet'])})" if v["unmet"] else ""),
           f"확인필요 {len(v['check'])}" + (f" ({', '.join(v['check'])})" if v["check"] else ""),
           f"DB 최신화 필요 {len(v['stale'])}" + (f" ({', '.join(v['stale'])})" if v["stale"] else "")]
    gen = dt.datetime.fromisoformat(S["generated_at"]).strftime("%m.%d %H:%M")
    L = [f"# 공고 요약: {S['name']}", "",
         f"> Agent 작성 · {gen} · 자격 검토 + RFP 분석 기준 · 근거는 아래 각 섹션 원문. 참여 여부는 대표가 정합니다.", "",
         "**한 줄 개요**", "", S["one_line"], "",
         f"**종합 · {v['label']}** — " + " · ".join(cnt), ""]
    L += ["| 유리한 점 | 리스크·부담 | 결정 전 확인할 것 |", "|---|---|---|"]
    cols = [S["advantages"], S["risks"], S["confirm"]]
    for i in range(max(1, *(len(c) for c in cols))):
        cell = lambda c: _md(f"{c[i]['text']} ({c[i]['basis']})") if i < len(c) else ("-" if i == 0 else "")
        L.append("| " + " | ".join(cell(c) for c in cols) + " |")
    L += ["", "| 제출까지 | 예상 투입 (제안 단계) | 수주 시 투입 | 평가 방식 |", "|---|---|---|---|",
          f"| {f['deadline']['text']} | {f['prep']['text']} ({'·'.join(f['prep']['teams'])}) | {f['award']['text']} | {f['evaluation']['text']} |", "",
          f"> 작업일은 주말만 빼고 셉니다(공휴일 미반영). 기준일 {S['basis_date']}.", ""]
    m = S.get("market")
    if m:
        L += [f"**비슷한 사업 낙찰 이력** — {m['line']}", ""]
        if m.get("items"):
            L += ["| 낙찰일 | 사업명 | 수요기관 | 낙찰 업체 | 낙찰 금액 | 낙찰률 | 비슷한 이유 |", "|---|---|---|---|---|---|---|"]
            for h in m["items"]:
                why = " · ".join(x for x in ("같은 기관" if h["same_org"] else "", "같은 사업 라인" if h.get("same_line") else "",
                                             ("공통: " + ", ".join(h["common"])) if h["common"] else "") if x)
                amt = f"{h['amount'] / 1e8:.1f}억 원" if h.get("amount") and h["amount"] >= 1e8 else (f"{h['amount'] / 1e4:,.0f}만 원" if h.get("amount") else "-")
                L.append(f"| {h['date']} | {_md(h['name'][:40])} | {_md(h['org'][:20])} | {_md(h['winner'])}{' (우리)' if h['us'] else ''} | {amt} | "
                         f"{h['rate'] if h['rate'] is not None else '-'}% | {why} |")
            L.append("")
        L += ["> 나라장터 낙찰정보 — 우리가 수집한 공고의 낙찰 결과만 봅니다(공고 수집을 시작한 뒤로 쌓임).", ""]
    L += ["---", "", "# 근거", ""]
    return L


def write_notice_summary(out_dir: Path, rfp: dict | None, review: dict | None, notice: dict | None = None) -> Path:
    """공고 요약(공고요약.md + 공고요약.json): 맨 위 결정용 한 장 + 아래 근거 섹션."""
    rv = review or {}
    info = (rfp or {}).get("info") or rv.get("info", {})
    S = build_summary(out_dir, rfp, review, notice)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / SUMMARY_JSON).write_text(json.dumps(S, ensure_ascii=False, indent=2), encoding="utf-8")
    L = _summary_top(S)
    src = (rfp or {}).get("sources") or {}
    links = [q2.md_link("자격 검토표", out_dir / "step02_자격검토.md", out_dir)]
    if rfp:
        links.append(q2.md_link("RFP 분석서", out_dir / "step03_RFP분석.md", out_dir))
    if src.get("notice_url"):
        links.append(q2.md_link("나라장터 공고 화면", src["notice_url"], out_dir))
    L += ["## 원문 바로가기", "", "- " + " · ".join(links)]
    if src.get("files"):
        main = set(src.get("main", []))
        L.append("- 공고 원문: " + " · ".join(q2.md_link(f["name"], f["local"], out_dir) for f in src["files"] if f["local"] in main))
        others = [f for f in src["files"] if f["local"] not in main]
        if others:
            L.append("- 그 밖의 첨부: " + " · ".join(q2.md_link(f["name"], f["local"], out_dir) for f in others))
    L += ["", "## 1. 사업 개요", "", "| 항목 | 내용 |", "|---|---|"]
    for k in ("공고명", "사업금액", "사업기간", "계약방식", "평가비율", "제출마감"):
        if k in info:
            L.append(f"| {k} | {_md(info[k]['value'])} |")
    if rfp:
        sched = {s["구분"]: s["일시"] for s in rfp.get("schedule", [])}
        pt = next((v for k, v in sched.items() if re.search(r"발표|평가|설명회", k)), "")
        qd = next((r["deadline"] for r in rfp.get("inquiry_rules", []) if r["deadline"]), "")
        if pt:
            L.append(f"| 발표·평가 | {_md(pt)} |")
        L.append(f"| 질의 마감 | {qd or '(명시 없음)'} |")
    L.append("")

    if rv:
        L += ["## 2. 참여 자격 (STEP 02)", "", f"- 종합 추천: **{rv.get('recommendation', '-')}**"]
        todo = [c for c in rv.get("checks", []) if c["status"] in ("확인필요", "DB 최신화 필요", "미충족")]
        L += [f"- [{c['id']}] {c['name']} — {c['status']}: {c['reason'][:120]}" for c in todo[:5]]
        notes = [c for c in rv.get("checks", []) if c["status"] == "유의"]
        if notes:
            L.append("- 유의: " + "; ".join(f"{c['name']}" for c in notes))
        L.append("")

    if rfp:
        ev = rfp["evaluation"]
        items = sorted([e for e in ev["items"] if e.get("score")], key=lambda e: -(e["score"] or 0))
        reqs = rfp["requirements"]
        toc = {t["id"]: t for t in rfp["toc"]}
        core = Counter(r["toc"] for r in reqs if r["toc"])
        L += ["## 3. 무엇을 하는 사업인가 (RFP)", ""]
        for tid, n in core.most_common(5):
            t = toc.get(tid)
            if t:
                g = (t["guide"] or t.get("ctx") or [""])[0]
                head = f"{t['parent']} > {t['title']}" if t["parent"] else t["title"]
                L.append(f"- {head}" + (f" — {g[:70]}" if g else "") + f" (요구사항 {n}건)")
        nums = Counter(n for r in reqs for n in r["numbers"])
        if nums:
            L.append("- 과업 수치: " + ", ".join(n for n, _ in nums.most_common(10)))
        L += ["", "## 4. 평가 방식", ""]
        L.append(f"- 총점 {ev['total']:g}점" + (" (배점 검산 일치)" if ev["total"] and not ev["notes"] else f" ⚠ {'; '.join(ev['notes'])}") if ev["total"] else "- 평가기준표를 찾지 못함")
        L += [f"- {e['name']} {_pt(e['score'])} ({e['kind']})" + (" — 영역 배점 공유" if e.get("shared") else "") for e in items[:4]]
        quant = [e for e in ev["items"] if e["kind"] == "정량" and e.get("score") is not None]   # 배점 못 읽은 항목은 빼고
        if quant:
            L.append("- 정량평가(증빙으로 채점):")
            L += [f"  - {e['name'][:40]} {_pt(e['score'])} — " + " / ".join(d[:50] for d in e["details"][:2]) for e in quant]
        chk = [c for c in rfp["submission_checklist"] if c["구분"] == "제출서류"]
        kinds = Counter(c["유형"] for c in chk)
        L += ["", "## 5. 준비 부담", "",
              f"- 제출서류 {len(chk)}건" + (f" ({', '.join(f'{k} {v}' for k, v in kinds.most_common())})" if chk
                                          else f" — 목록을 찾지 못함, 원문 확인: {_src_line(rfp, out_dir)}"),
              f"- 과업 요구사항 {len(reqs)}건, 제안서 목차 {len(rfp['toc'])}항목",
              f"- 발주처 질의 필요 {len(rfp['questions'])}건 (우선 높음 {sum(1 for q in rfp['questions'] if q['priority'] == '높음')})", ""]
        L += ["## 6. 발주처 담당자", "", "| 구분 | 소속 | 이름 | 전화 | 이메일 |", "|---|---|---|---|---|"]
        L += [f"| {c['purpose']} | {_md(c['org'])} | {_md((c['name'] + ' ' + c['title']).strip()) or '-'} | {c['phone'] or '-'} | {c['email'] or '-'} |"
              for c in rfp["contacts"]] or ["| - | 찾지 못함 | | | |"]
        L.append("")
    target = rv.get("notice_folder", "")
    m = re.search(r"(R\d{2}[A-Z]{2}\d+)-\d{3}", target)
    tgt = m.group(1) if m else target
    L += ["## 대표 결정", "", "- [ ] 참여  - [ ] 불참  - [ ] 보류", "- 사유:", "- 결정일·결정자:", "",
          f"> 결정 기록: `python agent/step02_qualification.py decide {tgt} 참여 --by 이름 --reason \"사유\"` (불참·보류도 같은 방식). "
          "참여로 정하면 04-1·04-2·04-3 담당자 요청이 만들어지고 알림이 나갑니다.", ""]
    path = out_dir / SUMMARY_MD
    path.write_text("\n".join(L), encoding="utf-8")
    old = out_dir / "대표검토_요약.md"  # 이전 이름의 파일은 정리
    if old.exists():
        old.unlink()
    return path


write_ceo_brief = write_notice_summary  # 이전 이름 호환


# ---------------------------------------------------------------------------
# 나라장터 공고 연결
# ---------------------------------------------------------------------------


def analyze_notice(bid_no: str, issued: bool = False) -> tuple[dict, Path]:
    """나라장터 공고: STEP 02에서 받은 첨부 폴더를 분석. issued=True(대표 참여 확정 후)면 ⑧ 요청·알림·상태 갱신."""
    import step01_bid_collector as s01

    con = s01.connect()
    row = con.execute("SELECT * FROM notices WHERE bid_no=?", (bid_no,)).fetchone()
    if row is None:
        raise SystemExit(f"공고 {bid_no}가 DB에 없습니다. STEP 01·02를 먼저 실행하세요")
    folder = conv.FILES_DIR / f"{bid_no}-{row['bid_ord']}"
    if not folder.exists() or not any(folder.iterdir()):
        raise SystemExit(f"첨부 폴더가 비어 있습니다: {conv._rel(folder)}. step02_qualification.py --bid {bid_no}로 첨부를 먼저 받으세요")
    if issued and row["status"] not in ("참여 확정", "작업 요청 완료"):
        raise SystemExit(f"대표 참여 확정 전({row['status']})에는 담당자 요청을 만들지 않습니다. decide {bid_no} 참여 --by 대표 로 결정하세요")
    result, md = analyze(folder, {"raw": json.loads(row["raw"] or "{}")}, issued=issued)
    ts = dt.datetime.now().isoformat(timespec="seconds")
    if issued:
        con.execute("UPDATE notices SET status='작업 요청 완료', rfp_path=? WHERE bid_no=?", (conv._rel(md), bid_no))
        con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                    (bid_no, ts, "상태", row["status"], "작업 요청 완료"))
    else:
        con.execute("UPDATE notices SET rfp_path=? WHERE bid_no=?", (conv._rel(md), bid_no))
    con.commit()
    con.close()
    if issued:
        notify_owners(bid_no, result, md)
    return result, md


def issue_requests(target: str) -> tuple[dict, Path]:
    """대표 참여 확정 후 ⑧ 담당자별 요청을 만들고 알림을 보냅니다(공고번호 또는 공고 폴더)."""
    if re.fullmatch(r"R\d{2}[A-Z]{2}\d{6,}", target):
        return analyze_notice(target, issued=True)
    result, md = analyze(Path(target), issued=True)
    notify_owners(Path(target).name, result, md)
    return result, md


def notify_owners(key: str, result: dict, md: Path) -> None:
    import step01_bid_collector as s01

    name = result["name"]
    for who in result["requests"]:
        s01.notify("rfp_request", who.split(" (")[0], f"[작업 요청] {name}: {who} — {conv._rel(md)} '⑧ 담당자별 요청' 참고",
                   dedupe=f"rfp:{key}:{who}")
    if result["questions"]:
        qd = next((r["deadline"] for r in result.get("inquiry_rules", []) if r["deadline"]), "")
        s01.notify("inquiry_list", "사업운영팀 매니저",
                   f"[발주처 질의 초안 {len(result['questions'])}건] {name} — {conv._rel(md)} ⑥절" + (f", 질의 마감 {qd}" if qd else ""),
                   dedupe=f"rfpq:{key}")


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="STEP 03 RFP 분석: ①~⑦ 추출(대표 결정 전) · ⑧ 담당자 요청은 대표 참여 확정 후(decide)")
    ap.add_argument("folder", type=Path, nargs="?", help="공고 자료 폴더 (예: data/01_예시공고)")
    ap.add_argument("--bid", help="나라장터 공고번호 (STEP 02에서 첨부를 받은 공고)")
    args = ap.parse_args(argv)
    if args.bid:
        result, md = analyze_notice(args.bid)
    elif args.folder:
        result, md = analyze(args.folder)
    else:
        ap.error("공고 폴더나 --bid가 필요합니다")
    ev = result["evaluation"]
    print(f"공고: {result['name']}")
    print(f"① 평가항목 {len(ev['items'])}개 (총점 {ev['total']}) · ② 제출서류 {sum(1 for c in result['submission_checklist'] if c['구분'] == '제출서류')}건 · "
          f"③ 요구사항 {len(result['requirements'])}건·발주처 담당자 {len(result['contacts'])}명 · ④ 목차 {len(result['toc'])}항목 · "
          f"⑥ 질의 {len(result['questions'])}건 · ⑦ 규격 {len(result['specs'])}종 · ⑧ 대표 승인 후")
    for n in ev["notes"]:
        print(f"  ⚠ {n}")
    print(f"RFP 분석서: {conv._rel(md)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
