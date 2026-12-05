"""STEP 04 공통: 공고 작업 폴더 · 진행 상태 · STEP 00 확정값 · 회사 자료 후보 · 공고일 기준 경력.

작업 폴더 (공고마다)
    data/output/<공고>/step04/
        status.json                 04-1 ~ 04-4 진행 상태(누가 언제 확정했는지, 버전, 최종 파일)
        tasks.json                  발주처 답변 등으로 생긴 추가 업무
        04-1_커리큘럼/              A05 초안·확정본 · 최종/ (교육기획팀장이 올린 최종 파일)
        04-2_증빙서류/              A06 서류 판단·실적 집계·인력표 · 최종/ (경영지원팀장)
        04-3_제안서본문/            A07 전화 질의·차별화·목차별 초안 · 최종/ (사업운영팀 매니저)
        04-4_통합/                  A08 통합본(.md·.docx)·제출 규격 점검표

원칙
    - 회사 숫자·사실은 STEP 00 확정값(status=확정)만 판단에 씁니다. 없으면 회사 원자료를 '후보'로만 보여 줍니다.
    - 경력 연수는 이력서 숫자를 쓰지 않고 공고일 기준으로 다시 계산합니다.
    - 확정은 사람이 합니다(각 Agent의 confirm 명령, --by 필수).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step02_doc_converter as conv  # noqa: E402

OUTPUT_DIR = conv.DATA_DIR / "output"
CONVERTED_COMPANY = conv.DEFAULT_OUT / "03_회사자료"
CONVERTED_RESULTS = conv.DEFAULT_OUT / "04_결과자료"
FACTS_PATH = conv.DATA_DIR / "step00_facts.json"
STEP00_HANDOFF = conv.DATA_DIR / "step04" / "step00_handoff.jsonl"   # 확정본을 STEP 00에 넘기는 대기열(이 저장소는 DB를 직접 고치지 않음)
CONFIRMED_DIR = conv.DATA_DIR / "step04" / "확정본"                   # 제안에서 확정한 커리큘럼 등(다음 공고의 '최신 확정본' 후보)

PARTS = {
    "04-1": ("04-1_커리큘럼", "교육기획팀장", "A05 커리큘럼"),
    "04-2": ("04-2_증빙서류", "경영지원팀장", "A06 증빙·서류"),
    "04-3": ("04-3_제안서본문", "사업운영팀 매니저", "A07 제안서 작성"),
    "04-4": ("04-4_통합", "사업운영팀 매니저", "A08 제안서 통합"),
}
COMPANY_NAME = "러닝메이트랩"
MIN_PAGES = int(os.environ.get("PROPOSAL_MIN_PAGES") or 20)   # 회사 기준: 기술 제안서 본문은 최소 20쪽
_PG = r"\s*(?:쪽|페이지|매|pages?)"


def page_rule(spec: str) -> dict:
    """제안서 쪽수 기준. 최소 = 회사 기준(MIN_PAGES)과 RFP의 'N쪽 이상' 중 큰 값, 최대 = RFP의 'N쪽 이내'.
    RFP 최대가 회사 최소보다 작으면 RFP를 따릅니다(발주처 규격 우선)."""
    mx = re.search(r"(\d{1,3})" + _PG + r"\s*(?:이내|이하|까지|초과\s*불가)", spec or "", re.I)
    mn = re.search(r"(\d{1,3})" + _PG + r"\s*이상", spec or "", re.I)
    lo, hi = max(MIN_PAGES, int(mn.group(1)) if mn else 0), int(mx.group(1)) if mx else None
    note = ""
    if hi is not None and lo > hi:
        lo, note = hi, f"RFP 최대 {hi}쪽이 회사 기준 최소 {MIN_PAGES}쪽보다 작아 RFP를 따름"
    return {"min": lo, "max": hi, "note": note}


CHARS_PER_PAGE_11PT = 1600   # A4 한 쪽 글자 수(공백 · 표 기호 제외, 11pt 어림) — A08 통합의 쪽수 어림과 같음


def estimate_pages(text: str, chars_per_page: int = CHARS_PER_PAGE_11PT) -> int:
    chars = len(re.sub(r"\s+", "", re.sub(r"[|#*`>\-]", "", text or "")))
    return max(1, round(chars / chars_per_page)) if chars else 0


def notice_page_rule(n) -> dict:
    return page_rule(" / ".join(x.get("quote", "") for x in n.rfp.get("specs", {}).get("페이지 수", [])[:3]))


def page_ok(pages, rule: dict):
    if not pages:
        return None
    return pages >= rule["min"] and (rule["max"] is None or pages <= rule["max"])


def page_fix(pages, rule: dict) -> str:
    if not pages:
        return ""
    if pages < rule["min"]:
        return f"최소 {rule['min']}쪽 — {rule['min'] - pages}쪽 이상 더 쓰기(목차별 '작성할 내용' 칸의 사례 · 일정 · 방법론을 구체화)"
    if rule["max"] is not None and pages > rule["max"]:
        return f"{rule['max']}쪽 이내로 줄이기(표지·목차·증빙 제외 여부는 규정 확인)"
    return ""


# ---------------------------------------------------------------------------
# 공고 · 작업 폴더 · 상태
# ---------------------------------------------------------------------------

class Notice:
    """STEP 02·03 결과가 있는 공고 하나. target = 공고 폴더명(R…-000, D…, 01_예시공고) 또는 경로 또는 공고번호."""

    def __init__(self, target: str):
        name = Path(target).name
        if re.fullmatch(r"R\d{2}[A-Z]{2}\d{6,}", name):
            name += "-000"
        self.id = name
        self.out = OUTPUT_DIR / name
        rp = self.out / "step03_RFP분석.json"
        if not rp.exists():
            raise SystemExit(f"STEP 03 결과가 없습니다: {conv._rel(rp)}. STEP 02·03을 먼저 실행하세요")
        self.rfp = json.loads(rp.read_text(encoding="utf-8"))
        rv = self.out / "step02_자격검토.json"
        self.review = json.loads(rv.read_text(encoding="utf-8")) if rv.exists() else {}
        sp = self.out / "공고요약.json"
        self.summary = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        self.ws = self.out / "step04"
        self.name = self.summary.get("name") or self.rfp.get("name") or name
        info = self.rfp.get("info", {})
        self.deadline = _date((info.get("제출마감") or {}).get("value", ""))
        self.posted = self._posted()

    def _posted(self) -> dt.date | None:
        """공고일: DB(나라장터 게시일) → 공고문 → 오늘."""
        m = re.match(r"(R\d{2}[A-Z]{2}\d+)", self.id) or re.match(r"(D\d{8}-\d{2})$", self.id)
        if m:
            try:
                import step01_bid_collector as s01
                con = s01.connect()
                row = con.execute("SELECT bid_ntce_dt FROM notices WHERE bid_no=?", (m.group(1),)).fetchone()
                con.close()
                if row and row[0]:
                    return _date(row[0])
            except Exception:
                pass
        v = (self.rfp.get("info", {}).get("공고일") or {}).get("value", "")
        return _date(v) or dt.date.today()

    def part_dir(self, part: str) -> Path:
        d = self.ws / PARTS[part][0]
        d.mkdir(parents=True, exist_ok=True)
        (d / "최종").mkdir(exist_ok=True)
        return d

    # 진행 상태 ------------------------------------------------------------
    def status(self) -> dict:
        p = self.ws / "status.json"
        st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        for k, (_, owner, agent) in PARTS.items():
            st.setdefault(k, {"status": "요청됨", "owner": owner, "agent": agent, "version": 0, "history": []})
        return st

    def set_status(self, part: str, status: str, by: str = "", **extra) -> dict:
        st = self.status()
        cur = st[part]
        cur["history"].append({"at": now(), "status": status, "by": by, **{k: v for k, v in extra.items() if k != "files"}})
        cur.update(status=status, updated_at=now(), **({"by": by} if by else {}), **extra)
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        return cur

    # 추가 업무(발주처 답변 반영 등) ----------------------------------------
    def add_task(self, persona: str, title: str, detail: str, origin: str, basis: list | None = None) -> bool:
        p = self.ws / "tasks.json"
        tasks = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        tid = f"{persona}:{origin}"
        if any(t["id"] == tid for t in tasks):
            return False
        tasks.append({"id": tid, "persona": persona, "title": title, "detail": detail, "basis": basis or [], "origin": origin,
                      "status": "todo", "at": now()})
        self.ws.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
        return True


def save_final_files(notice: Notice, part: str, files: list[Path]) -> list[str]:
    """담당자가 올린 최종 파일을 그 단계의 최종/ 폴더로 복사(파일명은 안전하게)."""
    dest = notice.part_dir(part) / "최종"
    out = []
    for f in files:
        f = Path(f)
        if not f.is_file():
            raise SystemExit(f"파일이 없습니다: {f}")
        target = dest / conv._safe_name(f.name, "최종파일")
        shutil.copy2(f, target)
        out.append(conv._rel(target))
    return out


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path: Path, data) -> Path:
    return write(path, json.dumps(data, ensure_ascii=False, indent=2))


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _date(s: str) -> dt.date | None:
    m = re.search(r"(20\d{2})[-.\s년]+(\d{1,2})[-.\s월]+(\d{1,2})", s or "")
    if not m:
        return None
    try:
        return dt.date(*map(int, m.groups()))
    except ValueError:
        return None


def notify(event: str, to: str, message: str, dedupe: str) -> None:
    import step01_bid_collector as s01
    s01.notify(event, to, message, dedupe=dedupe)


# ---------------------------------------------------------------------------
# STEP 00 확정값
# ---------------------------------------------------------------------------

class Facts:
    """data/step00_facts.json 의 확정값(status=확정)만 씁니다. 형식: docs/step02_qualification.md 'STEP 00 연동 계약'.
    STEP 04가 쓰는 키(1차안): 커리큘럼.<과정>, 인력.<이름>.(전문분야|경력시작|자격|강의경력|학력),
    실적.<고객>.<사업>(value: {고객, 사업명, 유형, 시작, 종료, 금액, 인원}), 서류.<서류명>(valid_until), 자격.*, 재무.*, 인증.*"""

    def __init__(self, path: Path | None = None):
        path = path or FACTS_PATH
        self.connected = path.exists()
        raw = json.loads(path.read_text(encoding="utf-8")).get("facts", []) if self.connected else []
        self.all = raw
        self.confirmed = [f for f in raw if f.get("status") == "확정"]

    def get(self, prefix: str) -> list[dict]:
        return [f for f in self.confirmed if f.get("key", "") == prefix or f.get("key", "").startswith(prefix + ".")]

    def value(self, key: str):
        hit = [f for f in self.confirmed if f.get("key") == key]
        return hit[0] if hit else None


def source_line(f: dict) -> str:
    """출처 5종: 출처 파일, 기준일, 유효기간, 버전, 확정자."""
    return (f"출처 {f.get('source') or '-'} · 기준일 {f.get('as_of') or '-'} · 유효기간 {f.get('valid_until') or '-'} · "
            f"v{f.get('version') or '-'} · 확정 {f.get('confirmed_by') or '-'}")


# ---------------------------------------------------------------------------
# 회사 원자료 후보 (STEP 00 미연동 때만, 판단에 쓰지 않음)
# ---------------------------------------------------------------------------

def _tables(md: str) -> list[list[list[str]]]:
    """Markdown 표들 → [표][행][칸]."""
    out, cur = [], []
    for ln in md.splitlines():
        if ln.startswith("|"):
            cells = [c.strip() for c in ln.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                continue
            cur.append(cells)
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _md(path: Path) -> str:
    t = path.read_text(encoding="utf-8")
    return re.sub(r"\A---.*?---\s*", "", t, flags=re.S)


def company_curricula() -> list[dict]:
    """커리큘럼 후보: 회사 자료의 '회차·주제·내용·시간' 표 + 이 저장소에서 확정한 커리큘럼(확정본/)."""
    out = []
    for p in sorted((CONVERTED_COMPANY / "커리큘럼").glob("*.md")) if (CONVERTED_COMPANY / "커리큘럼").exists() else []:
        text = _md(p)
        for tb in _tables(text):
            head = tb[0]
            if not {"주제", "시간"} <= set(head):
                continue
            rows = []
            for r in tb[1:]:
                d = dict(zip(head, r))
                h = re.sub(r"[^\d.]", "", d.get("시간", ""))
                if d.get("주제") and h:
                    rows.append({"회차": d.get("회차", ""), "주제": d["주제"], "내용": d.get("내용", ""), "시간": float(h)})
            if rows:
                title = next((ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith(("|", "#"))), "") or p.stem
                rev = re.search(r"(20\d{2})[-.](\d{1,2})\s*개정", text)
                out.append({"source": conv._rel(p).replace("data/converted/", "data/").removesuffix(".md"), "title": title[:60], "rows": rows,
                            "hours": sum(r["시간"] for r in rows), "revised": f"{rev.group(1)}-{int(rev.group(2)):02d}" if rev else "",
                            "confirmed": False, "kind": "회사 자료(후보)"})
    if CONFIRMED_DIR.exists():
        for p in sorted(CONFIRMED_DIR.glob("커리큘럼_*.json")):
            c = json.loads(p.read_text(encoding="utf-8"))
            out.append({"source": conv._rel(p), "title": c.get("title", p.stem), "rows": c["rows"], "hours": sum(r["시간"] for r in c["rows"]),
                        "revised": c.get("confirmed_at", "")[:7], "confirmed": True, "kind": f"제안 확정본 v{c.get('version')}(회사 자료 DB 반영 대기)",
                        "by": c.get("confirmed_by", "")})
    return out


def company_people() -> list[dict]:
    """인력 후보: 이력서 변환본의 '항목 | 값' 표. 개인정보(연락처·주소 등)는 읽지 않습니다."""
    keep = {"소속", "학력", "전문 분야", "주요 경력", "강의 경력", "자격", "자격증", "경력"}
    out = []
    d = CONVERTED_COMPANY / "인력"
    for p in sorted(d.glob("*.md")) if d.exists() else []:
        if "4대보험" in p.name:
            continue
        text = _md(p)
        name = (re.search(r"(?:이력서|강사\s*프로필|프로필)\s*[:：]\s*(\S+)", text) or re.search(r"([가-힣]{2,4})\s*(?:_|\s)?(?:이력서|강사프로필)", p.name)
                or re.search(r"이력서_([가-힣]{2,4})", p.name))
        info = {}
        for tb in _tables(text):
            for r in tb:
                if len(r) >= 2 and r[0] in keep:
                    info[r[0]] = r[1]
                elif len(r) >= 2 and len(tb[0]) == 2:
                    k = r[0]
                    if any(x in k for x in ("경력", "분야", "학력", "자격", "소속")) and not re.search(r"주소|연락|전화|메일|생년|주민", k):
                        info.setdefault(k, r[1])
        if not info:
            for k in keep:   # 표가 아닌 '항목: 값' 줄
                m = re.search(rf"{k}\s*[:：]\s*(.+)", text)
                if m:
                    info[k] = m.group(1).strip()
        start = career_start(" ".join(info.values()))
        out.append({"name": name.group(1) if name else p.stem, "source": conv._rel(p).replace("data/converted/", "data/").removesuffix(".md"),
                    "info": info, "career_start": start, "confirmed": False, "kind": "이력서(후보)"})
    return out


def company_records() -> list[dict]:
    """실적 후보: 수행실적 정리 엑셀의 기업·공공·대학 시트. 금액 단위·중복 의심을 함께 표시합니다."""
    p = CONVERTED_COMPANY / "수행실적_정리_v3.xlsx.md"
    if not p.exists():
        cands = sorted(CONVERTED_COMPANY.glob("수행실적*.md"))
        if not cands:
            return []
        p = cands[-1]
    text = _md(p)
    sheets = re.split(r"^## 시트:\s*", text, flags=re.M)[1:]
    out = []
    for sh in sheets:
        sheet = sh.splitlines()[0].strip()
        for tb in _tables(sh):
            head = tb[0]
            for r in tb[1:]:
                d = dict(zip(head, r))
                client = d.get("고객사") or d.get("발주기관") or d.get("대학") or ""
                title = d.get("사업명") or d.get("과업명") or d.get("프로그램") or ""
                if not client or not title or "가상" in client:
                    continue
                period = d.get("기간") or " ~ ".join(x for x in (d.get("시작"), d.get("종료")) if x) or d.get("연도", "")
                amt_raw = d.get("금액(원)") or d.get("계약금액(원)") or ""
                amount = int(re.sub(r"\D", "", amt_raw)) if re.sub(r"\D", "", amt_raw) else None
                if d.get("금액(천원)"):
                    amount = int(re.sub(r"\D", "", d["금액(천원)"]) or 0) * 1000
                flags = []
                if amount is not None and amount < 1_000_000:
                    flags.append("금액 단위 오류 의심")
                if "?" in (d.get("비고") or ""):
                    flags.append("중복 기재 의심")
                years = [int(y) for y in re.findall(r"(20\d{2})", period)]
                out.append({"sheet": sheet, "client": client, "title": title, "period": period, "end_year": max(years) if years else None,
                            "amount": amount, "people": d.get("인원", ""), "note": d.get("비고", ""), "flags": flags,
                            "type": {"공공": "공공", "대학": "대학"}.get(sheet, "기업"), "source": "data/03_회사자료/" + p.name.removesuffix(".md"),
                            "confirmed": False})
    return out


def facts_records(facts: Facts) -> list[dict]:
    """STEP 00 확정 실적 → 후보와 같은 모양."""
    out = []
    for f in facts.get("실적"):
        v = f.get("value") if isinstance(f.get("value"), dict) else {}
        if not v:
            continue
        years = [int(y) for y in re.findall(r"(20\d{2})", f"{v.get('시작', '')} {v.get('종료', '')}")]
        out.append({"sheet": v.get("유형", ""), "client": v.get("고객", ""), "title": v.get("사업명", ""), "period": f"{v.get('시작', '')} ~ {v.get('종료', '')}",
                    "end_year": max(years) if years else None, "amount": v.get("금액"), "people": v.get("인원", ""), "type": v.get("유형", ""),
                    "flags": [], "source": source_line(f), "key": f["key"], "confirmed": True})
    return out


def facts_people(facts: Facts) -> list[dict]:
    people = {}
    for f in facts.get("인력"):
        parts = f["key"].split(".")
        if len(parts) < 3:
            continue
        p = people.setdefault(parts[1], {"name": parts[1], "info": {}, "career_start": None, "confirmed": True, "kind": "회사 자료 DB 확정", "source": []})
        field = parts[2]
        p["info"][field] = str(f.get("value"))
        p["source"].append(source_line(f))
        if field == "경력시작":
            p["career_start"] = career_start(str(f.get("value")))
    for p in people.values():
        p["source"] = p["source"][0] if p["source"] else ""
    return list(people.values())


# ---------------------------------------------------------------------------
# 공고일 기준 경력
# ---------------------------------------------------------------------------

def career_start(text: str) -> dt.date | None:
    """'2018~', '(2018.03~)', '2016년 ~ 현재' 같은 표기에서 가장 이른 경력 시작."""
    found = []
    for m in re.finditer(r"(19\d{2}|20\d{2})(?:[.\-/년]\s*(\d{1,2}))?\s*월?\s*[~∼\-–]", text or ""):
        y, mo = int(m.group(1)), int(m.group(2) or 1)
        if 1 <= mo <= 12:
            found.append(dt.date(y, mo, 1))
    return min(found) if found else None


def years_at(start: dt.date | None, basis: dt.date) -> float | None:
    if not start:
        return None
    return round(max(0, (basis - start).days) / 365.25, 1)


# ---------------------------------------------------------------------------
# 글자 비교
# ---------------------------------------------------------------------------

STOP = set("및 등 의 를 을 이 가 은 는 에 으로 로 과 와 한 할 수 있는 하는 위한 대한 관련 통해 하여 해야 함 등을 운영 교육 과정 수행 제공".split())


def words(text: str) -> set[str]:
    toks = re.findall(r"[A-Za-z][A-Za-z0-9+#.]{1,}|[가-힣]{2,}", text or "")
    out = set()
    for t in toks:
        t = re.sub(r"(을|를|이|가|은|는|의|에|로|으로|과|와|및|에서|하는|하여|하고)$", "", t)
        if len(t) >= 2 and t not in STOP:
            out.add(t.lower())
    return out


def overlap(a: str, b: str) -> tuple[int, list[str]]:
    w = sorted(words(a) & words(b))
    return len(w), w


EDU_RE = re.compile(r"교육|강의|교안|커리큘럼|교육과정|실습|수료|강사|차시|회차|멘토링|과정")
PEOPLE_RE = re.compile(r"인력|강사|PM|책임자|투입|경력|자격증|학위|석사|박사|운영요원|운영인력|보조강사|멘토")


def is_edu(req: dict) -> bool:
    return "교육" in req.get("categories", []) or bool(EDU_RE.search(req["text"]))


def is_people(req: dict) -> bool:
    return "인력" in req.get("categories", []) or bool(PEOPLE_RE.search(req["text"]))
