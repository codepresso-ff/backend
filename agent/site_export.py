"""사이트(대표 검토·담당자 업무) 데이터 내보내기

파이프라인 결과(STEP 01 공고 DB, STEP 02 자격 검토, STEP 03 RFP 추출)를 사이트가 읽는 JSON 하나로 묶습니다.
  - list:    제안 작성 추천 공고 목록(등급·추천도·근거·마감·상태)
  - details: 공고별 프로젝트 요약(대표 검토 요약 내용) + STEP 04 담당자별 할 일 초안 + 발주처 질의(전달 대상 포함)

공개 공고 정보와 그로부터 뽑은 값만 넣습니다. 회사 내부 자료(이력서·실적 원문 등)는 넣지 않습니다.
원문 링크는 나라장터 주소(공고 화면·첨부 내려받기)만 넣습니다(사이트에서 내 PC 경로는 열리지 않음).

사용법
    python agent/site_export.py            # data/site/site_data.json
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402
import wiki_coverage  # noqa: E402
from step03_rfp_analyzer import _pt as s03_pt  # noqa: E402  배점 None 안전 표시

PROJECT = s01.PROJECT
OUT = s01.DATA_DIR / "site" / "site_data.json"
OUTPUT = s01.DATA_DIR / "output"

PERSONAS = {
    "ceo": "대표",
    "biz": "사업운영팀 매니저",
    "edu": "교육기획팀장",
    "admin": "경영지원팀장",
}


def _route(categories: list[str], text: str) -> list[str]:
    """질의 답변을 받을 담당자(매니저는 항상 포함)."""
    out = ["biz"]
    blob = " ".join(categories) + " " + text
    if re.search(r"교육|강사|교안|과정|실습|수료|커리큘럼", blob):
        out.append("edu")
    if re.search(r"인력|실적|서류|증빙|재무|신용|이력|재직", blob):
        out.append("admin")
    return out


def _tasks(rfp: dict) -> list[dict]:
    """STEP 04 담당자별 Agent 할 일 초안(docs/step04_담당자별_agent.md)."""
    reqs = rfp["requirements"]
    edu = [r for r in reqs if "교육" in r["categories"]]
    ppl = [r for r in reqs if "인력" in r["categories"]]
    nums = [n for n, _ in Counter(n for r in reqs for n in r["numbers"]).most_common(12)]
    edu_nums = [n for n in nums if re.search(r"시간|회|명|차시|주|과정", n)]
    chk = [c for c in rfp["submission_checklist"] if c["구분"] == "제출서류"]
    issued = [c["항목"] for c in chk if c["유형"] == "발급"]
    forms = [c["항목"] for c in chk if c["유형"] == "서식"]
    ev = rfp["evaluation"]["items"]
    quant = [e for e in ev if e["kind"] == "정량"]
    big = sorted([e for e in ev if e.get("score") and e["kind"] != "정량" and "가격" not in " ".join(e["path"])],
                 key=lambda e: -(e["score"] or 0))[:3]
    contacts = rfp.get("contacts", [])
    con = [c for c in contacts if c["purpose"] == "계약·입찰"]
    qd = next((r["deadline"] for r in rfp.get("inquiry_rules", []) if r["deadline"]), "")
    specs = rfp.get("specs", {})
    unmapped = sum(1 for r in reqs if not r["toc"])
    fmt = lambda c: " ".join(x for x in (c["org"], c["name"], c["title"], c["phone"], c["email"]) if x)  # noqa: E731
    T = []

    def add(p, title, detail, basis=None):
        T.append({"id": f"{p}-{sum(1 for t in T if t['persona'] == p) + 1}", "persona": p, "title": title,
                  "detail": detail, "basis": basis or [], "status": "todo", "origin": "rfp"})

    add("edu", "같은 조건의 최신 확정 커리큘럼 찾기", f"교육 관련 요구사항 {len(edu)}건 기준으로 대상·주제·시간이 같은 확정본을 찾습니다.",
        [f"{r['id']} {r['text'][:60]}" for r in edu[:5]])
    add("edu", "요구사항 맞춤 커리큘럼 초안", "과업 수치를 반영한 초안: " + (", ".join(edu_nums) or "수치 없음"),
        [f"{r['id']} {r['text'][:60]}" for r in edu[5:10]])
    add("edu", "강사 후보 추천", "과업과 가까운 수행 경험·자격 기준. 경력은 이력서 숫자가 아니라 공고일 기준으로 다시 계산합니다.")
    add("edu", "커리큘럼·강사 확정", "확정본을 새 버전으로 저장합니다(사람이 확정).")

    add("admin", "제출서류 재사용/발급 판단", f"제출서류 {len(chk)}건 중 발급 {len(issued)}건, 서식 {len(forms)}건. 유효기간이 남은 서류는 재사용합니다.",
        issued[:8] + ([f"(서식) {x}" for x in forms[:4]]))
    add("admin", "정량평가 대비 실적 집계", "STEP 00 확정값으로 평가표 채점 구간에 맞춰 집계합니다." if quant else "정량평가 항목이 없습니다.",
        [f"{e['name'][:40]} {s03_pt(e['score'])} — {' / '.join(e['details'][:2])[:90]}" for e in quant])
    add("admin", "참여인력 이력·재직증명", f"인력 요건 {len(ppl)}건. 이력은 공고일 기준으로 작성합니다.", [f"{r['id']} {r['text'][:60]}" for r in ppl[:5]])
    if con:
        add("admin", "서류·계약 문의처 확인", "발급·계약 관련 문의는 공고의 계약 담당에게.", [fmt(c) for c in con])

    add("biz", "발주처 질의 발송", f"질의 초안 {len(rfp['questions'])}건" + (f", 질의 마감 {qd}" if qd else "") + ". 검토 후 직접 보냅니다.",
        [f"{q['id']} {q['type']}" for q in rfp["questions"]])
    add("biz", "차별화 방향 선택", "배점 큰 평가항목과 뒷받침 근거를 보고 정합니다(사람이 결정).",
        [f"{e['name'][:40]} {s03_pt(e['score'])}" for e in big])
    add("biz", "목차별 초안 작성", f"발주처 목차 {len(rfp['toc'])}항목 기준, 숫자는 DB 태그로만. 목차 미배정 요구사항 {unmapped}건 배치.")
    add("biz", "04-1·04-2 통합, 제출 규격 맞춤", "페이지 수·글자 크기·용량·블라인드 규격 점검.",
        [f"{k}: {v[0]['quote'][:70]}" for k, v in specs.items() if k in ("페이지 수", "글자 크기", "용량", "블라인드")])
    add("ceo", "제출 전 숫자·실적 확인 (STEP 06)", "STEP 05가 표시한 숫자만 모아 보여 줍니다. 제출 전 승인.")
    return T


def _questions(rfp: dict) -> list[dict]:
    reqs = {r["id"]: r for r in rfp["requirements"]}
    out = []
    for q in rfp["questions"]:
        rid = re.search(r"\((R\d{3})\)", q["why"])
        cats = reqs[rid.group(1)]["categories"] if rid and rid.group(1) in reqs else []
        out.append({"id": q["id"], "priority": q["priority"], "type": q["type"], "why": q["why"], "draft": q["draft"],
                    "to": q.get("to", ""), "route": _route(cats, q["why"] + " " + q["type"])})
    return out


def _basis(c: dict) -> str:
    ev = (c.get("notice") or [])[:1]
    if not ev:
        return ""
    e = ev[0]
    return (f"{e.get('file', '')} L{e.get('line', '')}: " if e.get("file") else "") + str(e.get("quote", ""))[:160]


def _detail(nid: str, folder: Path) -> dict | None:
    rv_p, rfp_p = folder / "step02_자격검토.json", folder / "step03_RFP분석.json"
    if not rfp_p.exists():
        return None
    rfp = json.loads(rfp_p.read_text(encoding="utf-8"))
    rv = json.loads(rv_p.read_text(encoding="utf-8")) if rv_p.exists() else {}
    ev = rfp["evaluation"]
    reqs = rfp["requirements"]
    toc = {t["id"]: t for t in rfp["toc"]}
    core = []
    for tid, n in Counter(r["toc"] for r in reqs if r["toc"]).most_common(5):
        t = toc.get(tid)
        if t:
            core.append({"title": (f"{t['parent']} > " if t["parent"] else "") + t["title"],
                         "guide": (t["guide"] or t.get("ctx") or [""])[0][:90], "reqs": n})
    sched = rfp.get("schedule", [])
    src = rfp.get("sources", {})
    return {
        "id": nid,
        "info": {k: v["value"] for k, v in rfp["info"].items()},
        "qualification": {
            "recommendation": rv.get("recommendation", ""),
            # 모든 항목(충족·해당 없음 포함). 화면이 상태별로 거름. basis: 공고문 근거 문구 1개
            "checks": [{"id": c["id"], "stage": c.get("stage", ""), "name": c["name"], "status": c["status"], "reason": c["reason"][:300],
                        "owner": c["owner"], "basis": _basis(c)} for c in rv.get("checks", [])],
        },
        "wiki": wiki_coverage.for_notice(rfp.get("name") or rfp["info"].get("공고명", {}).get("value", ""), rv.get("checks", [])),
        "work": {"core": core, "numbers": [n for n, _ in Counter(n for r in reqs for n in r["numbers"]).most_common(10)]},
        "evaluation": {"total": ev["total"], "notes": ev["notes"],
                       "items": [{"name": e["name"], "score": e["score"], "kind": e["kind"], "shared": e["shared"],
                                  "area": e.get("area_score"), "details": e["details"][:3]} for e in ev["items"]]},
        "burden": {"docs": sum(1 for c in rfp["submission_checklist"] if c["구분"] == "제출서류"),
                   "kinds": dict(Counter(c["유형"] for c in rfp["submission_checklist"] if c["구분"] == "제출서류")),
                   "reqs": len(reqs), "toc": len(rfp["toc"]), "questions": len(rfp["questions"])},
        "contacts": [{k: c[k] for k in ("id", "purpose", "label", "org", "name", "title", "phone", "email")} for c in rfp.get("contacts", [])],
        "inquiry": next((r for r in rfp.get("inquiry_rules", []) if r["deadline"]), (rfp.get("inquiry_rules") or [{}])[0]),
        "schedule": [{"구분": s["구분"], "일시": s["일시"]} for s in sched][:8],
        "links": {"notice": src.get("notice_url", ""),
                  "files": [{"name": f["name"], "url": f["url"], "doc_div": f["doc_div"]} for f in src.get("files", []) if f.get("url")]},
        "questions": _questions(rfp),
        "tasks": _tasks(rfp),
    }


def export(limit: int = 30) -> Path:
    con = s01.connect()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = con.execute("SELECT * FROM notices WHERE grade IN ('A','B') AND status IN ('수집됨','대표 검토 대기','참여 확정','작업 요청 완료') "
                       "AND (bid_clse_dt >= ? OR review_path IS NOT NULL) ORDER BY (review_path IS NOT NULL) DESC, priority DESC LIMIT ?",
                       (now, limit)).fetchall()
    items, details = [], {}
    for r in rows:
        nid = f"{r['bid_no']}-{r['bid_ord']}"
        d = _detail(nid, OUTPUT / nid)
        if d:
            details[nid] = d
        items.append({"id": nid, "bid_no": r["bid_no"], "name": r["name"], "org": r["dminstt"], "budget": r["budget"],
                      "deadline": (r["bid_clse_dt"] or "")[:16], "grade": r["grade"], "priority": r["priority"],
                      "priority_detail": r["priority_detail"], "fit": r["fit"], "lines": r["lines"], "evidence": r["matched"],
                      "caution": r["caution"], "url": r["url"], "status": r["status"], "has_detail": bool(d),
                      "recommendation": (d or {}).get("qualification", {}).get("recommendation", "")})
    con.close()
    # 시연 공고(대학 자체 입찰, 나라장터 밖): 파일로 올린 공고도 같은 흐름을 탄다는 것을 보여 줌
    ex = _detail("01_예시공고", OUTPUT / "01_예시공고")
    if ex:
        kw, st = s01.load_keywords(), s01.load_settings()
        cls = s01.classify(ex["info"].get("공고명", ""), "", kw, st["grades"])
        details["01_예시공고"] = ex
        items.insert(0, {"id": "01_예시공고", "bid_no": "", "name": ex["info"].get("공고명", "예시 공고"), "org": "단국대학교 천안캠퍼스 산학협력단",
                         "budget": 47200000, "deadline": ex["info"].get("제출마감", ""), "grade": cls["grade"], "priority": None,
                         "priority_detail": "시연 공고(파일 업로드, 나라장터 밖) — 마감 지남", "fit": cls["fit"], "lines": cls["lines"],
                         "evidence": cls["evidence"], "caution": cls["caution"], "url": "", "status": "대표 검토 대기", "has_detail": True,
                         "recommendation": ex["qualification"]["recommendation"], "sample": True})
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "personas": PERSONAS,
                               "list": items, "details": details}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return OUT


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    p = export()
    data = json.loads(p.read_text(encoding="utf-8"))
    print(f"내보냄: {p.relative_to(PROJECT).as_posix()} · 목록 {len(data['list'])}건 · 요약 {len(data['details'])}건 · {p.stat().st_size // 1024}KB")
