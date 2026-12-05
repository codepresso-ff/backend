"""STEP 04-3 · A07 제안서 작성 + 질의 Agent (담당: 사업운영팀 매니저)

  1. 발주처 질의 — 전화로 직접 묻습니다(메일은 답이 느림). 질의 N건의 통화 스크립트 · 수신처 전화번호 · 질의 마감을 한 장으로
  2. 발주처 답변 입력 → 답변이 걸린 요구사항의 담당자에게 업무 자동 추가 · 알림
  3. 차별화 방향 후보 — 배점 큰 평가항목과 근거 유무(사람이 고름: choose)
  4. 목차별 초안 — 발주처 목차 기준, 회사 숫자는 DB 태그로만, 목차에 안 붙은 요구사항 배치
     ANTHROPIC_API_KEY가 있으면 지난 최종 제안서를 참고한 AI 본문 초안을 목차마다 붙입니다(step04_ai_draft — 글만, 숫자는 DB 태그).
     같은 초안을 한글 파일(A07_목차별초안.hwpx)로도 만듭니다 — 목차마다 '작성할 내용' 칸이 있어 담당자가 한글에서 바로 씀.

사용법
    python agent/step04_proposal_writer.py draft R26BK01850754-000
    python agent/step04_proposal_writer.py answer R26BK01850754-000 Q01 "답변 내용" --by 서하늘 --who "교육혁신본부 담당자" [--call "2026-12-01 10:30"]
    python agent/step04_proposal_writer.py choose R26BK01850754-000 D1 --by 서하늘
    python agent/step04_proposal_writer.py confirm R26BK01850754-000 --by 서하늘 --file 제안서본문_최종.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

PART = "04-3"
ROUTE = [(re.compile(r"교육|강사|교안|과정|실습|수료|커리큘럼|회차|차시|멘토"), "교육기획팀장"),
         (re.compile(r"인력|실적|서류|증빙|재무|신용|이력|재직|보증|계약|자격"), "경영지원팀장")]
TAG_SECTIONS = [  # 목차 제목 → 넣을 DB 태그(회사 숫자는 태그로만, A08이 STEP 00 확정값으로 채움)
    (re.compile(r"일반\s*현황|연혁|회사\s*소개|제안사\s*일반|업체\s*일반"), ["{{db:회사.설립일}}", "{{db:회사.임직원수}}", "{{db:재무.매출액}}", "{{db:인증.*}}"]),
    (re.compile(r"실적|수행\s*경험|레퍼런스"), ["{{db:실적.*}} (증빙·서류의 실적표로 대체)"]),
    (re.compile(r"조직|인력|인원|강사진|투입"), ["{{db:인력.*}} (증빙·서류의 인력표 · 커리큘럼 강사 확정본으로 대체)"]),
    (re.compile(r"교육\s*과정|커리큘럼|교육\s*내용|교과|모듈"), ["(04-1 커리큘럼 확정본으로 대체)"]),
]


def owners_for(text: str) -> list[str]:
    out = ["사업운영팀 매니저"]
    for rx, who in ROUTE:
        if rx.search(text) and who not in out:
            out.append(who)
    return out


def phone_sheet(n: c.Notice) -> dict:
    """1) 전화 질의 한 장: 수신처 전화(사업 담당 → 질의 접수 → 계약), 질의 마감, 질의별 스크립트."""
    cs = n.rfp.get("contacts", [])
    order = {"사업·제안": 0, "질의 접수": 1, "문의": 2, "계약·입찰": 3}
    callable_ = sorted([x for x in cs if x.get("phone")], key=lambda x: order.get(x["purpose"], 9))
    rule = next((r for r in n.rfp.get("inquiry_rules", []) if r.get("deadline")), {})
    reqs = {r["id"]: r for r in n.rfp["requirements"]}
    qs = []
    for q in n.rfp.get("questions", []):
        rid = re.findall(r"R\d{3}", q.get("why", "") + " " + q.get("draft", ""))
        linked = [reqs[i] for i in rid if i in reqs]
        text = q["type"] + " " + q["why"] + " " + " ".join(r["text"] for r in linked)
        ask = re.sub(r"^「[^」]+」\s*", "", q["draft"]).replace("확인 부탁드립니다", "확인 부탁드려요")
        qs.append({"id": q["id"], "priority": q["priority"], "type": q["type"], "why": q["why"], "requirements": rid,
                   "owners": owners_for(text),
                   "script": f"{q['id']}. {ask}", "draft": q["draft"]})
    opening = (f"안녕하세요, {c.COMPANY_NAME}입니다. 「{n.name}」 공고 제안을 준비하고 있는데, 제안요청서 내용 중 확인하고 싶은 게 "
               f"{len(qs)}가지 있어서 연락드렸어요. 잠시 여쭤봐도 될까요?")
    return {"recipients": [{k: x.get(k, "") for k in ("purpose", "org", "name", "title", "phone", "email")} for x in callable_],
            "no_phone": not callable_, "deadline": rule.get("deadline", ""), "rule": (rule.get("rule") or "")[:160],
            "opening": opening, "questions": qs,
            "closing": "답변 감사합니다. 오늘 말씀해 주신 내용은 제안서에 그대로 반영하겠습니다. 성함 여쭤봐도 될까요?"}


def differentiation(n: c.Notice, facts: c.Facts) -> list[dict]:
    """3) 차별화 후보: 배점 큰 정성 평가항목 → 연결 요구사항 · 회사 근거 유무 · 지난 평가 의견."""
    items = sorted([e for e in n.rfp["evaluation"]["items"] if e.get("score") and e["kind"] != "정량" and not re.search(r"가격|계약예규", e["name"])],
                   key=lambda e: -e["score"])[:4]
    reqs = n.rfp["requirements"]
    ws = n.ws
    a05 = ws / c.PARTS["04-1"][0] / "A05_커리큘럼초안.json"
    a06 = ws / c.PARTS["04-2"][0] / "A06_증빙서류.json"
    cur = json.loads(a05.read_text(encoding="utf-8")) if a05.exists() else {}
    evd = json.loads(a06.read_text(encoding="utf-8")) if a06.exists() else {}
    past = []
    if c.CONVERTED_RESULTS.exists():
        for p in c.CONVERTED_RESULTS.glob("*.md"):
            for ln in c._md(p).splitlines():
                if re.search(r"강점|우수|좋은|높게|부족|미흡|아쉬|약점|감점", ln) and len(ln) > 10:
                    past.append({"file": p.name.removesuffix(".md"), "line": ln.strip()[:140]})
    out = []
    for i, e in enumerate(items, 1):
        text = e["name"] + " " + " ".join(e["details"])
        linked = [r for r in reqs if r.get("toc") and r["toc"] == e.get("toc")] or [r for r in reqs if c.overlap(r["text"], text)[0] >= 2][:8]
        ev = []
        if re.search(r"교육\s*과정|커리큘럼|설계|내용", text) and cur.get("similar"):
            top = cur["similar"][0]
            ev.append(("있음" if top["confirmed"] else "후보") + f": 비슷한 커리큘럼 '{top['title']}'({top['kind']})")
        if re.search(r"강사|인력|조직|수행\s*조직", text) and cur.get("instructors"):
            good = [p for p in cur["instructors"] if p["match"] >= 3][:3]
            ev.append(("있음" if any(p["confirmed"] for p in good) else "후보") + f": 강사 후보 {', '.join(p['name'] for p in good) or '-'}")
        if re.search(r"실적|경험|이해|전략", text) and evd.get("quant"):
            cnt = sum(q.get("count") or 0 for q in evd["quant"])
            ev.append(("있음" if evd.get("step00_connected") else "후보") + f": 관련 실적 {cnt}건(증빙·서류 집계)")
        if re.search(r"품질|보안|성과|사후|운영", text):
            ev.append("비어 있음: 품질·성과 관리 사례(정량 근거)를 회사 자료 DB에서 찾지 못함")
        opinions = [p for p in past if c.overlap(p["line"], text)[0] >= 1][:3]
        import step07_retrospective as a11   # 지난 회고(평가 의견 약점 · 발표 질문 · 비슷한 차별화 방향의 결과)
        lessons = a11.lessons_for(text)
        status = "근거 있음" if any(x.startswith("있음") for x in ev) else ("후보만 있음(확정 필요)" if any(x.startswith("후보") for x in ev) else "근거 비어 있음")
        out.append({"id": f"D{i}", "item": e["name"], "score": e["score"], "details": e["details"][:2],
                    "requirements": [r["id"] for r in linked[:8]], "evidence": ev or ["비어 있음: 연결할 회사 근거를 찾지 못함"],
                    "evidence_status": status, "past_opinions": opinions, "lessons": lessons,
                    "direction": f"'{e['name'][:30]}'({e['score']:g}점)에서 " + ("근거를 앞세워 구체 사례·수치(DB 태그)로 차별화" if status == "근거 있음"
                                                                              else "근거를 먼저 확정한 뒤 방법론·운영 설계로 차별화" if status.startswith("후보")
                                                                              else "근거가 없으니 운영 설계의 구체성으로 승부(약속 수치는 넣지 않음)")})
    return out


def toc_draft(n: c.Notice, chosen: dict | None) -> tuple[list[dict], list[dict]]:
    """4) 목차별 초안 뼈대: 발주처 목차 순서 · 붙은 요구사항 · 평가항목 · DB 태그 · 작성 칸."""
    reqs = n.rfp["requirements"]
    evals = n.rfp["evaluation"]["items"]
    secs = []
    for t in n.rfp.get("toc", []):
        rs = [r for r in reqs if r.get("toc") == t["id"]]
        es = [e for e in evals if e.get("toc") == t["id"] and e.get("score")]
        title = t["title"]
        tags = []
        for rx, tg in TAG_SECTIONS:
            if rx.search(title + " " + " ".join(t.get("guide") or [])):
                tags += tg
        secs.append({"id": t["id"], "title": title, "level": t.get("level", 1), "parent": t.get("parent", ""),
                     "guide": (t.get("guide") or [""])[0], "requirements": [{"id": r["id"], "text": r["text"], "numbers": r.get("numbers", [])} for r in rs],
                     "eval": [f"{e['name'][:40]} {e['score']:g}점" for e in es], "tags": tags,
                     "strategy": chosen["direction"] if chosen and any(e["name"] == chosen["item"] for e in es) else ""})
    unassigned = [r for r in reqs if not r.get("toc")]
    out_un = []
    for r in unassigned:
        best = max(secs, key=lambda s: c.overlap(r["text"], s["title"] + " " + s["guide"])[0], default=None)
        k = c.overlap(r["text"], best["title"] + " " + best["guide"])[0] if best else 0
        out_un.append({"id": r["id"], "text": r["text"], "suggest": best["title"] if best and k else "", "score": k})
    return secs, out_un


def draft(target: str) -> dict:
    n = c.Notice(target)
    facts = c.Facts()
    d = n.part_dir(PART)
    prev = json.loads((d / "A07_작성.json").read_text(encoding="utf-8")) if (d / "A07_작성.json").exists() else {}
    diff = differentiation(n, facts)
    chosen = prev.get("chosen")
    chosen_item = next((x for x in diff if x["id"] == (chosen or {}).get("id")), None)
    secs, un = toc_draft(n, chosen_item)
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "step00_connected": facts.connected,
         "phone": phone_sheet(n), "answers": prev.get("answers", {}), "differentiation": diff, "chosen": chosen,
         "sections": secs, "unassigned": un}
    try:   # AI 본문 초안(키가 없으면 None → 규칙 기반 초안만)
        import step04_ai_draft as ai_draft
        ai = ai_draft.write(n, R)
    except Exception as e:  # noqa: BLE001  (AI가 실패해도 규칙 기반 초안은 남김)
        ai, R["ai"] = None, {"error": f"{type(e).__name__}: {e}"[:300]}
    if ai:
        R["ai"] = {k: ai.get(k) for k in ("generated_at", "model", "references", "flagged_numbers", "missing", "length")}
        for s in secs:
            a = ai["sections"].get(s["id"])
            if a:
                s["ai_body"], s["ai_todo"] = a["body"], a["todo"]
    rule = c.notice_page_rule(n)   # 제안서 최소 20쪽(회사 기준) · RFP 쪽수 규격
    body = "\n".join(s.get("ai_body", "") for s in secs)
    R["pages"] = {"min": rule["min"], "max": rule["max"], "note": rule["note"], "body_estimate": c.estimate_pages(body) if body.strip() else 0}
    toc = render_toc(R)
    c.write(d / "A07_목차별초안.md", toc)
    import hwpx_writer as hw   # 한글 초안: 발주처 양식 → 지난 최종본 → 기본 서식
    tpl = hw.pick_template(n.id)
    hp = hw.write_md(toc, d / "A07_목차별초안.hwpx", tpl["path"], 11, boxes="auto", title=f"{n.name} 제안서 초안")
    R["hwpx"] = {"file": c.conv._rel(hp), "template": tpl["kind"], "note": tpl["note"]}
    c.write_json(d / "A07_작성.json", R)
    c.write(d / "A07_전화질의.md", render_phone(R))
    c.write(d / "A07_차별화.md", render_diff(R))
    if n.status()[PART]["status"] in ("요청됨", "작성 중"):
        n.set_status(PART, "작성 중", draft=c.conv._rel(d / "A07_목차별초안.md"))
    return R


def render_phone(R: dict) -> str:
    P = R["phone"]
    L = [f"# 발주처 전화 질의 — {R['name']}", "",
         f"> 질의 마감 **{P['deadline'] or '공고에 명시 없음(원문 확인)'}** · 메일보다 전화가 빨라 직접 전화로 묻습니다. 통화 후 `answer` 명령으로 답변을 기록하면 담당자에게 바로 전달됩니다.", ""]
    if P["recipients"]:
        L += ["## 전화할 곳", "", "| 구분 | 소속 | 담당 | 전화 | 메일 |", "|---|---|---|---|---|"]
        L += [f"| {x['purpose']} | {x['org'] or '-'} | {(x['name'] + ' ' + x['title']).strip() or '-'} | **{x['phone']}** | {x['email'] or '-'} |" for x in P["recipients"]]
    else:
        L += ["## 전화할 곳", "", "공고에서 전화번호를 찾지 못했습니다. 공고문의 문의처 또는 나라장터 공고 화면의 담당자 연락처로 전화하세요."]
    if P["rule"]:
        L += ["", f"> 공고의 질의 규정: {P['rule']}…", "> 공고가 서면 질의를 원칙으로 하면, 전화로 답을 들은 뒤에도 중요한 해석은 서면 답변(질의 회신·정정공고)으로 남겨 달라고 요청해 두는 게 안전합니다."]
    L += ["", "## 통화 스크립트", "", f"**시작** — {P['opening']}", ""]
    for q in P["questions"]:
        L += [f"### 질의 {int(q['id'][1:])} · {q['type']} (우선 {q['priority']})", f"- 묻기: {re.sub(r'^Q\d+\.\s*', '', q['script'])}", f"- 왜: {re.sub(r'\s*\(R\d{3}\)', '', q['why'])}",
              f"- 답이 가는 곳: {' · '.join(q['owners'])}"]
        a = R["answers"].get(q["id"])
        L += [f"- **답변** ({a['call_at']} · {a['who']} · 기록 {a['by']}): {a['answer']}" if a else "- 통화 기록: 일시 ____ · 통화한 분 ____ · 답변 ______________", ""]
    L += [f"**마무리** — {P['closing']}", ""]
    return "\n".join(L)


def render_diff(R: dict) -> str:
    L = [f"# 차별화 방향 후보 — {R['name']}", "", "> 배점 큰 평가항목 순서입니다. 방향은 매니저가 고릅니다: `choose " + R["notice"] + " 1 --by 이름` (1안이면 1)", ""]
    if R["chosen"]:
        L += [f"**선택됨: {int(R['chosen']['id'][1:])}안** ({R['chosen']['by']} · {R['chosen']['at']})", ""]
    for x in R["differentiation"]:
        L += [f"## {int(x['id'][1:])}안 · {x['item'][:60]} — {x['score']:g}점 · {x['evidence_status']}", f"- 방향: {x['direction']}",
              "- 근거: " + " / ".join(x["evidence"]), f"- 제안요청서 평가 기준: {' '.join(x['details'])[:120] or '-'} (관련 요구 문장 {len(x['requirements'])}개)"]
        L += [f"- 지난 평가 의견({o['file']}): \"{o['line']}\"" for o in x["past_opinions"]]
        ls = x.get("lessons") or {}
        L += [f"- 지난 회고에서 고칠 것({l['name'][:20]} · {l['result']}): {l['improve']}" for l in ls.get("fix", [])]
        L += [f"- 지난 회고의 강점({l['name'][:20]} · {l['result']}): {l['opinion'][:60] or l['item']}" for l in ls.get("good", [])]
        t = ls.get("tally") or {}
        if any(t.values()):
            L.append(f"- 이 항목을 차별화로 고른 지난 제안: 낙찰 {t.get('낙찰', 0)} · 탈락 {t.get('탈락', 0)} · 유찰 {t.get('유찰', 0)}")
        L.append("")
    return "\n".join(L)


def render_toc(R: dict) -> str:
    L = [f"# 목차별 초안 — {R['name']}", "",
         "> 발주처 목차 순서입니다. 회사 숫자(실적·인원·매출·경력 등)는 직접 쓰지 말고 `{{db:키}}` 태그로만 넣습니다 — 제안서 통합 때 회사 자료 DB 확정값으로 채우고, 없는 값은 목록으로 알려 줍니다.",
         "> RFP의 숫자(발주처 요구치)는 요구사항 ID와 함께 그대로 인용해도 됩니다.", ""]
    ai = R.get("ai") or {}
    if ai.get("model"):
        refs = ", ".join(r["title"] for r in ai.get("references") or []) or "없음"
        L += [f"> AI 본문 초안: {ai['model']} · {ai['generated_at'][:16]} · 참고한 지난 최종본: {refs}. 빨간 [확인 필요: …]는 근거를 찾지 못한 숫자입니다(지우거나 DB 태그로 바꿈).", ""]
    elif ai.get("error"):
        L += [f"> AI 본문 초안을 만들지 못해 규칙 기반 뼈대만 있습니다({ai['error'][:80]}).", ""]
    pg = R.get("pages") or {}
    if pg:
        est = pg.get("body_estimate") or 0
        lack = f" — 약 {pg['min'] - est}쪽 모자람: '작성할 내용' 칸에서 사례 · 일정 · 방법론을 더 써 주세요" if est and est < pg["min"] else ""
        L += [f"> 분량 기준: 최소 {pg['min']}쪽" + (f" · 최대 {pg['max']}쪽" if pg.get("max") else "") + " (표지 · 목차 · 증빙 제외 본문)"
              + (f" · 지금 본문 약 {est}쪽{lack}" if est else " · 본문을 쓰면 통합 때 쪽수를 다시 셉니다"), ""]
    if R["chosen"]:
        ch = next((x for x in R["differentiation"] if x["id"] == R["chosen"]["id"]), None)
        if ch:
            L += [f"**차별화 방향 ({int(ch['id'][1:])}안)**: {ch['direction']}", ""]
    for s in R["sections"]:
        L.append(("## " if str(s["level"]) == "1" else "### ") + s["title"])
        if s["guide"]:
            L.append(f"> 작성 지침: {s['guide'][:200]}")
        if s["eval"]:
            L.append(f"> 평가: {' · '.join(s['eval'])}")
        if s["strategy"]:
            L.append(f"> 차별화: {s['strategy']}")
        L.append("")
        if s.get("ai_body"):   # AI 초안 → 요구사항은 빠졌는지 확인할 목록으로
            L += [s["ai_body"], ""]
            if s["requirements"]:
                L.append("> 요구사항 반영 확인: " + " · ".join(r["id"] for r in s["requirements"]))
            L += [f"> 확인: {t}" for t in s.get("ai_todo") or []]
            if s["tags"]:
                L.append("> 회사 숫자 태그: " + " · ".join(s["tags"]))
        else:
            for r in s["requirements"]:
                L.append(f"- 요구: {r['text'][:120]}")
                L.append(f"  - 충족 방안: [작성]" + (f" (발주처 요구치: {', '.join(r['numbers'])})" if r["numbers"] else ""))
            for t in s["tags"]:
                L.append(f"- 회사 숫자: {t}")
            if not s["requirements"] and not s["tags"]:
                L.append("[작성]")
        L.append("")
    if R["unassigned"]:
        L += ["## 목차에 안 붙은 요구사항 — 배치 필요", "", "| 요구사항(제안요청서) | 넣을 곳(제안) |", "|---|---|"]
        L += [f"| {u['text'][:100]} | {u['suggest'] or '직접 정함'} |" for u in R["unassigned"]]
    return "\n".join(L) + "\n"


def answer(target: str, qid: str, text: str, by: str, who: str = "", call_at: str = "") -> dict:
    """2) 발주처 답변 입력 → 답변이 걸린 요구사항의 담당자에게 업무 추가 · 알림."""
    if not by.strip():
        raise SystemExit("기록한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    d = n.part_dir(PART)
    if not (d / "A07_작성.json").exists():
        draft(target)
    R = json.loads((d / "A07_작성.json").read_text(encoding="utf-8"))
    qid = qid if qid.upper().startswith("Q") else f"Q{int(re.sub(r'\D', '', qid)):02d}"   # '3', '질의3', 'Q03' 모두 받음
    q = next((x for x in R["phone"]["questions"] if x["id"] == qid), None)
    if not q:
        raise SystemExit(f"질의 {qid}가 없습니다 (있는 질의: {', '.join(x['id'] for x in R['phone']['questions'])})")
    rec = {"answer": text, "by": by, "who": who or "발주처 담당자", "call_at": call_at or c.now()[:16].replace("T", " "), "recorded_at": c.now(), "channel": "전화"}
    R["answers"][qid] = rec
    c.write_json(d / "A07_작성.json", R)
    c.write(d / "A07_전화질의.md", render_phone(R))
    sent = []
    for who_ in q["owners"]:
        if n.add_task(who_, f"발주처 답변 반영: 질의 {int(qid[1:])} {q['type']}", text, origin=f"inquiry:{qid}", basis=q["requirements"] + [q["draft"]]):
            c.notify("inquiry_answer", who_, f"[발주처 답변] {n.name} 질의 {int(qid[1:])}: {text[:60]}",
                     dedupe=f"s04:{n.id}:{qid}:{who_}")
            sent.append(who_)
    return {"question": q, "answer": rec, "routed": sent}


def choose(target: str, did: str, by: str) -> dict:
    n = c.Notice(target)
    d = n.part_dir(PART)
    if not (d / "A07_작성.json").exists():
        draft(target)
    R = json.loads((d / "A07_작성.json").read_text(encoding="utf-8"))
    did = did if did.upper().startswith("D") else "D" + re.sub(r"\D", "", did)   # '1', '1안', 'D1' 모두 받음
    if not any(x["id"] == did for x in R["differentiation"]):
        raise SystemExit(f"{did} 후보가 없습니다")
    R["chosen"] = {"id": did, "by": by, "at": c.now()}
    c.write_json(d / "A07_작성.json", R)
    draft(target)   # 선택한 방향을 목차 초안에 반영
    return R["chosen"]


def confirm(target: str, by: str, files: list[Path] | None = None) -> dict:
    if not by.strip():
        raise SystemExit("확정한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    if not files:
        raise SystemExit("본문 최종 파일(--file)을 올려 주세요(.md 권장: A08이 목차에 맞춰 합칩니다)")
    saved = c.save_final_files(n, PART, files)
    st = n.status()[PART]
    cur = n.set_status(PART, "확정", by=by, version=st.get("version", 0) + 1, files=saved)
    c.notify("step04_confirmed", "사업운영팀 매니저", f"[제안서 본문 확정] {n.name} — 제안서 본문 v{cur['version']} ({by})", dedupe=f"s04:{n.id}:04-3:v{cur['version']}")
    return cur


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A07 제안서 작성 + 질의 Agent (04-3, 사업운영팀 매니저)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("draft")
    s.add_argument("target")
    s = sub.add_parser("answer", help="전화로 받은 발주처 답변 기록 → 담당자 업무 추가")
    s.add_argument("target")
    s.add_argument("qid")
    s.add_argument("text")
    s.add_argument("--by", required=True)
    s.add_argument("--who", default="", help="통화한 분")
    s.add_argument("--call", default="", help="통화 일시")
    s = sub.add_parser("choose", help="차별화 방향 선택")
    s.add_argument("target")
    s.add_argument("did")
    s.add_argument("--by", required=True)
    s = sub.add_parser("confirm", help="본문 최종본 확정")
    s.add_argument("target")
    s.add_argument("--by", required=True)
    s.add_argument("--file", nargs="+", type=Path)
    a = ap.parse_args(argv)
    if a.cmd == "draft":
        R = draft(a.target)
        P = R["phone"]
        print(f"{R['name']}: 전화 질의 {len(P['questions'])}건(마감 {P['deadline'] or '-'}, 전화처 {len(P['recipients'])}곳) · 차별화 후보 {len(R['differentiation'])} · 목차 {len(R['sections'])} · 미배정 요구사항 {len(R['unassigned'])}")
    elif a.cmd == "answer":
        r = answer(a.target, a.qid, a.text, a.by, a.who, a.call)
        print(f"{a.qid} 답변 기록 → 업무 전달: {', '.join(r['routed']) or '이미 전달됨'}")
    elif a.cmd == "choose":
        r = choose(a.target, a.did, a.by)
        print(f"차별화 방향 {r['id']} 선택 ({r['by']})")
    else:
        cur = confirm(a.target, a.by, a.file)
        print(f"04-3 확정 v{cur['version']} ({a.by})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
