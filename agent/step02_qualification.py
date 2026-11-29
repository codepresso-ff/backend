"""STEP 02 · A03 자격 검토 Agent

공고문·제안요청서에서 참가자격과 제출서류 조건을 찾아, 항목마다
  (1) 공고 근거 문구(파일·줄 번호·원문)
  (2) 회사 근거(STEP 00 DB 확정값, 없으면 회사 원자료 후보)
  (3) 판정(충족 / 미충족 / 확인필요 / DB 최신화 필요 / 해당 없음 / 유의)
를 붙인 자격 검토표를 만듭니다. 대표는 이 표를 보고 참여 / 불참 / 보류를 정합니다.

원칙
- Agent는 참여를 결정하지 않습니다. 추천만 하고, 결정 칸은 비워 둡니다.
- 근거 없는 판정은 쓰지 않습니다. 모든 판정에 공고 문구를 인용합니다.
- 회사 값은 STEP 00 DB의 '확정' 값만 판정에 씁니다. DB가 없거나 값이 확정 전·만료면
  충족으로 단정하지 않고 '확인필요' 또는 'DB 최신화 필요'로 둡니다.
- 판정은 정해진 규칙으로만 합니다(생성형 AI 미사용). 같은 공고는 언제 돌려도 같은 결과가 나옵니다.

사용법
    python agent/step02_qualification.py data/01_예시공고
    python agent/step02_qualification.py data/01_예시공고 --facts data/step00_facts.json
"""

from __future__ import annotations

import argparse
import unicodedata
import contextlib
import datetime as dt
import io
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step02_doc_converter as conv  # noqa: E402

PROJECT = conv.PROJECT
DATA_DIR = conv.DATA_DIR
CONVERTED = conv.DEFAULT_OUT
OUTPUT_DIR = DATA_DIR / "output"
DEFAULT_FACTS = DATA_DIR / "step00_facts.json"  # STEP 00이 만들어 줄 확정값 파일(계약)
COMPANY_DOCS = DATA_DIR / "03_회사자료"
# 제안서·자격 판단에 쓰지 않는 자료(내부 계약 등). 회사 근거 검색에서 뺍니다.
EXCLUDED_COMPANY_DIRS = ["03_회사자료/기타"]

# 판정 값
OK, NG, CHECK, STALE, NA, INFO = "충족", "미충족", "확인필요", "DB 최신화 필요", "해당 없음", "유의"

HEADING = re.compile(r"^(\d+\.\s|\|\s*\d+\s*\||[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.\s|#)")
DATE = re.compile(r"(\d{4})\s*[.\-년]\s*(\d{1,2})\s*[.\-월]\s*(\d{1,2})")
ITEM_MARK = re.compile(r"^([①-⑳]|[가-하]\.\s)")


# ---------------------------------------------------------------------------
# 문서와 근거
# ---------------------------------------------------------------------------


@dataclass
class Doc:
    name: str        # 원본 파일명
    source: str      # 원본 경로 (프로젝트 기준)
    md: str          # 변환본 경로
    lines: list[str]


@dataclass
class Evidence:
    file: str
    line: int
    quote: str
    path: str = ""   # 변환본 경로

    def loc(self) -> str:
        """근거 위치 표시. 나라장터 API 근거는 줄 번호 대신 필드명을 씁니다."""
        return f"`{self.file}` L{self.line}" if self.line else f"`{self.file}`"

    def short(self, n: int = 140) -> str:
        q = re.sub(r"\s+", " ", self.quote.replace("<br>", " ")).strip()
        return q if len(q) <= n else q[: n - 1] + "…"


@dataclass
class Check:
    id: str
    stage: str          # 1차 / 2차
    name: str
    status: str = NA
    notice: list[Evidence] = field(default_factory=list)     # 공고 근거
    company: list[str] = field(default_factory=list)         # 회사 근거(문장)
    reason: str = ""
    owner: str = ""      # 확인 담당
    inquiry: str = ""    # 발주처 질의 문안(필요할 때만)
    details: list = field(default_factory=list)              # 제출서류 표 등


def md_link(label: str, target, from_dir: Path) -> str:
    """원문 링크. 웹 주소는 그대로, 내 PC 파일은 문서 위치 기준 상대 경로(공백·괄호가 있어도 열리게 <> 사용)."""
    import os
    if not target:
        return "-"
    label = conv._md_cell(str(label)).replace("[", "(").replace("]", ")")
    t = str(target)
    if t.startswith("http"):
        return f"[{label}]({t.replace(' ', '%20').replace(')', '%29')})"
    p = Path(t)
    p = p if p.is_absolute() else conv.PROJECT / p
    if not p.exists():
        return f"{label} (파일 없음)"
    rel = os.path.relpath(p.resolve(), Path(from_dir).resolve()).replace("\\", "/")
    return f"[{label}](<{rel}>)"


def _strip_front(text: str) -> tuple[dict, list[str]]:
    lines = text.split("\n")
    meta = {}
    if lines and lines[0] == "---":
        end = lines.index("---", 1)
        for ln in lines[1:end]:
            m = re.match(r"(\w+):\s*(.+)", ln)
            if m:
                try:
                    meta[m.group(1)] = json.loads(m.group(2))
                except json.JSONDecodeError:
                    meta[m.group(1)] = m.group(2)
    return meta, lines


def ensure_converted(paths: list[Path]) -> None:
    """변환본이 없거나 원본이 바뀌었으면 STEP 02 변환기를 먼저 돌립니다."""
    with contextlib.redirect_stdout(io.StringIO()):
        conv.run(paths, CONVERTED)


def load_docs(folder: Path) -> list[Doc]:
    docs = []
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not p.name.startswith((".", "~$")))
    stems = {(p.parent, p.stem) for p in files if p.suffix.lower() in (".hwp", ".hwpx")}
    for src in files:
        if src.suffix.lower() == ".pdf" and (src.parent, src.stem) in stems:
            continue  # 같은 공고문의 HWP·PDF가 함께 오면 표 복원이 정확한 HWP만 씀(근거 중복 방지)
        md = conv._out_path(src, CONVERTED)
        if not md.exists():
            continue
        meta, lines = _strip_front(md.read_text(encoding="utf-8"))
        if meta.get("quality") == "failed":
            continue
        # macOS는 한글 파일명을 NFD로 저장함. 비교('/인력/' 제외 등)가 어긋나지 않게 NFC로 맞춤
        nfc = lambda x: unicodedata.normalize("NFC", x)
        docs.append(Doc(nfc(src.name), nfc(conv._rel(src)), nfc(conv._rel(md)), lines))
    return docs


def find(docs: list[Doc], pattern: str, lines_of=None) -> list[Evidence]:
    rx = re.compile(pattern)
    out = []
    for d in docs:
        rng = lines_of(d) if lines_of else range(len(d.lines))
        for i in rng:
            if rx.search(d.lines[i]):
                out.append(Evidence(d.name, i + 1, d.lines[i], d.md))
    return out


def section_lines(doc: Doc, start_pattern: str) -> list[int]:
    """제목 줄이 start_pattern에 맞는 절의 줄 번호(0부터). 같은 주제의 하위 제목은 이어서 포함."""
    rx = re.compile(start_pattern)
    idx: list[int] = []
    i = 0
    while i < len(doc.lines):
        ln = doc.lines[i]
        if HEADING.match(ln) and rx.search(ln):
            j = i + 1
            while j < len(doc.lines):
                nxt = doc.lines[j]
                if HEADING.match(nxt) and not rx.search(nxt):
                    break
                j += 1
            idx.extend(range(i, j))
            i = j
        else:
            i += 1
    return idx


