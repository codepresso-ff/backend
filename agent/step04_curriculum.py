"""STEP 04-1 · A05 커리큘럼 Agent (담당: 교육기획팀장)

  1. 같은 조건(대상·주제·시간)의 최신 확정 커리큘럼 찾기 — 교육 관련 요구사항 N건 기준
  2. 요구사항 맞춤 커리큘럼 초안 — 과업 수치(시간·회차·인원·주차) 반영
  3. 강사 후보 추천 — 과업과 가까운 수행 경험·자격, 경력은 공고일 기준으로 다시 계산
  4. 커리큘럼·강사 확정 → 확정본을 새 버전으로 저장 (사람이 확정: confirm --by)

STEP 00 확정값(커리큘럼.*, 인력.*)이 있으면 그것만 '확정'으로 쓰고, 없으면 회사 자료를 '후보'로만 보여 줍니다.

사용법
    python agent/step04_curriculum.py draft R26BK01850754-000
    python agent/step04_curriculum.py confirm R26BK01850754-000 --by 문가람 [--instructors 연서진,정다솔] [--file 커리큘럼_확정.xlsx]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

PART = "04-1"


def edu_requirements(n: c.Notice) -> list[dict]:
    return [r for r in n.rfp["requirements"] if c.is_edu(r)]


def targets(reqs: list[dict]) -> dict:
    """과업 수치: 총 시간 · 회차/차시 · 인원 · 주차 (요구사항 문장에서, 근거 ID 포함)."""
    out = {}

    def keep(k, val, rid, text):
        if k not in out or val > out[k]["value"]:
            out[k] = {"value": val, "basis": rid, "quote": text[:90]}

    for r in reqs:
        t = r["text"]
        for m in re.finditer(r"총\s*(\d[\d,]{0,4})\s*시간|(\d[\d,]{0,4})\s*시간\s*(?:이상|으로|과정|운영)", t):
            keep("hours", int((m.group(1) or m.group(2)).replace(",", "")), r["id"], t)
        for m in re.finditer(r"(\d{1,3})\s*(회차|차시|회|기수|차수)", t):
            if m.group(2) in ("회차", "차시", "회") and int(m.group(1)) < 200:
                keep("sessions", int(m.group(1)), r["id"], t)
            elif m.group(2) in ("차수", "기수"):
                keep("rounds", int(m.group(1)), r["id"], t)
        for m in re.finditer(r"(\d[\d,]{0,5})\s*명\s*(내외|이상|이내|규모)?", t):
            v = int(m.group(1).replace(",", ""))
            if 5 <= v <= 100000:
                keep("people", v, r["id"], t)
        for m in re.finditer(r"(\d{1,2})\s*주(?:간|차)?(?!년)", t):
            if 1 <= int(m.group(1)) <= 52:
                keep("weeks", int(m.group(1)), r["id"], t)
    return out


def find_similar(n: c.Notice, reqs: list[dict], facts: c.Facts, goal: dict) -> list[dict]:
    """1) 같은 조건의 최신 확정 커리큘럼: STEP 00 확정본 → 없으면 회사 자료·이전 제안 확정본(후보)."""
    req_text = " ".join(r["text"] for r in reqs) + " " + n.name
    pool = []
    for f in facts.get("커리큘럼"):
        v = f.get("value") if isinstance(f.get("value"), dict) else {}
        if v.get("rows"):
            pool.append({"source": c.source_line(f), "title": v.get("title", f["key"]), "rows": v["rows"],
                         "hours": sum(float(r.get("시간", 0)) for r in v["rows"]), "revised": f.get("as_of", ""), "confirmed": True,
                         "kind": "회사 자료 DB 확정본"})
    pool += c.company_curricula()
    hours = goal.get("hours", {}).get("value")
    for cu in pool:
        text = cu["title"] + " " + " ".join(f"{r['주제']} {r['내용']}" for r in cu["rows"])
        k, ws = c.overlap(text, req_text)
        h_score = 0 if not hours else max(0, 1 - abs(cu["hours"] - hours) / max(hours, 1))
        cu["match_words"] = ws[:10]
        cu["score"] = round(k + 3 * h_score + (5 if cu["confirmed"] else 0), 2)
    pool.sort(key=lambda x: (-x["score"], x["revised"]), reverse=False)
    pool.sort(key=lambda x: (x["score"], x["revised"]), reverse=True)
    # 같은 과정의 버전이 서로 다르면 표시(어느 게 최신 확정본인지 사람이 정해야 함)
    topics = {}
    for cu in pool:
        sig = tuple(sorted(r["주제"] for r in cu["rows"])[:4])
        topics.setdefault(sig[:2], []).append(cu)
    for group in topics.values():
        if len(group) > 1 and len({g["hours"] for g in group}) > 1:
            for g in group:
                g["conflict"] = f"비슷한 과정의 다른 버전 {len(group) - 1}개와 시간·회차가 다름 — 최신 확정본 확인 필요"
    return pool


def draft_rows(base: dict | None, reqs: list[dict], goal: dict) -> tuple[list[dict], list[str]]:
    """2) 초안: 기준 커리큘럼을 과업 시간에 맞게 늘리고, 기준에 없는 요구사항 주제를 회차로 더합니다(근거 ID 포함)."""
    notes = []
    rows = [dict(r, 근거=f"기준 커리큘럼 {r.get('회차', '')}회차") for r in (base["rows"] if base else [])]
    covered = " ".join(f"{r['주제']} {r['내용']}" for r in rows)
    extra = []
    for r in reqs:
        if re.search(r"운영\s*환경|강의실|장소|제출|보고|결과물|편집\s*가능|전자\s*파일|출결|만족도|식사|계정\s*개통|인수인계|승인", r["text"]):
            continue   # 운영·보고 조건은 커리큘럼 주제가 아님
        k, ws = c.overlap(r["text"], covered)
        topical = re.search(r"실습|프로젝트|멘토링|에이전트|RAG|보안|윤리|진단|평가|발표|코칭|특강|워크숍|자동화|데이터", r["text"])
        if topical and k == 0 and len(extra) < 6:
            label = topical.group(0)
            if not any(label in e["주제"] for e in extra):
                extra.append({"주제": f"{label} (요구사항 반영)", "내용": r["text"][:70], "시간": 0, "근거": "제안요청서 요구사항", "근거ID": r["id"]})
    rows += extra
    total = goal.get("hours", {}).get("value")
    if not rows:
        return [], ["기준 커리큘럼과 교육 요구사항을 찾지 못해 초안을 만들지 않았습니다"]
    if total:
        base_h = sum(r["시간"] for r in rows if r["시간"]) or 1
        free = total * 0.2 if extra else 0                     # 새 주제에 전체의 20%까지
        scale = (total - free) / base_h
        for r in rows:
            r["시간"] = round(r["시간"] * scale) if r["시간"] else 0
        if extra:
            each = max(1, round(free / len(extra)))
            for r in rows:
                if r["시간"] == 0:
                    r["시간"] = each
        diff = total - sum(r["시간"] for r in rows)
        rows[max(range(len(rows)), key=lambda i: rows[i]["시간"])]["시간"] += diff   # 반올림 차이는 가장 긴 회차에
        notes.append(f"총 {total}시간(제안요청서: “{goal['hours']['quote'][:50]}…”)에 맞춰 기준 커리큘럼 시간을 {scale:.1f}배로 조정")
        if scale > 3:
            notes.append(f"⚠ 기준 과정({base_h:g}시간)이 과업({total}시간)보다 훨씬 짧습니다. 시간만 늘린 초안이라 회차를 모듈 단위로 나눠 다시 짜야 합니다")
    else:
        for r in rows:
            r["시간"] = r["시간"] or 2
        notes.append("요구사항에 총 시간이 없어 기준 커리큘럼 시간을 그대로 두었습니다(새 주제는 2시간)")
    for i, r in enumerate(rows, 1):
        r["회차"] = i
    if "sessions" in goal and goal["sessions"]["value"] != len(rows):
        notes.append(f"요구 회차 {goal['sessions']['value']}회와 초안 {len(rows)}회차가 다름 — 회차 나누기·합치기 필요")
    for k, lab in (("rounds", "차수"), ("people", "인원"), ("weeks", "기간")):
        if k in goal:
            notes.append(f"{lab}: {goal[k]['value']}{'차수' if k == 'rounds' else '명' if k == 'people' else '주'} (제안요청서: “{goal[k]['quote'][:40]}…”) — 운영 계획에 반영")
    return rows, notes


def instructors(n: c.Notice, reqs: list[dict], facts: c.Facts, rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """3) 강사 후보: 과업·커리큘럼 주제와 가까운 전문 분야·강의 경력. 경력은 공고일 기준 재계산."""
    people = c.facts_people(facts) or c.company_people()
    need_text = " ".join(r["text"] for r in reqs) + " " + " ".join(f"{r['주제']} {r['내용']}" for r in rows)
    conds = []
    for r in n.rfp["requirements"]:
        if not c.is_people(r):
            continue
        for m in re.finditer(r"경력\s*(\d{1,2})\s*년\s*이상", r["text"]):
            conds.append({"kind": "경력", "value": int(m.group(1)), "basis": r["id"], "quote": r["text"][:80]})
        if re.search(r"석사|박사", r["text"]):
            conds.append({"kind": "학위", "value": "석사" if "석사" in r["text"] else "박사", "basis": r["id"], "quote": r["text"][:80]})
        if re.search(r"(교육|강의|연구)\s*(또는\s*연구\s*)?실적|경험을\s*보유", r["text"]):
            conds.append({"kind": "경험", "value": r["text"][:60], "basis": r["id"], "quote": r["text"][:80]})
    out = []
    for p in people:
        info = " ".join(p["info"].values())
        k, ws = c.overlap(info, need_text)
        yrs = c.years_at(p["career_start"], n.posted)
        checks = []
        for cd in conds:
            if cd["kind"] == "경력":
                checks.append(f"경력 {cd['value']}년 이상: " + ("충족" if yrs is not None and yrs >= cd["value"] else "미충족" if yrs is not None else "확인 필요"))
            elif cd["kind"] == "학위":
                checks.append(f"{cd['value']} 이상: " + ("충족" if re.search(r"석사|박사", info) else "확인 필요"))
        lecture = p["info"].get("강의 경력") or p["info"].get("강의경력") or ""
        out.append({"name": p["name"], "kind": p.get("kind", ""), "confirmed": p["confirmed"], "match": k, "match_words": ws[:8],
                    "field": p["info"].get("전문 분야") or p["info"].get("전문분야") or "", "lecture": lecture,
                    "role": p["info"].get("소속") or p["info"].get("소속·직위") or "",
                    "years": yrs, "career_start": p["career_start"].isoformat() if p["career_start"] else "", "checks": checks,
                    "score": k + (2 if lecture else 0) + (0.1 * (yrs or 0)), "source": p["source"]})
    out.sort(key=lambda x: -x["score"])
    return out, conds


def draft(target: str) -> dict:
    n = c.Notice(target)
    facts = c.Facts()
    reqs = edu_requirements(n)
    goal = targets(reqs)
    similar = find_similar(n, reqs, facts, goal)
    base = next((s for s in similar if s["confirmed"]), similar[0] if similar else None)
    rows, notes = draft_rows(base, reqs, goal)
    people, conds = instructors(n, reqs, facts, rows)
    roles = (n.summary.get("footer", {}).get("award", {}) or {}).get("roles", {})
    need = sum(v["n"] for k, v in roles.items() if k in ("강사", "보조강사")) or None
    result = {"generated_at": c.now(), "notice": n.id, "name": n.name, "posted": n.posted.isoformat(), "step00_connected": facts.connected,
              "edu_requirements": [{"id": r["id"], "text": r["text"]} for r in reqs], "targets": goal,
              "similar": [{k: s.get(k) for k in ("title", "kind", "source", "hours", "revised", "confirmed", "score", "match_words", "conflict")} for s in similar[:5]],
              "base": base and {"title": base["title"], "source": base["source"], "kind": base["kind"]},
              "draft": rows, "notes": notes, "instructor_conditions": conds, "instructors": people[:8], "instructors_needed": need,
              "roles": roles}
    d = n.part_dir(PART)
    c.write_json(d / "A05_커리큘럼초안.json", result)
    md = render(result)
    c.write(d / "A05_커리큘럼초안.md", md)
    st = n.status()[PART]
    if st["status"] in ("요청됨", "작성 중"):
        n.set_status(PART, "작성 중", draft=c.conv._rel(d / "A05_커리큘럼초안.md"))
    return result


def render(R: dict) -> str:
    g = R["targets"]
    L = [f"# 04-1 커리큘럼 초안 — {R['name']}", "",
         f"> 커리큘럼 Agent · {R['generated_at']} · 공고일 {R['posted']} · 회사 자료 DB {'연결됨' if R['step00_connected'] else '연결 전(회사 자료는 후보로만 표시)'}",
         "> 확정은 교육기획팀장이 합니다: `python agent/step04_curriculum.py confirm " + R["notice"] + " --by 이름 --instructors 이름,이름`", "",
         f"## 1. 같은 조건의 커리큘럼 (교육 관련 요구사항 {len(R['edu_requirements'])}건 기준)", "",
         "과업 수치(제안요청서): " + (" · ".join(f"{dict(hours='총 시간', sessions='회차', rounds='차수', people='인원', weeks='기간')[k]} {v['value']}" for k, v in g.items()) or "요구사항에서 찾지 못함"), "",
         "| 순위 | 커리큘럼 | 구분 | 총 시간 | 개정 | 맞는 단어 | 확인 |", "|---|---|---|---|---|---|---|"]
    for i, s in enumerate(R["similar"], 1):
        L.append(f"| {i} | {s['title']} | {s['kind']} | {s['hours']:g} | {s['revised'] or '-'} | {', '.join(s['match_words'][:6]) or '-'} | {s.get('conflict') or ('확정' if s['confirmed'] else '후보')} |")
    if not R["similar"]:
        L.append("| - | 비슷한 커리큘럼을 찾지 못함 | | | | | |")
    L += ["", f"## 2. 요구사항 맞춤 초안 (기준: {R['base']['title'] + ' · ' + R['base']['kind'] if R['base'] else '없음'})", "",
          "| 회차 | 주제 | 내용 | 시간 | 근거 |", "|---|---|---|---|---|"]
    L += [f"| {r['회차']} | {r['주제']} | {r['내용']} | {r['시간']:g} | {r['근거']} |" for r in R["draft"]]
    L += [f"| | **합계** | | **{sum(r['시간'] for r in R['draft']):g}** | |", ""] + [f"- {x}" for x in R["notes"]]
    need = R["instructors_needed"]
    L += ["", f"## 3. 강사 후보 (필요 인원 {need if need else 'RFP에 명시 없음'}) — 경력은 공고일({R['posted']}) 기준으로 다시 계산", ""]
    if R["instructor_conditions"]:
        L += ["강사 요건(제안요청서): " + " · ".join(f"“{x['quote'][:60]}”" for x in R["instructor_conditions"][:4]), ""]
    L += ["| 후보 | 구분 | 전문 분야 | 강의 경력 | 경력(공고일 기준) | 맞는 단어 | 요건 확인 |", "|---|---|---|---|---|---|---|"]
    for p in R["instructors"]:
        L.append(f"| {p['name']} | {p['kind']} | {p['field'] or '-'} | {p['lecture'] or '-'} | {str(p['years']) + '년 (' + p['career_start'][:7] + '~)' if p['years'] is not None else '경력 시작 확인 필요'} "
                 f"| {', '.join(p['match_words'][:5]) or '-'} | {'; '.join(p['checks']) or '-'} |")
    L += ["", "> 이력서에 적힌 경력 연수는 쓰지 않습니다. 후보는 회사 자료 DB에서 확정되기 전이라 제안서 숫자에 쓰려면 확정이 필요합니다.", "",
          "## 4. 확정", "", "커리큘럼(위 초안을 고친 최종 파일)과 강사 구성을 확정하면 새 버전으로 저장하고 회사 자료 DB 반영 대기열에 넘깁니다. 확정되면 제안서 통합의 조건 하나가 채워집니다.", ""]
    return "\n".join(L)


def confirm(target: str, by: str, instructors: list[str] | None = None, files: list[Path] | None = None) -> dict:
    """4) 교육기획팀장 확정 → 새 버전 저장(확정본/ · STEP 00 반영 대기열) · 상태 확정 · 매니저 알림."""
    if not by.strip():
        raise SystemExit("확정한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    dp = n.part_dir(PART) / "A05_커리큘럼초안.json"
    if not dp.exists():
        raise SystemExit("초안이 없습니다. 먼저 draft를 실행하세요")
    R = json.loads(dp.read_text(encoding="utf-8"))
    saved = c.save_final_files(n, PART, files or [])
    c.CONFIRMED_DIR.mkdir(parents=True, exist_ok=True)
    key = re.sub(r"[^\w가-힣]+", "_", n.name)[:40]
    prev = sorted(c.CONFIRMED_DIR.glob(f"커리큘럼_{key}_v*.json"))
    ver = len(prev) + 1
    names = instructors or [p["name"] for p in R["instructors"][: (R.get("instructors_needed") or 2)]]
    by_name = {p["name"]: p for p in R["instructors"]}
    unknown = [x for x in names if x not in by_name]
    if unknown:
        raise SystemExit(f"강사 후보에 없는 이름: {', '.join(unknown)} (후보: {', '.join(by_name)})")
    picked = [by_name[x] for x in names]   # 입력한 순서대로
    rec = {"title": f"{n.name} 커리큘럼", "notice": n.id, "version": ver, "rows": R["draft"], "instructors": picked,
           "confirmed_by": by, "confirmed_at": c.now(), "final_files": saved, "based_on": R.get("base")}
    path = c.write_json(c.CONFIRMED_DIR / f"커리큘럼_{key}_v{ver}.json", rec)
    c.write_json(n.part_dir(PART) / "A05_커리큘럼확정.json", rec)
    c.STEP00_HANDOFF.parent.mkdir(parents=True, exist_ok=True)
    with c.STEP00_HANDOFF.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": c.now(), "key": f"커리큘럼.{key}", "version": ver, "value": {"title": rec["title"], "rows": rec["rows"]},
                             "confirmed_by": by, "source": c.conv._rel(path), "status": "회사 자료 DB 반영 대기"}, ensure_ascii=False) + "\n")
    n.set_status(PART, "확정", by=by, version=ver, files=saved + [c.conv._rel(path)])
    c.notify("step04_confirmed", "사업운영팀 매니저", f"[커리큘럼 확정] {n.name} — 커리큘럼 v{ver} · 강사 {', '.join(names)} ({by})", dedupe=f"s04:{n.id}:04-1:v{ver}")
    return rec


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A05 커리큘럼 Agent (04-1, 교육기획팀장)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("draft", help="같은 조건 커리큘럼 찾기 · 맞춤 초안 · 강사 후보")
    d.add_argument("target")
    cf = sub.add_parser("confirm", help="커리큘럼·강사 확정 → 새 버전 저장")
    cf.add_argument("target")
    cf.add_argument("--by", required=True)
    cf.add_argument("--instructors", default="", help="확정 강사 이름(쉼표로 구분)")
    cf.add_argument("--file", nargs="*", type=Path, default=[], help="최종 커리큘럼 파일")
    a = ap.parse_args(argv)
    if a.cmd == "draft":
        R = draft(a.target)
        print(f"{R['name']}: 교육 요구사항 {len(R['edu_requirements'])}건 · 초안 {len(R['draft'])}회차 {sum(r['시간'] for r in R['draft']):g}시간 · 강사 후보 {len(R['instructors'])}명")
        print(f"→ {c.conv._rel(c.OUTPUT_DIR / R['notice'] / 'step04' / c.PARTS[PART][0] / 'A05_커리큘럼초안.md')}")
    else:
        rec = confirm(a.target, a.by, [x.strip() for x in a.instructors.split(",") if x.strip()], a.file)
        print(f"04-1 확정: v{rec['version']} · 강사 {', '.join(p['name'] for p in rec['instructors'])} ({rec['confirmed_by']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
