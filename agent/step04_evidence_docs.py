"""STEP 04-2 · A06 증빙·서류 Agent (담당: 경영지원팀장)

  1. 제출서류 재사용/발급 판단 — 유효기간이 남은 서류는 재사용, 만료·미보유만 발급
  2. 정량평가 대비 실적 집계 — 평가표 채점 구간(예: 10건 이상 5점)에 맞춰 STEP 00 확정값으로
  3. 참여인력 이력·재직증명 — 인력 요건 요구사항 기준, 공고일 기준 경력
  4. 서류·계약 문의 — 공고의 계약 담당 문의처로

판단(재사용·점수)은 STEP 00 확정값으로만 합니다. 미연동이면 회사 자료는 '후보'로 보여 주고 '확정 필요'로 남깁니다.

사용법
    python agent/step04_evidence_docs.py draft R26BK01850754-000
    python agent/step04_evidence_docs.py confirm R26BK01850754-000 --by 오은재 [--file 서류묶음.zip 실적표.xlsx]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

PART = "04-2"
# 서류명 → STEP 00 키, 회사 자료에서 찾을 파일 단어, 발급 소요(안내)
DOC_KEYS = [
    (r"사업자등록", "자격.사업자등록", r"사업자등록", "즉시(홈택스)"),
    (r"법인등기", "자격.법인등기부등본", r"등기", "즉시(인터넷등기소)"),
    (r"신용평가", "재무.신용평가등급", r"신용평가", "2~3일(신용평가사)"),
    (r"직접생산", "자격.직접생산확인", r"직접생산", "1~2주(중소기업중앙회)"),
    (r"중소기업\s*확인|중소기업확인서", "자격.중소기업", r"중소기업확인", "3~5일(중소벤처기업부)"),
    (r"납세|완납|국세|지방세", "자격.납세증명", r"납세|완납", "즉시(홈택스·위택스)"),
    (r"인감", "자격.인감증명", r"인감", "즉시(주민센터)"),
    (r"재직증명", "인력.재직증명", r"재직", "즉시(사내 발급)"),
    (r"보증보험|보증서|보증금", "재무.보증보험", r"보증", "1~2일(보증보험사)"),
    (r"4대\s*보험|가입자\s*명부", "인력.4대보험", r"4대보험", "즉시(4대보험 포털)"),
    (r"실적\s*증명", "실적", r"실적증명", "1~2주(발주처 발급)"),
    (r"벤처", "인증.벤처기업", r"벤처", "보유 확인"),
    (r"ISO|품질\s*인증", "인증.ISO9001", r"ISO", "보유 확인"),
    (r"연구소|연구개발전담", "인증.기업부설연구소", r"연구소", "보유 확인"),
]


def _company_files() -> list[str]:
    d = c.CONVERTED_COMPANY
    return [p.name.removesuffix(".md") for p in d.rglob("*.md")] if d.exists() else []


def judge_docs(n: c.Notice, facts: c.Facts) -> list[dict]:
    """1) 제출서류별 판단: 재사용 / 발급 필요 / 작성 필요 / 확인 필요."""
    files = _company_files()
    out = []
    for item in n.rfp.get("submission_checklist", []):
        if item["구분"] != "제출서류":
            continue
        name, kind = item["항목"], item["유형"]
        if kind == "기타" and len(name) < 8:
            continue
        row = {"name": name, "type": kind, "basis": item.get("근거", ""), "owner": "경영지원팀장"}
        if re.search(r"제안서|가격\s*입찰|견적|산출내역|발표\s*자료", name):
            row.update(decision="작성 필요", owner="사업운영팀 매니저", how="제안서 본문·가격 서류(04-3 · A08 통합)")
        elif kind == "서식":
            row.update(decision="작성 필요", how=item.get("준비") or "발주처 서식 작성")
        else:
            hit = next(((rx, key, frx, lead) for rx, key, frx, lead in DOC_KEYS if re.search(rx, name)), None)
            if not hit:
                row.update(decision="확인 필요", how=item.get("준비") or "준비 방법 확인")
            else:
                _, key, frx, lead = hit
                row["db_key"], row["lead"] = key, lead
                fs = facts.get(key)
                if fs:
                    f = fs[0]
                    vu = c._date(str(f.get("valid_until") or ""))
                    if vu and n.deadline and vu < n.deadline:
                        row.update(decision="발급 필요", how=f"회사 자료 DB 보유본이 제출 마감 전 만료({vu}) — 새로 발급 ({lead})", db=c.source_line(f))
                    else:
                        row.update(decision="재사용", how="회사 자료 DB 유효본 첨부", db=c.source_line(f))
                elif facts.connected:
                    row.update(decision="발급 필요", how=f"회사 자료 DB에 없음 — 발급 후 DB 등록 ({lead})")
                else:
                    cand = [f for f in files if re.search(frx, f)]
                    row.update(decision="확인 필요" if cand else "발급 필요",
                               how=(f"회사 자료 후보 {', '.join(cand[:2])} — 유효기간 확인 후 재사용 판단" if cand else f"보유 자료 없음 — 발급 ({lead})"),
                               candidates=cand[:3])
        out.append(row)
    return out


GENERIC = {"ai", "디지털", "대학", "공공기관", "기관", "역량강화", "역량", "용역", "분야", "또는", "기반", "인정", "확인", "가능", "자료", "기준", "특성상", "대상"}
AUDIENCE = {"교수": {"교수", "교원", "교직원"}, "교원": {"교원", "교수", "교사"}, "교직원": {"교직원", "교원"}, "공무원": {"공무원"},
            "재직자": {"재직자", "임직원", "직원"}, "대학생": {"대학생", "학생"}, "청년": {"청년"}}
BRACKET = [
    (re.compile(r"(\d+)\s*건\s*이상\s*[:：]?\s*(\d+(?:\.\d+)?)\s*점"), "ge"),
    (re.compile(r"(\d+)\s*건\s*[:：]\s*(\d+(?:\.\d+)?)\s*점"), "eq"),
    (re.compile(r"1\s*건\s*당\s*(\d+(?:\.\d+)?)\s*점"), "per"),
    (re.compile(r"없음\s*[:：]?\s*(\d+(?:\.\d+)?)\s*점"), "zero"),
]


def rubric(text: str) -> dict:
    """채점 구간: '6건 이상 6점, 1건당 1점, 없음 0점' · '2건 이상: 2점 / 1건: 1점'."""
    r = {"ge": [], "eq": {}, "per": None, "zero": 0.0}
    for rx, kind in BRACKET:
        for m in rx.finditer(text):
            if kind == "ge":
                r["ge"].append((int(m.group(1)), float(m.group(2))))
            elif kind == "eq":
                r["eq"][int(m.group(1))] = float(m.group(2))
            elif kind == "per":
                r["per"] = float(m.group(1))
            else:
                r["zero"] = float(m.group(1))
    return r


def score_for(r: dict, n: int, cap: float | None) -> float | None:
    if not (r["ge"] or r["eq"] or r["per"] is not None):
        return None
    best = r["zero"] if n == 0 else 0.0
    for k, pts in r["ge"]:
        if n >= k:
            best = max(best, pts)
    if n in r["eq"]:
        best = max(best, r["eq"][n])
    if r["per"] is not None and n > 0:
        best = max(best, min(n * r["per"], cap or n * r["per"]))
    return min(best, cap) if cap else best


def quant_records(n: c.Notice, facts: c.Facts) -> tuple[list[dict], list[str]]:
    """2) 정량평가 실적 집계: 평가 항목 문구 ↔ 실적(확정값 우선), 기간 조건(최근 N년), 채점 구간."""
    confirmed = c.facts_records(facts)
    pool = confirmed or c.company_records()
    warnings = []
    # 시트 간 같은 실적(고객·연월 같음) → 중복 집계 방지
    seen = {}
    for r in pool:
        k = (re.sub(r"\s", "", r["client"]), r["period"][:7])
        if k in seen and seen[k]["sheet"] != r["sheet"]:
            r["flags"] = r.get("flags", []) + [f"{seen[k]['sheet']} 시트와 중복 의심(금액 {seen[k]['amount']:,} vs {r['amount']:,})" if r["amount"] and seen[k]["amount"] else "시트 간 중복 의심"]
        seen.setdefault(k, r)
    for r in pool:
        for fl in r.get("flags", []):
            warnings.append(f"{r['client']} · {r['title']}: {fl}")
    out = []
    year = (n.deadline or dt.date.today()).year
    for e in n.rfp["evaluation"]["items"]:
        if e["kind"] != "정량" or not e.get("score"):
            continue
        text = e["name"] + " " + " ".join(e["details"])
        if not re.search(r"실적|수행|경험|건", text):
            out.append({"item": e["name"], "score": e["score"], "details": e["details"][:3], "kind": "실적 외 정량", "expected": None,
                        "note": "실적 건수가 아닌 정량 항목(예: 신용등급·인증) — 서류 판단과 회사 자료 DB 값으로 채점"})
            continue
        m = re.search(r"최근\s*(\d+)\s*년", text)
        since = year - int(m.group(1)) if m else None
        want = c.words(text) - {"실적", "최근", "건", "이상", "없음", "점", "건당", "유사", "수행"}
        specific = {w for w in want if w not in GENERIC}
        aud = {a for a in AUDIENCE if re.search(a, text)}
        aud_ok = set().union(*(AUDIENCE[a] for a in aud)) if aud else set()
        pub = bool(re.search(r"대학|공공|교원|교수|기관", text))
        matched = []
        for r in pool:
            if any("오류" in f or "중복" in f for f in r.get("flags", [])):
                continue
            if since and r["end_year"] and r["end_year"] < since:
                continue
            if pub and r["type"] == "기업":
                continue
            rec = f"{r['title']} {r['client']}"
            if aud_ok and not any(x in rec for x in aud_ok):   # 교육 대상이 정해진 실적(예: 교수 대상)은 대상이 맞아야 셈
                continue
            k, ws = c.overlap(rec, " ".join(specific or want))
            if k >= 1:
                matched.append({**{x: r[x] for x in ("client", "title", "period", "amount", "type", "confirmed")}, "words": ws[:5]})
        rb = rubric(text)
        exp = score_for(rb, len(matched), e["score"])
        out.append({"item": e["name"], "score": e["score"], "details": e["details"][:3], "since": since, "public_only": pub,
                    "rubric": {"ge": rb["ge"], "eq": rb["eq"], "per": rb["per"]}, "count": len(matched), "matched": matched[:12],
                    "expected": exp, "basis": "회사 자료 DB 확정값" if confirmed else "회사 자료 후보(확정 아님)"})
    return out, warnings


def personnel(n: c.Notice, facts: c.Facts) -> dict:
    """3) 참여인력: 인력 요건 요구사항 → 역할·인원·경력 조건, 후보와 공고일 기준 경력, 재직증명 대상."""
    import step03_rfp_analyzer as s03
    reqs = [r for r in n.rfp["requirements"] if c.is_people(r)]
    roles = s03._roles(reqs)
    conds = []
    for r in reqs:
        for m in re.finditer(r"경력\s*(\d{1,2})\s*년\s*이상", r["text"]):
            conds.append({"id": r["id"], "years": int(m.group(1)), "text": r["text"][:90]})
    people = c.facts_people(facts) or c.company_people()
    rows = []
    for p in people:
        yrs = c.years_at(p["career_start"], n.posted)
        role = p["info"].get("소속") or p["info"].get("소속·직위") or ""
        inside = c.COMPANY_NAME in role
        rows.append({"name": p["name"], "role": role, "inside": inside, "years": yrs,
                     "career_start": p["career_start"].isoformat() if p["career_start"] else "", "kind": p.get("kind", ""),
                     "confirmed": p["confirmed"], "need_employment_cert": inside,
                     "checks": [f"경력 {cd['years']}년 이상: " + ("충족" if yrs is not None and yrs >= cd["years"] else "확인 필요") for cd in conds]})
    return {"requirements": [{"id": r["id"], "text": r["text"]} for r in reqs], "roles": roles, "conditions": conds, "people": rows}


def contacts(n: c.Notice) -> list[dict]:
    """4) 서류·계약 문의처: 계약·입찰 담당 우선, 없으면 공고 문의처."""
    cs = n.rfp.get("contacts", [])
    pri = [x for x in cs if x["purpose"] == "계약·입찰"] or [x for x in cs if x.get("phone")] or cs
    return [{k: x.get(k, "") for k in ("purpose", "label", "org", "name", "title", "phone", "email")} for x in pri]


def draft(target: str) -> dict:
    n = c.Notice(target)
    facts = c.Facts()
    docs = judge_docs(n, facts)
    quant, warns = quant_records(n, facts)
    ppl = personnel(n, facts)
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "posted": n.posted.isoformat(),
         "deadline": n.deadline.isoformat() if n.deadline else "", "step00_connected": facts.connected,
         "documents": docs, "quant": quant, "record_warnings": warns, "personnel": ppl, "contacts": contacts(n)}
    d = n.part_dir(PART)
    c.write_json(d / "A06_증빙서류.json", R)
    c.write(d / "A06_증빙서류.md", render(R))
    if n.status()[PART]["status"] in ("요청됨", "작성 중"):
        n.set_status(PART, "작성 중", draft=c.conv._rel(d / "A06_증빙서류.md"))
    return R


def render(R: dict) -> str:
    from collections import Counter
    cnt = Counter(d["decision"] for d in R["documents"])
    L = [f"# 04-2 증빙·서류 — {R['name']}", "",
         f"> 증빙·서류 Agent · {R['generated_at']} · 공고일 {R['posted']} · 제출 마감 {R['deadline'] or '-'} · 회사 자료 DB {'연결됨' if R['step00_connected'] else '연결 전(회사 자료는 후보)'}",
         "> 확정은 경영지원팀장이 합니다: `python agent/step04_evidence_docs.py confirm " + R["notice"] + " --by 이름 --file 최종파일…`", "",
         f"## 1. 제출서류 재사용 / 발급 판단 — " + " · ".join(f"{k} {v}" for k, v in cnt.items()), "",
         "| 서류 | 유형 | 판단 | 준비 방법 | 담당 | 근거 |", "|---|---|---|---|---|---|"]
    L += [f"| {d['name'][:50]} | {d['type']} | **{d['decision']}** | {d.get('how', '')} | {d['owner']} | {d['basis']} |" for d in R["documents"]]
    if not R["documents"]:
        L.append("| 제출서류 목록을 찾지 못함 — 공고문 원문 확인 | | | | | |")
    L += ["", "## 2. 정량평가 대비 실적 집계", ""]
    for q in R["quant"]:
        L.append(f"### {q['item'][:60]} ({q['score']:g}점)")
        L.append("- 채점 기준: " + " / ".join(q["details"]))
        if q.get("kind"):
            L += [f"- {q['note']}", ""]
            continue
        cond = (f"최근 {R['deadline'][:4] and int(R['deadline'][:4]) - q['since'] if q.get('since') else '-'}년({q['since']}년 이후 종료)" if q.get("since") else "기간 조건 없음")
        L.append(f"- 조건: {cond}{' · 대학·공공 실적만' if q['public_only'] else ''} · 집계 근거: {q['basis']}")
        L.append(f"- 해당 실적 **{q['count']}건** → 예상 **{q['expected'] if q['expected'] is not None else '채점 구간 해석 필요'}{'점' if q['expected'] is not None else ''}** / {q['score']:g}점")
        L += [f"  - {m['client']} · {m['title']} ({m['period']}){'' if m['confirmed'] else ' [후보]'}" for m in q["matched"]]
        L.append("")
    if R["record_warnings"]:
        L += ["**실적 자료 확인 필요** (집계에서 뺌):", ""] + [f"- {w}" for w in R["record_warnings"]] + [""]
    if not R["step00_connected"]:
        L += ["> 위 건수·점수는 회사 자료 후보로 센 예상치입니다. 제안서에 쓰려면 회사 자료 DB에서 실적을 확정해야 합니다.", ""]
    P = R["personnel"]
    L += ["## 3. 참여인력 이력 · 재직증명 (경력은 공고일 기준)", "",
          "요구 인원(제안요청서): " + (" · ".join(f"{k} {v['n']}명{' 이상' if v['plus'] else ''}" for k, v in P["roles"].items()) or "인원 수 명시 없음"),
          "경력 조건(제안요청서): " + (" · ".join(f"“{x['text'][:50]}…”" for x in P["conditions"][:3]) or "명시 없음"), "",
          "| 이름 | 소속 | 경력(공고일 기준) | 재직증명 | 요건 확인 | 구분 |", "|---|---|---|---|---|---|"]
    for p in P["people"]:
        L.append(f"| {p['name']} | {p['role'] or '-'} | {str(p['years']) + '년 (' + p['career_start'][:7] + '~)' if p['years'] is not None else '경력 시작 확인 필요'} "
                 f"| {'필요(사내)' if p['need_employment_cert'] else '외부 — 위촉·참여 확약서'} | {'; '.join(p['checks']) or '-'} | {p['kind']} |")
    L += ["", "> 투입 인력은 커리큘럼 담당이 확정한 강사와 PM·운영 인력으로 정합니다. 이력서의 경력 연수는 쓰지 않습니다.", "",
          "## 4. 서류·계약 문의처", ""]
    L += [f"- {x['purpose']} · {x['org'] or ''} {x['name']} {x['title']} · {x['phone'] or '-'} · {x['email'] or '-'}".replace("  ", " ") for x in R["contacts"]] or ["- 공고에서 문의처를 찾지 못함 — 원문 확인"]
    L += ["", "## 확정", "", "발급 서류를 받아 올리고 실적표·인력 이력을 마무리하면 확정합니다. 확정되면 제안서 통합의 조건 하나가 채워집니다.", ""]
    return "\n".join(L)


def confirm(target: str, by: str, files: list[Path] | None = None) -> dict:
    if not by.strip():
        raise SystemExit("확정한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    if not (n.part_dir(PART) / "A06_증빙서류.json").exists():
        raise SystemExit("판단표가 없습니다. 먼저 draft를 실행하세요")
    saved = c.save_final_files(n, PART, files or [])
    st = n.status()[PART]
    cur = n.set_status(PART, "확정", by=by, version=st.get("version", 0) + 1, files=saved)
    c.notify("step04_confirmed", "사업운영팀 매니저", f"[증빙·서류 확정] {n.name} — 제출서류·실적·인력 자료 v{cur['version']} ({by})",
             dedupe=f"s04:{n.id}:04-2:v{cur['version']}")
    return cur


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A06 증빙·서류 Agent (04-2, 경영지원팀장)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft")
    d.add_argument("target")
    cf = sub.add_parser("confirm")
    cf.add_argument("target")
    cf.add_argument("--by", required=True)
    cf.add_argument("--file", nargs="*", type=Path, default=[])
    a = ap.parse_args(argv)
    if a.cmd == "draft":
        R = draft(a.target)
        from collections import Counter
        print(f"{R['name']}: 제출서류 {len(R['documents'])}건 ({dict(Counter(x['decision'] for x in R['documents']))}) · 정량 {len(R['quant'])}항목 · 인력 후보 {len(R['personnel']['people'])}명")
        for q in R["quant"]:
            if q.get("expected") is not None:
                print(f"  {q['item'][:30]}: {q['count']}건 → {q['expected']}/{q['score']:g}점 ({q['basis']})")
    else:
        cur = confirm(a.target, a.by, a.file)
        print(f"04-2 확정 v{cur['version']} ({a.by})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