def parse_date(s: str) -> dt.date | None:
    m = DATE.search(s)
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 회사 근거: STEP 00 DB(확정값) → 없으면 회사 원자료 변환본에서 후보 검색
# ---------------------------------------------------------------------------


class CompanyFacts:
    """STEP 00 DB 조회 창구. data/step00_facts.json 형식은 docs/step02_qualification.md 참고."""

    def __init__(self, path: Path | None):
        self.path = path if path and path.exists() else None
        self.facts = []
        if self.path:
            self.facts = json.loads(self.path.read_text(encoding="utf-8")).get("facts", [])

    @property
    def connected(self) -> bool:
        return self.path is not None

    def lookup(self, key: str) -> list[dict]:
        return [f for f in self.facts if f.get("key", "") == key or f.get("key", "").startswith(key + ".")]


class CompanyDocs:
    """DB가 없을 때 회사 원자료 변환본에서 근거 후보를 찾습니다(판정에는 쓰지 않음)."""

    def __init__(self):
        self.docs: list[Doc] = []
        if COMPANY_DOCS.exists():
            for d in load_docs(COMPANY_DOCS):
                if not any(d.source.startswith(f"data/{x}") for x in EXCLUDED_COMPANY_DIRS):
                    self.docs.append(d)

    def search(self, pattern: str, limit: int = 3, include_people: bool = False) -> list[Evidence]:
        """인력(이력서) 폴더는 개인정보가 있어 인력 관련 항목에서만 찾습니다(예: 회사 소재지에 강사 자택 주소가 걸리지 않게)."""
        docs = self.docs if include_people else [d for d in self.docs if "/인력/" not in d.source]
        hits = find(docs, pattern)
        hits = [h for h in hits if not h.quote.startswith("source:")]
        return hits[:limit]

    def files(self, folder: str) -> list[Doc]:
        return [d for d in self.docs if f"/{folder}/" in d.source]


def judge_with_db(c: Check, facts: CompanyFacts, key: str, basis_date: dt.date | None,
                  docs: CompanyDocs, fallback: str, owner: str, include_people: bool = False) -> None:
    """DB 확정값이 있으면 보유·유효성으로 판정, 없으면 원자료 후보만 붙이고 확인필요."""
    c.owner = owner
    if facts.connected:
        found = facts.lookup(key)
        if not found:  # DB에 아직 없는 항목은 원자료 후보라도 붙여 담당자가 확인할 수 있게
            hits = docs.search(fallback, include_people=include_people)
            c.company = [f"[원자료 후보] {h.file} L{h.line}: {h.short()}" for h in hits]
            c.status, c.reason = CHECK, f"STEP 00 DB에 '{key}' 항목이 없습니다. 보유 여부를 확인해 DB에 등록해야 합니다"
            return
        stale = []
        for f in found:
            vu = parse_date(str(f.get("valid_until") or "")) if f.get("valid_until") else None
            label = (f"{f.get('key')} = {f.get('value')} (출처 {f.get('source')}, 기준일 {f.get('as_of')}, "
                     f"유효기간 {f.get('valid_until') or '-'}, 버전 {f.get('version') or '-'}, 확정자 {f.get('confirmed_by') or '-'})")
            c.company.append(label)
            if f.get("status") != "확정":
                stale.append(f"{f.get('key')}: 상태 '{f.get('status')}'(확정 전)")
            elif vu and basis_date and vu < basis_date:
                stale.append(f"{f.get('key')}: 유효기간 {vu}가 기준일 {basis_date}보다 이릅니다")
        if stale:
            c.status, c.reason = STALE, "; ".join(stale)
        else:
            c.status, c.reason = OK, "STEP 00 DB 확정값으로 보유·유효성을 확인했습니다"
        return
    hits = docs.search(fallback, include_people=include_people)
    if hits:
        c.company = [f"[원자료 후보] {h.file} L{h.line}: {h.short()}" for h in hits]
        c.status = CHECK
        c.reason = "STEP 00 DB 미연동: 원자료에서 후보를 찾았지만 확정값이 아니므로 담당자 확인이 필요합니다"
    else:
        c.company = ["회사 자료에서 관련 문서를 찾지 못했습니다"]
        c.status = CHECK
        c.reason = "STEP 00 DB 미연동이고 회사 원자료에도 근거가 없습니다. 보유 여부부터 확인해야 합니다"


# ---------------------------------------------------------------------------
# 공고 기본 정보
# ---------------------------------------------------------------------------


API_SRC = "나라장터 API"


def api_ev(field: str, value) -> Evidence:
    return Evidence(API_SRC, 0, f"{field}: {value}")


def basic_info(docs: list[Doc], api: dict | None = None) -> dict:
    info = _basic_info_docs(docs)
    if not api:
        return info
    raw = api.get("raw", {})
    budget = raw.get("asignBdgtAmt") or raw.get("presmptPrce")
    fills = {
        "공고명": ("bidNtceNm", raw.get("bidNtceNm")),
        "공고번호": ("bidNtceNo", f"{raw.get('bidNtceNo', '')}-{raw.get('bidNtceOrd', '')}"),
        "사업금액": ("asignBdgtAmt/presmptPrce", f"{int(float(budget)):,}원" if budget else None),
        "계약방식": ("cntrctCnclsMthdNm/sucsfbidMthdNm", " / ".join(x for x in (raw.get("cntrctCnclsMthdNm"), raw.get("sucsfbidMthdNm")) if x)),
        "평가비율": ("techAbltEvlRt/bidPrceEvlRt",
                  f"기술 {raw['techAbltEvlRt']} : 가격 {raw['bidPrceEvlRt']}" if raw.get("techAbltEvlRt") and raw.get("bidPrceEvlRt") else None),
    }
    for k, (fld, val) in fills.items():
        if k not in info and val:
            info[k] = {"value": val, "evidence": asdict(api_ev(fld, val))}
    close = raw.get("bidClseDt")
    if close and parse_date(close):  # 마감은 API 값이 기준(공고문 일정표보다 정정 반영이 빠름)
        info["제출마감"] = {"value": close[:16], "date": parse_date(close).isoformat(), "evidence": asdict(api_ev("bidClseDt", close))}
    return info


def _basic_info_docs(docs: list[Doc]) -> dict:
    info: dict = {}

    def first(pattern: str, group: int = 1):
        for e in find(docs, pattern):
            m = re.search(pattern, e.quote)
            return m.group(group).strip(), e
        return None, None

    for key, pat in [
        ("공고명", r"(?:입찰명|사업명|공고명)\s*[:：]\s*(.+)"),
        ("공고번호", r"([가-힣]+\s*제?\s*\d{4}-\d+호)"),
        ("사업금액", r"(?:사업금액|추정가격|기초금액|사업예산|배정예산)\s*[:：]\s*(.+)"),
        ("사업기간", r"(?:사업기간|용역기간|계약기간)\s*[:：]\s*(.+)"),
        ("계약방식", r"(협상에\s*의한\s*계약|적격심사|최저가\s*낙찰|제한경쟁|일반경쟁입찰\([^)]*\))"),
    ]:
        val, ev = first(pat)
        if val:
            info[key] = {"value": val, "evidence": asdict(ev)}
    ratio = find(docs, r"기술\s*평가\s*\(?\d+\s*%?\)?.*가격\s*평가\s*\(?\d+")
    if ratio:
        m = re.search(r"기술\s*평가\s*\(?(\d+)\s*%?\)?.*가격\s*평가\s*\(?(\d+)", ratio[0].quote)
        info["평가비율"] = {"value": f"기술 {m.group(1)} : 가격 {m.group(2)}", "evidence": asdict(ratio[0])}
    for e in find(docs, r"제안서\s*(접수|제출)|입찰\s*등록|접수\s*마감|제출\s*마감"):
        d = parse_date(e.quote)
        if d:
            t = re.search(r"(\d{1,2}:\d{2})", e.quote)
            info["제출마감"] = {"value": f"{d.isoformat()}{' ' + t.group(1) if t else ''}",
                             "date": d.isoformat(), "evidence": asdict(e)}
            break
    return info


# ---------------------------------------------------------------------------
# 1차 검토: 참가자격
# ---------------------------------------------------------------------------

QUAL_SECTION = r"참가\s*자격|지원\s*자격|참여\s*자격|신청\s*자격"


def qual_lines(d: Doc) -> list[int]:
    return section_lines(d, QUAL_SECTION)


def first_stage(docs, facts, cdocs, basis, api: dict | None = None) -> list[Check]:
    checks = _first_stage_docs(docs, facts, cdocs, basis)
    if not api:
        return checks
    by = {c.id: c for c in checks}
    raw = api.get("raw", {})

    # Q3 업종·면허: 나라장터 면허제한 정보(구조화 데이터)를 공고 근거로 추가
    q3 = by["Q3"]
    lic = api.get("licenses") or []
    if lic:
        for it in lic:
            permit = f" (허용업종 {it['permsnIndstrytyList']})" if it.get("permsnIndstrytyList") else ""
            q3.notice.insert(0, api_ev("면허제한", f"{it.get('lcnsLmtNm', '')}{permit}"))
        judge_with_db(q3, facts, "자격.업종", basis, cdocs, r"업종|면허|SW\s*사업자", "경영지원팀")
        q3.reason = f"나라장터에 면허(업종) 제한 {len(lic)}건이 등록돼 있습니다. 회사 등록 업종과 맞는지 확인해야 합니다. " + q3.reason
    elif raw.get("indstrytyLmtYn") == "N" and q3.status == NA:
        q3.notice.insert(0, api_ev("indstrytyLmtYn(업종제한여부)", "N"))
        q3.reason = "나라장터 공고 정보상 업종(면허) 제한이 없습니다"
    elif raw.get("indstrytyLmtYn") == "Y" and not lic:
        q3.notice.insert(0, api_ev("indstrytyLmtYn(업종제한여부)", "Y"))
        q3.status, q3.owner = CHECK, "경영지원팀"
        q3.reason = "업종 제한이 있다고 표시돼 있지만 면허제한 목록을 받지 못했습니다. 나라장터 공고 화면에서 업종을 확인하세요"

    # Q5 지역 제한: 참가가능지역 정보
    q5 = by["Q5"]
    rgn = [it.get("prtcptPsblRgnNm") for it in (api.get("regions") or []) if it.get("prtcptPsblRgnNm")]
    if rgn and not all("전국" in r for r in rgn):
        q5.notice.insert(0, api_ev("참가가능지역", ", ".join(rgn)))
        judge_with_db(q5, facts, "자격.본사소재지", basis, cdocs, r"소재지|주소", "경영지원팀")
        q5.reason = f"참가가능지역이 {', '.join(rgn)}로 제한됩니다. 본사(또는 지사) 소재지를 확인해야 합니다. " + q5.reason
    elif q5.status == NA:
        q5.notice.insert(0, api_ev("참가가능지역", "제한 없음(목록 없음)" if not rgn else ", ".join(rgn)))
        q5.reason = "나라장터 공고 정보상 참가 지역 제한이 없습니다"

    # Q9 공동수급: 공동수급방식명
    q9 = by["Q9"]
    if raw.get("cmmnSpldmdMethdNm"):
        q9.notice.insert(0, api_ev("cmmnSpldmdMethdNm(공동수급구성방식)", raw["cmmnSpldmdMethdNm"]))
        if re.search(r"불허|단독", raw["cmmnSpldmdMethdNm"]):
            q9.status, q9.owner = INFO, "대표"
            q9.reason = ("공동수급 참여가 허용되지 않습니다(나라장터 공고 정보). 자격·실적·인력을 회사 단독으로 갖춰야 하며, "
                         "부족한 부분을 컨소시엄 파트너로 채울 수 없습니다")
        elif q9.status == NA:
            q9.status, q9.owner = INFO, "대표"
            q9.reason = (f"공동수급 방식: {raw['cmmnSpldmdMethdNm']}. 단독계약이면 자격·실적을 회사 단독으로 갖춰야 하고, "
                         "공동이행·분담이행이 허용되면 부족한 부분을 파트너로 채울 수 있는지 검토합니다")
    return checks


def _first_stage_docs(docs, facts, cdocs, basis) -> list[Check]:
    checks = []

    c = Check("Q1", "1차", "기본 자격(국가계약법 시행령 제12조)")
    c.notice = find(docs, r"시행령\s*제?\s*12조", qual_lines)
    if c.notice:
        judge_with_db(c, facts, "자격.사업자등록", basis, cdocs, r"사업자\s*등록", "경영지원팀")
        c.reason += ". 시행령 제12조 요건(사업자등록 등)은 사업자등록증·법인등기부등본으로 확인합니다"
    checks.append(c)

    c = Check("Q2", "1차", "부정당업자 제재 여부")
    c.notice = find(docs, r"부정당\s*업자|제76조|참가\s*자격을\s*제한|제재(당한|받고|를\s*받)", qual_lines)
    if c.notice:
        c.status, c.owner = CHECK, "경영지원팀"
        c.reason = "회사 자료로 판정할 수 없는 자기 확인 항목입니다. 입찰참가자격 제한(제재) 이력이 없는지 조달청 등에서 확인하세요"
    checks.append(c)

    c = Check("Q3", "1차", "업종·면허 제한")
    c.notice = find(docs, r"업종|면허|업태|SW\s*사업자|소프트웨어\s*사업자", qual_lines)
    if c.notice:
        judge_with_db(c, facts, "자격.업종", basis, cdocs, r"업종|면허|SW\s*사업자", "경영지원팀")
    checks.append(c)

    c = Check("Q4", "1차", "직접생산확인")
    c.notice = find(docs, r"직접\s*생산")
    if c.notice:
        judge_with_db(c, facts, "자격.직접생산확인", basis, cdocs, r"직접\s*생산", "경영지원팀")
    checks.append(c)

    c = Check("Q5", "1차", "지역 제한")
    c.notice = find(docs, r"소재지|주된\s*영업소|지역\s*제한|참가\s*가능\s*지역|지역\s*업체", qual_lines)
    if c.notice:
        judge_with_db(c, facts, "자격.본사소재지", basis, cdocs, r"본점|본사|소재지", "경영지원팀")
        region = next((m.group(1) for e in c.notice
                       for m in [re.search(r"소재지[^가-힣]*(?:가|이)\s*([가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도|시|군))", e.quote)] if m), None)
        if region:
            c.reason = (f"본점(또는 사업장) 소재지가 {region}에 있어야 참여할 수 있습니다. 충족 여부가 분명히 갈리는 조건이라, "
                        f"회사 본점이 {region}에 없으면 참여할 수 없습니다(미충족). " + c.reason)
    checks.append(c)

    c = Check("Q6", "1차", "실적 요건")
    c.notice = find(docs, r"실적", qual_lines)
    if c.notice:
        judge_with_db(c, facts, "실적", basis, cdocs, r"계약\s*금액|용역명", "경영지원팀")
        if any("유사" in e.quote for e in c.notice):
            c.inquiry = ("공고의 '유사 실적' 인정 범위(교육 운영 용역 포함 여부, 공동수급 실적 인정 비율, "
                         "기준 기간의 시작·끝 기준일)를 확인 부탁드립니다.")
            c.owner = "사업운영팀(발주처 질의) · 경영지원팀"
    checks.append(c)

    c = Check("Q7", "1차", "신용평가등급")
    c.notice = find(docs, r"신용\s*평가|신용\s*등급")
    if c.notice:
        judge_with_db(c, facts, "재무.신용평가등급", basis, cdocs, r"신용\s*(평가|등급)", "경영지원팀")
        if any(re.search(r"평점|정량", e.quote) for e in c.notice) or find(docs, r"e-\d"):
            c.reason += ". 이 공고는 신용평가등급이 정량평가 점수에도 들어갑니다(등급별 평점표 참고)"
        c.details = [asdict(e) for e in find(docs, r"e-\d|회사채등급|평\s*점")][:4]
    checks.append(c)

    c = Check("Q8", "1차", "인증·등록 요건")
    c.notice = [e for e in find(docs, r"인증|확인서|여성기업|벤처|사회적\s*기업|중소기업|소상공인|ISO|등록\s*업체", qual_lines)
                if not re.search(r"입찰\s*등록|입찰참가\s*자격이\s*등록", e.quote)]
    if c.notice:
        judge_with_db(c, facts, "인증", basis, cdocs, r"인증|확인서|인정서", "경영지원팀")
        if any(re.search(r"중소기업|소상공인", e.quote) for e in c.notice):
            c.reason = ("중소기업(소상공인) 확인서 소지가 참가자격입니다. 중소벤처기업부 발급 확인서의 유효기간을 확인하세요. " + c.reason)
    checks.append(c)

    c = Check("Q9", "1차", "공동수급(컨소시엄)")
    c.notice = find(docs, r"공동\s*수급|컨소시[엄움]|공동\s*도급|공동\s*계약|하도급")
    c.notice.sort(key=lambda e: not re.search(r"불허|불가|금지", e.quote))  # 불허 문구를 맨 앞에
    if c.notice:
        c.owner = "대표"
        if any(re.search(r"(공동|컨소시).{0,20}(불허|불가|금지)", e.quote) for e in c.notice):
            c.status = INFO
            c.reason = ("공동수급 참여가 허용되지 않습니다. 자격·실적·인력을 회사 단독으로 갖춰야 하며, "
                        "부족한 부분을 컨소시엄 파트너로 채울 수 없습니다")
        else:
            c.status = INFO
            c.reason = "공동수급 조건이 있습니다. 실적 인정 방식(지분율 등)을 공고문에서 확인하세요"
    checks.append(c)

    c = Check("Q10", "1차", "자격 문구가 가리키는 세부 요건")
    ref_rx = r"(아래|다음)의?\s*(사항|요건|조건)"
    refs = find(docs, ref_rx, qual_lines)
    for e in refs:
        m = re.search(ref_rx + r"[^.,]*", e.quote)
        phrase = m.group(0).strip() if m else e.short(60)
        doc = next(d for d in docs if d.name == e.file)
        sec = [i for i in qual_lines(doc) if i >= e.line]  # 해당 줄 다음부터 절 끝까지
        detail = [i for i in sec if re.match(r"^\s*(-|•|○|[①-⑳]|\d+\)|\(\d+\))", doc.lines[i])]
        c.notice.append(e)
        if not detail:
            c.status, c.owner = CHECK, "사업운영팀(발주처 질의)"
            c.reason = ("자격 문구가 '아래(다음)의 사항을 모두 충족'이라고 하지만, 같은 절에 세부 요건 목록이 보이지 않습니다. "
                        "빠진 요건(업종·실적·인증 등)이 있는지 발주처 확인이 필요합니다")
            name = basic_info(docs).get("공고명", {}).get("value", "본 입찰")
            c.inquiry = (f"「{name}」 제안요청서의 입찰참가자격에 '…{phrase}'라고 되어 있으나, 아래에 별도의 세부 참가자격이 기재되어 있지 않습니다. "
                         "국가계약법 시행령 제12조 요건 외에 추가로 갖추어야 할 참가자격(업종, 실적, 인증, 지역 등)이 있는지 확인 부탁드립니다.")
        elif c.status == NA:
            c.status, c.owner = INFO, "사업운영팀"
            c.reason = "자격 문구가 가리키는 세부 요건이 같은 절에 있습니다. 위 항목들에서 함께 검토했습니다"
    checks.append(c)
    return checks


# ---------------------------------------------------------------------------
# 2차 검토: 제출서류·인력·기타 조건
# ---------------------------------------------------------------------------

DOC_KEYWORDS = [  # 제출서류 이름 → (회사 자료 검색어, DB 키)
    (r"신용\s*평가", r"신용\s*(평가|등급)", "재무.신용평가등급"),
    (r"사업자\s*등록", r"사업자\s*등록", "자격.사업자등록"),
    (r"법인\s*등기", r"등기", "자격.법인등기부등본"),
    (r"국세|지방세|완납", r"완납", "자격.납세증명"),
    (r"인감", r"인감", "자격.인감증명"),
    (r"재직\s*증명", r"재직\s*증명", "인력.재직증명"),
    (r"보증\s*보험|보증서", r"보증\s*보험", "재무.보증보험"),
    (r"실적\s*증명", r"실적\s*증명", "실적"),
]


def parse_submission_items(docs: list[Doc]) -> list[tuple[str, Evidence, str]]:
    """제출서류 절의 ①②… 항목과 그 아래 '-' 하위 항목을 뽑습니다. (서류명, 근거, 상위 항목)"""
    items = []
    for d in docs:
        sec = section_lines(d, r"제출\s*서류|구비\s*서류|등록\s*서류|제출\s*목록")
        parent = ""
        for i in sec:
            ln = d.lines[i].strip()
            if ITEM_MARK.match(ln):
                parent = ln
                items.append((ln, Evidence(d.name, i + 1, ln, d.md), ""))
            elif ln.startswith("-") and parent:
                items.append((ln.lstrip("- ").strip(), Evidence(d.name, i + 1, ln, d.md), parent))
    return items


def classify_doc(name: str, forms: list[Doc], ev: Evidence | None = None) -> tuple[str, str]:
    """(구분, 준비 방법). forms는 서식이 들어 있을 수 있는 공고 문서(제출서식·첨부양식 파일 우선, 제안요청서 붙임 포함)."""
    if re.search(r"제안서(?!\s*평가)|가격\s*입찰서|견적서|산출\s*내역", name) and not re.search(r"붙임\s*\d", name):
        return "작성", "제안서·가격 서류: STEP 04에서 작성"
    issued = re.search(r"증명서|증명\s|등본|증권|확인서|등록증|완납|인감", name)
    if issued and not re.search(r"양식|서식", name):
        return "발급", ""
    if re.search(r"소정\s*양식|본\s*기관|서식|양식|서약서|동의서|신청서|확약서|각서|붙임\s*\d|현황", name):
        key = re.sub(r"^([①-⑳]|[가-하]\.)|\(.*?\)|\[.*?\]|\d+부|각|및|사본", " ", name).split()
        key = sorted((k for k in key if len(k) >= 3), key=len, reverse=True)  # 구체적인(긴) 단어부터
        for f in forms:
            form_file = re.search(r"서식|양식", f.name)
            for k in key:
                hits = [i for i, l in enumerate(f.lines)
                        if k in l.replace(" ", "") and not (ev and f.name == ev.file and i + 1 == ev.line)
                        and not l.startswith(("source:", "sha256:"))]
                if hits:  # 서식 파일은 첫 등장, 제안요청서 등은 마지막 등장(붙임 양식은 보통 문서 끝, 앞쪽은 목차)
                    hit = hits[0] if form_file else hits[-1]
                    return "서식", f"발주처 서식 작성 ({f.name} L{hit + 1}에 서식 있음)"
        return "서식", "발주처 서식 작성 (공고 문서에서 서식을 찾지 못함, 확인 필요)"
    if re.search(r"증명서|등본|증권|확인서|등록증|완납|인감", name):
        return "발급", ""
    return "기타", "준비 방법 확인 필요"


def second_stage(docs, facts, cdocs, basis) -> list[Check]:
    checks = []
    # 서식 위치 찾기: 제출서식·첨부양식 파일 먼저, 그다음 제안요청서(붙임 양식), 그 밖 문서
    forms = sorted(docs, key=lambda d: (0 if re.search(r"서식|양식", d.name) else 1 if re.search(r"제안\s*요청|과업", d.name) else 2))

    # D1 제출서류 준비 가능 여부
    c = Check("D1", "2차", "제출서류 준비 가능 여부")
    items = parse_submission_items(docs)
    need = []
    parents = {p for _, _, p in items if p}
    for name, ev, parent in items:
        kind, how = classify_doc(name, forms, ev)
        if name in parents and kind == "기타":
            kind, how = "묶음", "아래 세부 서류로 준비"
        row = {"서류": re.sub(r"^([①-⑳]|[가-하]\.)\s*", "", name), "구분": kind, "근거": ev.loc().replace("`", ""), "준비": how, "상태": ""}
        if kind == "발급":
            kw = next(((k, db) for p, k, db in DOC_KEYWORDS if re.search(p, name)), None)
            if facts.connected and kw:
                found = [f for f in facts.lookup(kw[1]) if f.get("status") == "확정"]
                valid = [f for f in found if not f.get("valid_until") or not basis
                         or (parse_date(str(f["valid_until"])) or dt.date.max) >= basis]
                if valid:
                    row["상태"] = "DB 보유(기준일 유효)"
                elif found:
                    row["상태"] = "DB 만료: 재발급 필요"
                else:
                    row["상태"] = "DB 없음/확정 전"
            elif kw:
                hits = cdocs.search(kw[0], limit=1)
                row["상태"] = f"원자료 후보: {hits[0].file}" if hits else "회사 자료에 없음"
            else:
                row["상태"] = "회사 자료에 없음"
            row["준비"] = "발급 기관에서 발급 (기준일 현재 유효한 것)"
            if row["상태"] in ("회사 자료에 없음", "DB 없음/확정 전", "DB 만료: 재발급 필요"):
                need.append(row["서류"])
        else:
            row["상태"] = "-"
        c.details.append(row)
        c.notice.append(ev)
    if items:
        c.owner = "경영지원팀"
        if need:
            c.status = CHECK
            c.reason = f"발급 서류 중 보유 근거가 없거나 기준일에 만료된 것이 {len(need)}건입니다: " + ", ".join(need)
        else:
            c.status = OK if facts.connected else CHECK
            c.reason = "발급 서류의 근거를 모두 찾았습니다" + ("" if facts.connected else "(원자료 기준, DB 확정 전)")
    checks.append(c)

    # D2 발급일·유효기간 조건
    c = Check("D2", "2차", "증빙 발급일·유효기간 조건")
    c.notice = find(docs, r"\d+\s*개월\s*이내\s*(에\s*)?발급|발급일|기준일\s*현재\s*유효")
    if c.notice:
        c.owner = "경영지원팀"
        months = [int(m.group(1)) for e in c.notice for m in [re.search(r"(\d+)\s*개월\s*이내", e.quote)] if m]
        proofs = cdocs.files("실적증명")
        for p in proofs:
            dates = [l for l in p.lines if re.search(r"발급", l)]
            c.company.append(f"[원자료] {p.name}: " + (f"발급일 표기 '{dates[0].strip()}'" if dates else "발급일 표기 없음"))
        c.status = CHECK
        c.reason = ("증빙은 입찰 기준일 현재 유효해야 합니다"
                    + (f". 실적증명서는 기준일로부터 {months[0]}개월 이내 발급분이어야 합니다" if months else "")
                    + (f" (기준일 {basis})" if basis else "")
                    + ". 보유 실적증명서에 발급일이 없으면 재발급이 필요할 수 있습니다(발주처 발급에 1주일 이상 걸리는 경우 있음)")
    checks.append(c)

    # D3 투입인력 요건
    c = Check("D3", "2차", "투입인력·강사 요건")
    c.notice = [e for e in find(docs, r"(투입|참여|수행|운영)\s*인력|강사|PM|총괄\s*책임|담당자\s*배치")
                if re.search(r"자격|경력|이상|보유|배치|한정|프로필|구성", e.quote)][:6]
    if c.notice:
        c.owner = "교육기획팀"
        quant = [e for e in c.notice if re.search(r"\d+\s*년\s*이상|자격증|기술사|박사|석사|\d+\s*명\s*이상", e.quote)]
        resumes = cdocs.files("인력")
        resumes = [d for d in resumes if re.search(r"이력|프로필", d.name)]
        c.company.append(f"[원자료] 이력서·강사 프로필 {len(resumes)}건: " + ", ".join(d.name for d in resumes))
        if quant:
            judge_with_db(c, facts, "인력", basis, cdocs, r"경력|자격", "교육기획팀", include_people=True)
            c.company.insert(0, f"[원자료] 이력서·강사 프로필 {len(resumes)}건")
            c.reason = "인력 정량 요건(경력 연수·자격 등)이 있습니다. 경력은 이력서 숫자가 아니라 공고일 기준으로 다시 계산해야 합니다. " + c.reason
        else:
            c.status = INFO
            c.reason = ("인력에 대한 정량 요건(경력 연수·자격증 등)은 보이지 않습니다. 배치·프로필 제출과 정성평가(수행 조직·인력의 적절성) 대상입니다. "
                        "강사 구성은 STEP 04-1에서 정합니다")
    checks.append(c)

    # D4 보증
    c = Check("D4", "2차", "입찰·계약 보증")
    c.notice = find(docs, r"보증\s*보험|보증금|보증서")[:4]
    if c.notice:
        c.status, c.owner = INFO, "경영지원팀"
        rate = next((m.group(0) for e in c.notice for m in [re.search(r"\d+\s*%", e.quote)] if m), "")
        c.reason = f"입찰보증({rate or '비율 공고 참고'})·계약보증 증권 발급이 필요합니다. 보증보험사 발급 일정을 마감 전에 잡으세요"
    checks.append(c)

    # D5 평가·발표 조건
    c = Check("D5", "2차", "평가 통과 기준·발표 조건")
    c.notice = find(docs, r"\d+\s*점.*미만.*제외|발표.*(한정|이내)|PT\).*한정|PT.*시간")[:4]
    if c.notice:
        c.status, c.owner = INFO, "사업운영팀"
        c.reason = "기술평가 최저 기준 점수와 발표(PT) 조건이 있습니다. 발표자 자격(직원 한정 등)을 미리 정하세요"
    checks.append(c)
    return checks


# ---------------------------------------------------------------------------
# 종합과 출력
# ---------------------------------------------------------------------------


def recommend(checks: list[Check]) -> str:
    st = [c.status for c in checks]
    if NG in st:
        return "참여 불가 추천"
    if CHECK in st or STALE in st:
        return "확인 후 참여 가능"
    return "참여 가능"


def render_md(info: dict, checks: list[Check], folder: Path, facts: CompanyFacts, rec: str, attach: dict | None = None) -> str:
    name = info.get("공고명", {}).get("value", folder.name)
    now = dt.datetime.now().isoformat(timespec="seconds")
    count = {s: sum(1 for c in checks if c.status == s) for s in (NG, CHECK, STALE, OK, INFO, NA)}
    L = [f"# 자격 검토표: {name}", ""]
    L.append(f"> 생성 {now} · 공고 자료 `{conv._rel(folder)}` · STEP 02 자격 검토 Agent")
    L.append("> 이 표는 대표의 참여 결정을 돕는 자료입니다. Agent는 참여 여부를 정하지 않습니다.")
    if not facts.connected:
        L.append("> ⚠ **STEP 00 DB 미연동**: 회사 값이 필요한 항목은 회사 원자료에서 찾은 후보만 보여 주고 `확인필요`로 두었습니다. "
                 "원자료 후보는 확정값이 아니므로 판정 근거로 쓰지 않았습니다.")
    deadline = info.get("제출마감", {}).get("date")
    if deadline and dt.date.fromisoformat(deadline) < dt.date.today():
        L.append(f"> ⚠ **제출 마감({deadline})이 이미 지났습니다.** 실제 참여는 불가능하며, 검토 연습·시연용으로만 쓰세요.")
    L += ["", "## 요약 (대표용)", ""]
    L.append(f"- 종합 추천: **{rec}**")
    L.append(f"- 판정: 미충족 {count[NG]} · 확인필요 {count[CHECK]} · DB 최신화 필요 {count[STALE]} · "
             f"충족 {count[OK]} · 유의 {count[INFO]} · 해당 없음 {count[NA]}")
    todo = [c for c in checks if c.status in (NG, CHECK, STALE)]
    if todo:
        L += ["", "**먼저 확인할 것**", ""]
        L += [f"{i}. [{c.id}] {c.name} — {c.status} · 담당 {c.owner or '-'}: {c.reason}" for i, c in enumerate(todo, 1)]
    notes = [c for c in checks if c.status == INFO]
    if notes:
        L += ["", "**참여 시 유의할 조건**", ""]
        L += [f"- [{c.id}] {c.name}: {c.reason}" for c in notes]
    L += ["", "**대표 결정** (대표가 직접 표시)", "", "- [ ] 참여  - [ ] 불참  - [ ] 보류", "- 사유:", "- 결정일·결정자:", ""]

    L += ["## 공고 기본 정보", "", "| 항목 | 값 | 근거 |", "|---|---|---|"]
    for k in ("공고명", "공고번호", "사업금액", "사업기간", "계약방식", "평가비율", "제출마감"):
        if k in info:
            e = Evidence(**info[k]["evidence"])
            L.append(f"| {k} | {conv._md_cell(info[k]['value'])} | {e.loc().replace('`', '')} |")
        else:
            L.append(f"| {k} | (공고에서 찾지 못함) | - |")
    L.append("")
    md_dir = OUTPUT_DIR / folder.name
    if attach:
        L += ["## 공고 원문 (나라장터에서 자동으로 받음)", "",
              f"- 공고 화면: {md_link('나라장터 공고 열기', attach.get('url'), md_dir)}", "",
              "| 출처 | 문서 구분 | 원본 파일(내 PC) | 변환본(텍스트) | 나라장터 내려받기 | 상태 |", "|---|---|---|---|---|---|"]
        for a in attach.get("ok", []):
            src = conv.PROJECT / a["local_path"]
            L.append(f"| {a.get('source', '')} | {a.get('doc_div', '')} | {md_link(src.name, src, md_dir)} | "
                     f"{md_link('텍스트', conv._out_path(src, conv.DEFAULT_OUT), md_dir)} | {md_link('내려받기', a.get('url'), md_dir)} | 받음 |")
        for a in attach.get("failed", []):
            L.append(f"| {a.get('source', '')} | {a.get('doc_div', '')} | {conv._md_cell(a.get('file_name') or '-')} | - | "
                     f"{md_link('내려받기', a.get('url'), md_dir)} | ⚠ 실패: {conv._md_cell(a.get('error', ''))} |")
        for err in attach.get("errors", []):
            L.append(f"| {conv._md_cell(err.split(':')[0])} | - | 목록 조회 실패 | ⚠ {conv._md_cell(err)} |")
        if attach.get("failed") or attach.get("errors"):
            L += ["", "> 받지 못한 첨부는 공고 화면에서 직접 내려받아 `" + conv._rel(folder) + "`에 넣고 다시 실행하세요."]
        L.append("")

    for stage, title in (("1차", "1차 검토: 참가자격"), ("2차", "2차 검토: 제출서류·인력·기타 조건")):
        group = [c for c in checks if c.stage == stage]
        L += [f"## {title}", "", "| # | 항목 | 판정 | 확인 담당 |", "|---|---|---|---|"]
        L += [f"| {c.id} | {c.name} | {c.status} | {c.owner or '-'} |" for c in group]
        L.append("")
        for c in group:
            L.append(f"### {c.id} {c.name} — {c.status}")
            L.append("")
            if c.notice:
                L.append("- 공고 근거:")
                L += [f"  - {e.loc()}: \"{e.short()}\"" for e in c.notice[:6]]
                if len(c.notice) > 6:
                    L.append(f"  - … 외 {len(c.notice) - 6}곳")
            else:
                L.append("- 공고 근거: 관련 문구를 찾지 못했습니다(문구 미발견). 공고문 표현이 다를 수 있으니 필요하면 원문을 확인하세요")
            if c.company:
                L.append("- 회사 근거:")
                L += [f"  - {x}" for x in c.company]
            if c.reason:
                L.append(f"- 판단: {c.reason}")
            if c.id == "D1" and c.details:
                L += ["", "| 서류 | 구분 | 준비 방법 | 회사 보유 | 근거 |", "|---|---|---|---|---|"]
                L += [f"| {conv._md_cell(r['서류'])} | {r['구분']} | {conv._md_cell(r['준비'])} | {conv._md_cell(r['상태'])} | {r['근거']} |"
                      for r in c.details]
            if c.id == "Q7" and c.details:
                L.append("- 등급별 평점(공고):")
                L += [f"  - {Evidence(**d).loc()}: {Evidence(**d).short(160)}" for d in c.details]
            L.append("")

    inq = [c for c in checks if c.inquiry]
    L += ["## 발주처 질의 문안 (초안)", ""]
    if inq:
        L.append("> 사업운영팀 매니저가 검토해 **직접** 보냅니다. Agent는 발송하지 않습니다.")
        L.append("")
        for i, c in enumerate(inq, 1):
            L += [f"**질의 {i}. {c.name}**", "", c.inquiry, ""]
    else:
        L += ["발주처에 물어볼 항목이 없습니다.", ""]
    L += ["## 이 표를 읽는 법", "",
          "- `충족`: STEP 00 DB 확정값으로 확인됨 · `미충족`: 확정값이 요건에 못 미침 · `확인필요`: 사람이 확인해야 판정 가능",
          "- `DB 최신화 필요`: DB 값이 확정 전이거나 기준일에 만료됨 · `유의`: 판정 대상은 아니지만 참여 시 지켜야 할 조건 · `해당 없음`: 공고에 관련 문구가 없음",
          "- 줄 번호(L)는 `data/converted/`의 변환본 기준입니다. 변환본 머리말에 원본 파일 경로가 있습니다.",
          "- `나라장터 API` 근거는 조달청 입찰공고정보서비스가 돌려준 값(필드명 표시)입니다.", ""]
    return "\n".join(L)


def review(folder: Path, facts_path: Path | None, api: dict | None = None, cdocs: "CompanyDocs | None" = None,
           attach: dict | None = None) -> tuple[dict, Path, Path]:
    folder = folder.resolve()
    ensure_converted([folder, COMPANY_DOCS])
    docs = load_docs(folder)
    if not docs and not api:
        raise SystemExit(f"공고 문서를 읽지 못했습니다: {folder}")
    facts = CompanyFacts(facts_path)
    cdocs = cdocs or CompanyDocs()
    info = basic_info(docs, api)
    basis = dt.date.fromisoformat(info["제출마감"]["date"]) if "제출마감" in info else None
    checks = first_stage(docs, facts, cdocs, basis, api) + second_stage(docs, facts, cdocs, basis)
    if not docs:  # 첨부를 하나도 읽지 못하면 공고문 기반 판정이 불가능 → 확인필요로 명시
        checks.insert(0, Check("A0", "1차", "공고문·제안요청서 확보", CHECK, [], [], "첨부를 받지 못했거나 변환에 실패해 공고 본문을 읽지 못했습니다. "
                                "아래 '해당 없음'은 확인하지 못했다는 뜻입니다. 공고 화면에서 첨부를 받아 다시 실행하세요", "사업운영팀"))
    rec = recommend(checks)

    out = OUTPUT_DIR / folder.name
    out.mkdir(parents=True, exist_ok=True)
    md_path, json_path = out / "step02_자격검토.md", out / "step02_자격검토.json"
    md_path.write_text(render_md(info, checks, folder, facts, rec, attach), encoding="utf-8")
    result = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "notice_folder": conv._rel(folder),
        "notice_docs": [{"file": d.name, "source": d.source, "converted": d.md} for d in docs],
        "step00_connected": facts.connected,
        "basis_date": basis.isoformat() if basis else None,
        "info": info,
        "api": {k: v for k, v in (api or {}).items() if k != "raw"},
        "attachments": {k: [{kk: str(vv) for kk, vv in a.items()} for a in v] if isinstance(v, list) else str(v)
                        for k, v in (attach or {}).items()},
        "recommendation": rec,
        "decision": {"value": None, "reason": None, "decided_by": None, "decided_at": None},
        "checks": [asdict(c) for c in checks],
    }
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result, md_path, json_path


# ---------------------------------------------------------------------------
# 나라장터 공고 연결: STEP 01 수집 공고 → 첨부 다운로드 → 변환 → 자격 검토
# ---------------------------------------------------------------------------


def review_notice(bid_no: str, client=None, con=None, cdocs=None, facts_path: Path | None = DEFAULT_FACTS) -> dict:
    """공고번호 하나를 끝까지 처리합니다. 결과: {bid_no, name, recommendation, md, attachments_ok, attachments_failed, error}"""
    import step01_bid_collector as s01

    own = con is None
    con = con or s01.connect()
    client = client or s01.G2BClient(s01.load_service_key())
    row = con.execute("SELECT * FROM notices WHERE bid_no=?", (bid_no,)).fetchone()
    if row is not None:
        raw, bid_ord, name, url = json.loads(row["raw"] or "{}"), row["bid_ord"], row["name"], row["url"]
    else:  # DB에 없으면 API로 공고를 찾아 씀(저장은 STEP 01 수집 때)
        items = s01.latest_per_notice(client.by_number(bid_no))
        if not items:
            raise SystemExit(f"나라장터에서 공고 {bid_no}를 찾지 못했습니다")
        raw = items[0]
        r = s01.to_row(raw)
        bid_ord, name, url = r["bid_ord"], r["name"], r["url"]

    api = {"raw": raw, "licenses": [], "regions": []}
    for key, op in (("licenses", "getBidPblancListInfoLicenseLimit02"), ("regions", "getBidPblancListInfoPrtcptPsblRgn02")):
        try:
            api[key] = client.fetch_all(op, {"inqryDiv": 2, "bidNtceNo": bid_no, "bidNtceOrd": bid_ord})
        except Exception as e:
            api[f"{key}_error"] = client.redact(str(e))

    att = conv.fetch_notice_attachments(con, client, bid_no, bid_ord, raw)
    att["url"] = url
    result, md_path, _ = review(att["folder"], facts_path, api=api, cdocs=cdocs, attach=att)
    rfp, rfp_md, brief = preview_rfp(att["folder"], api, result) if att["ok"] else (None, None, None)

    ts = dt.datetime.now().isoformat(timespec="seconds")
    if row is not None:
        new_status = "대표 검토 대기" if att["ok"] else row["status"]
        con.execute("UPDATE notices SET status=?, review_path=?, review_rec=?, rfp_path=? WHERE bid_no=?",
                    (new_status, conv._rel(md_path), result["recommendation"] + ("" if att["ok"] else " (첨부 확보 실패)"),
                     conv._rel(rfp_md) if rfp_md else None, bid_no))
        if new_status != row["status"]:
            con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                        (bid_no, ts, "상태", row["status"], new_status))
        con.commit()
    if att["ok"]:
        s01.notify("review_ready", "대표", f"[참여 결정 요청] {name} ({bid_no}): 자격 {result['recommendation']} — "
                   f"{conv._rel(brief or md_path)} 를 보고 참여/불참/보류를 정해 주세요", dedupe=f"review:{bid_no}-{bid_ord}")
    if own:
        con.close()
    return {"bid_no": bid_no, "name": name, "url": url, "recommendation": result["recommendation"], "md": md_path,
            "rfp": rfp_md, "brief": brief, "eval_ok": bool(rfp and rfp["evaluation"]["total"] and not rfp["evaluation"]["notes"]),
            "questions": len(rfp["questions"]) if rfp else 0,
            "attachments_ok": len(att["ok"]), "attachments_failed": len(att["failed"]) + len(att["errors"]),
            "todo": sum(1 for c in result["checks"] if c["status"] in (CHECK, STALE, NG))}


def preview_rfp(folder: Path, api: dict | None, review_result: dict):
    """대표 결정 전: STEP 03 ①~⑦ 추출 + 공고 요약. 실패해도 자격 검토는 그대로 남깁니다."""
    import step03_rfp_analyzer as s03
    try:
        rfp, rfp_md = s03.analyze(folder, api)
    except (Exception, SystemExit) as e:
        print(f"  ⚠ RFP 추출 실패({folder.name}): {e}")
        rfp, rfp_md = None, None
    brief = s03.write_notice_summary(OUTPUT_DIR / folder.name, rfp, review_result)
    return rfp, rfp_md, brief


def review_pending(bid_nos: list[str] | None = None, grades: str = "AB", limit: int = 20, log=print) -> list[dict]:
    """아직 자격 검토 전인 A·B 공고(마감 전)를 우선순위순으로 처리합니다. bid_nos를 주면 그 공고만."""
    import step01_bid_collector as s01

    con = s01.connect()
    client = s01.G2BClient(s01.load_service_key())
    if bid_nos is None:
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        g = list(grades.upper())
        bid_nos = [r["bid_no"] for r in con.execute(
            f"SELECT bid_no FROM notices WHERE status='수집됨' AND grade IN ({','.join('?' * len(g))}) "
            "AND (review_path IS NULL OR review_path='') AND bid_clse_dt >= ? ORDER BY priority DESC LIMIT ?",
            (*g, now, limit)).fetchall()]
    ensure_converted([COMPANY_DOCS])
    cdocs = CompanyDocs()
    out = []
    for no in bid_nos:
        try:
            r = review_notice(no, client=client, con=con, cdocs=cdocs)
            log(f"  [{r['recommendation']}] {no} {r['name'][:50]} · 첨부 {r['attachments_ok']}건"
                + (f"(실패 {r['attachments_failed']})" if r["attachments_failed"] else "")
                + f" → {conv._rel(r['brief']) if r.get('brief') else conv._rel(r['md'])}")
        except (Exception, SystemExit) as e:
            r = {"bid_no": no, "name": "", "error": client.redact(str(e))}
            log(f"  [오류] {no}: {r['error']}")
        out.append(r)
    con.close()
    return out


# ---------------------------------------------------------------------------
# 대표 참여 결정 기록 (사람이 결정, Agent는 기록과 다음 단계 시작만)
# ---------------------------------------------------------------------------

DECISIONS = {"참여": "참여 확정", "불참": "불참", "보류": "보류"}


def mark_decision_md(md_text: str, value: str, by: str, when: str, reason: str) -> str:
    """검토표의 '대표 결정' 칸을 채웁니다."""
    boxes = "  ".join(f"- [{'x' if v == value else ' '}] {v}" for v in DECISIONS)
    md_text = re.sub(r"- \[[ x]\] 참여\s+- \[[ x]\] 불참\s+- \[[ x]\] 보류", boxes, md_text)
    md_text = re.sub(r"- 사유:.*", f"- 사유: {reason or '-'}", md_text)
    return re.sub(r"- 결정일·결정자:.*", f"- 결정일·결정자: {when} · {by}", md_text)


def decide(target: str, value: str, by: str, reason: str = "") -> dict:
    """대표의 참여/불참/보류 결정을 검토표·DB에 기록하고, '참여'면 STEP 03 RFP 분석을 시작합니다."""
    if value not in DECISIONS:
        raise SystemExit(f"결정은 {', '.join(DECISIONS)} 중 하나여야 합니다")
    if not by.strip():
        raise SystemExit("결정자(--by)를 적어 주세요. 참여 결정은 대표가 합니다")
    when = dt.datetime.now().isoformat(timespec="seconds")
    is_bid = bool(re.fullmatch(r"R\d{2}[A-Z]{2}\d{6,}", target))
    if is_bid:
        import step01_bid_collector as s01
        con = s01.connect()
        row = con.execute("SELECT * FROM notices WHERE bid_no=?", (target,)).fetchone()
        if row is None or not row["review_path"]:
            raise SystemExit(f"공고 {target}의 자격 검토표가 없습니다. --bid {target}로 먼저 검토하세요")
        md_path = conv.PROJECT / row["review_path"]
    else:
        md_path = OUTPUT_DIR / Path(target).name / "step02_자격검토.md"
        if not md_path.exists():
            raise SystemExit(f"자격 검토표가 없습니다: {conv._rel(md_path)}. 먼저 자격 검토를 실행하세요")
    json_path = md_path.with_suffix(".json")
    rec = {"value": value, "reason": reason, "decided_by": by, "decided_at": when}
    if json_path.exists():
        data = json.loads(json_path.read_text(encoding="utf-8"))
        data["decision"] = rec
        json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(mark_decision_md(md_path.read_text(encoding="utf-8"), value, by, when, reason), encoding="utf-8")
    brief = md_path.parent / "공고요약.md"
    if brief.exists():
        brief.write_text(mark_decision_md(brief.read_text(encoding="utf-8"), value, by, when, reason), encoding="utf-8")
    out = {"target": target, "decision": rec, "review": conv._rel(md_path), "rfp": None}
    if is_bid:
        con.execute("UPDATE notices SET status=?, decision=? WHERE bid_no=?",
                    (DECISIONS[value], json.dumps(rec, ensure_ascii=False), target))
        con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                    (target, when, "상태", row["status"], f"{DECISIONS[value]} ({by})"))
        con.commit()
        con.close()
    direct = None if is_bid else re.fullmatch(r"D\d{8}-\d{2}", Path(target).name)
    if direct:  # 링크로 직접 추가한 공고(step01_direct_add)는 폴더로 결정하지만 공고 DB 상태도 함께 바꿈
        import step01_bid_collector as s01
        con = s01.connect()
        prev = con.execute("SELECT status FROM notices WHERE bid_no=?", (direct.group(0),)).fetchone()
        if prev:
            con.execute("UPDATE notices SET status=?, decision=? WHERE bid_no=?",
                        (DECISIONS[value], json.dumps(rec, ensure_ascii=False), direct.group(0)))
            con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                        (direct.group(0), when, "상태", prev["status"], f"{DECISIONS[value]} ({by})"))
            con.commit()
        con.close()
    if value == "참여":  # 대표 승인 → STEP 03 ⑧ 담당자별 요청 생성·알림
        import step03_rfp_analyzer as s03
        _, rfp_md = s03.issue_requests(target)
        out["rfp"] = conv._rel(rfp_md)
    return out


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "decide":
        dp = argparse.ArgumentParser(prog="step02_qualification.py decide", description="대표 참여 결정 기록(참여면 STEP 03 시작)")
        dp.add_argument("target", help="나라장터 공고번호 또는 공고 폴더")
        dp.add_argument("value", choices=list(DECISIONS), help="참여 / 불참 / 보류")
        dp.add_argument("--by", required=True, help="결정자 (대표)")
        dp.add_argument("--reason", default="", help="사유")
        a = dp.parse_args(argv[1:])
        r = decide(a.target, a.value, a.by, a.reason)
        print(f"{a.target}: {a.value} ({a.by}) 기록 → {r['review']}")
        if r["rfp"]:
            print(f"STEP 03 ⑧ 담당자별 요청 생성·알림 완료 → {r['rfp']}")
        return 0
    ap = argparse.ArgumentParser(description="STEP 02 자격 검토: 공고 참가자격을 회사 근거와 대조 (대표 결정 기록은 'decide' 하위 명령)")
    ap.add_argument("folder", type=Path, nargs="?", help="공고 자료 폴더 (예: data/01_예시공고). 나라장터 공고는 --bid/--pending")
    ap.add_argument("--bid", nargs="+", help="나라장터 공고번호: 첨부를 받아 변환·검토 (예: --bid R26BK01852744)")
    ap.add_argument("--pending", action="store_true", help="STEP 01에서 모은 A·B 공고 중 검토 전·마감 전인 것을 우선순위순으로 처리")
    ap.add_argument("--grade", default="AB", help="--pending 대상 등급 (기본 AB)")
    ap.add_argument("--limit", type=int, default=10, help="--pending 최대 건수 (기본 10)")
    ap.add_argument("--facts", type=Path, default=DEFAULT_FACTS, help="STEP 00 확정값 파일 (기본: data/step00_facts.json)")
    args = ap.parse_args(argv)

    if args.bid or args.pending:
        res = review_pending(args.bid, args.grade, args.limit)
        print(f"\n처리 {len(res)}건 (오류 {sum(1 for r in res if r.get('error'))}건)")
        return 0
    if not args.folder:
        ap.error("공고 폴더, --bid, --pending 중 하나가 필요합니다")
    result, md_path, json_path = review(args.folder, args.facts)
    _, rfp_md, brief = preview_rfp(args.folder.resolve(), None, result)
    print(f"공고: {result['info'].get('공고명', {}).get('value', args.folder.name)}")
    print(f"STEP 00 DB: {'연동' if result['step00_connected'] else '미연동 (원자료 후보만 표시)'}")
    print(f"종합 추천: {result['recommendation']}")
    for c in result["checks"]:
        print(f"  [{c['id']:>3}] {c['status']:<8} {c['name']}")
    print(f"\n자격 검토표: {conv._rel(md_path)}")
    if rfp_md:
        print(f"RFP 분석서:  {conv._rel(rfp_md)} (대표 결정 전 추출본)")
    print(f"공고 요약: {conv._rel(brief)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
