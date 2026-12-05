"""제안 진행(STEP 04~07) 작업 상태 → 사이트 '제안 진행' 화면용 문서.

공고마다 data/output/<공고>/step04~07 결과를 읽어 Firestore `work/<공고>`(접두어가 붙으면 `proposal_work/<공고>`) 문서 하나로 만듭니다.
사이트는 이 문서만 읽고, 사람이 누른 것(작업 완료 표시, 통합 실행, 통화 기록, 검수 승인, 결과 입력 등)은
`work_inputs`에 요청으로 남깁니다. 요청은 web_inputs.py 가 각 Agent 명령으로 반영합니다.

문서 모양(필드는 화면이 쓰는 것만, 길이를 잘라 1MiB 안에 둡니다)
    notice, name, deadline, posted, generated_at
    parts      {04-1..04-4: {status, view, owner, agent, by, at, version}}   view = 초안 준비됨 · 작업 중 · 작업 완료 · 통합 대기 · 통합 완료 …
    tasks      발주처 답변 등으로 생긴 추가 업무
    w1         A05 커리큘럼 초안(요구사항, 차시, 강사 후보, 비슷한 커리큘럼)
    w2         A06 증빙·서류(서류 판단, 정량 점수, 실적 경고, 인력, 문의처)
    w3         A07 본문(전화 질의, 답변, 차별화, 목차별 초안, 미배정 요구사항)
    w4         A08 통합(규격 점검, 못 채운 DB 태그, 버전)
    w5         A09 숫자·사실 검증(상태, 분류별 건수, 표시 항목)
    w6         A10 제출 검수(상태, 보완 필요, 서류·고정 항목·규격, 승인·투찰·제출 기록)
    retro      A11 결과·회고(결과, 개찰, 회고 요약, 상태)

공고를 넘어 쌓이는 회고 DB(data/step07/회고DB.json)는 `site/retro_kb`(= `proposal_site/retro_kb`) 문서 하나로 따로 올립니다.
    lessons          확정된 교훈(공고 · 결과 · 평가항목 · 강점/약점/발표 질문 · 득점률 · 평가 의견 · 고칠 점)
    differentiation  공고마다 고른 차별화 방향과 결과
    tally            결과별 공고 수, count · updated_at
서버의 회고DB.json이 원본이고 Firestore는 화면용 사본이자 서버 밖 사본입니다(지우지 않음).

개인 연락처는 싣지 않습니다(발주처 문의처의 기관 대표번호만). 대외비 문자열이 섞이면 만들지 않습니다.

    python agent/work_export.py              # data/site/work/<공고>.json 만들기(올리지 않음)
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

OUT = c.conv.DATA_DIR / "site" / "work"
SECRET = ("30억", "180억", "상환전환")              # 대외비 투자 조건(ff/llm-wiki concepts/confidential)
MOBILE = re.compile(r"01[016789][-. ]?\d{3,4}[-. ]?\d{4}")   # 개인 휴대전화는 싣지 않음


def _j(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def _latest(d: Path, stem: str):
    best, ver = None, 0
    for p in d.glob(f"{stem}_v*.json") if d.exists() else []:
        m = re.search(r"_v(\d+)\.json$", p.name)
        if m and int(m.group(1)) > ver:
            best, ver = p, int(m.group(1))
    return _j(best) if best else None


def _s(v, n: int = 300) -> str:
    return "" if v is None else str(v)[:n]


def _name(p: str) -> str:
    """파일 경로 → 파일 이름(서버 경로는 싣지 않음)."""
    return Path(str(p)).name if p else ""


def part_view(part: str, st: dict) -> str:
    """Agent 상태 → 화면 상태(IA: 초안 준비됨 → 작업 중 → 작업 완료)."""
    s = st.get("status", "")
    if part == "04-4":
        return s if s.startswith("통합 완료") else "통합 대기"
    if s == "확정":
        return "작업 완료"
    if s == "작성 중":
        return "작업 중" if any(h.get("by") for h in st.get("history", [])) else "초안 준비됨"
    return "초안 대기" if s in ("", "요청됨") else s


def _parts(n: c.Notice) -> dict:
    out = {}
    for k, st in n.status().items():
        if k not in c.PARTS:
            continue
        out[k] = {"status": st.get("status", ""), "view": part_view(k, st), "owner": st.get("owner", ""), "agent": st.get("agent", ""),
                  "by": st.get("by", ""), "at": st.get("updated_at", ""), "version": st.get("version", 0)}
    return out


def _w1(d: dict | None) -> dict | None:
    if not d:
        return None
    return {"requirements": [{"id": r.get("id"), "text": _s(r.get("text"), 160)} for r in d.get("edu_requirements", [])[:12]],
            "targets": d.get("targets") or {}, "base": d.get("base") or {}, "notes": [_s(x, 200) for x in d.get("notes", [])[:6]],
            "draft": [{"n": r.get("회차"), "topic": _s(r.get("주제"), 80), "content": _s(r.get("내용"), 200), "hours": r.get("시간"),
                       "basis": _s(r.get("근거"), 80)} for r in d.get("draft", [])[:40]],
            "similar": [{"title": _s(x.get("title"), 80), "kind": x.get("kind"), "hours": x.get("hours"), "revised": x.get("revised"),
                         "confirmed": bool(x.get("confirmed")), "conflict": _s(x.get("conflict"), 120)} for x in d.get("similar", [])[:5]],
            "conditions": [_s(x, 160) for x in d.get("instructor_conditions", [])[:6]],
            "instructors": [{"name": x.get("name"), "role": _s(x.get("role"), 40), "field": _s(x.get("field"), 80),
                             "lecture": _s(x.get("lecture"), 80), "years": x.get("years"), "kind": x.get("kind"),
                             "confirmed": bool(x.get("confirmed")), "checks": [_s(y, 80) for y in (x.get("checks") or [])[:4]]}
                            for x in d.get("instructors", [])[:10] if not str(x.get("name", "")).endswith((".xlsx", ".pdf", ".docx", ".hwpx"))]}


def _w2(d: dict | None) -> dict | None:
    if not d:
        return None
    return {"documents": [{"name": _s(x.get("name"), 80), "type": x.get("type"), "decision": x.get("decision"), "how": _s(x.get("how"), 160),
                           "owner": x.get("owner"), "valid": _s(x.get("valid_until") or x.get("valid"), 40)} for x in d.get("documents", [])[:30]],
            "quant": [{"item": _s(x.get("item"), 60), "score": x.get("score"), "kind": x.get("kind"), "expected": x.get("expected"),
                       "note": _s(x.get("note"), 160), "details": [_s(y, 80) for y in (x.get("details") or [])[:3]],
                       "matched": [{"title": _s(m.get("title"), 60), "client": _s(m.get("client"), 40), "confirmed": bool(m.get("confirmed"))}
                                   for m in (x.get("matched") or [])[:12]]} for x in d.get("quant", [])[:12]],
            "warnings": [_s(x, 160) for x in d.get("record_warnings", [])[:10]],
            "people": [{"name": x.get("name"), "role": _s(x.get("role"), 40), "years": x.get("years"), "inside": x.get("inside"),
                        "confirmed": bool(x.get("confirmed"))}
                       for x in (d.get("personnel") or {}).get("people", [])[:12] if not str(x.get("name", "")).endswith((".xlsx", ".pdf", ".docx", ".hwpx"))],
            "contacts": [{"purpose": x.get("purpose"), "org": _s(x.get("org"), 60), "phone": "" if MOBILE.search(str(x.get("phone", ""))) else x.get("phone", "")}
                         for x in d.get("contacts", [])[:4]]}


def _w3(d: dict | None) -> dict | None:
    if not d:
        return None
    ph = d.get("phone") or {}
    return {"phone": {"recipients": [{"purpose": r.get("purpose"), "org": _s(r.get("org"), 60),
                                      "phone": "" if MOBILE.search(str(r.get("phone", ""))) else r.get("phone", "")} for r in ph.get("recipients", [])[:3]],
                      "deadline": ph.get("deadline", ""), "rule": _s(ph.get("rule"), 200), "opening": _s(ph.get("opening"), 400),
                      "closing": _s(ph.get("closing"), 300),
                      "questions": [{"id": q.get("id"), "priority": q.get("priority"), "type": q.get("type"), "why": _s(q.get("why"), 200),
                                     "script": _s(q.get("script"), 400), "owners": q.get("owners", []),
                                     "requirements": [r if isinstance(r, str) else r.get("id") for r in (q.get("requirements") or [])[:6]]}
                                    for q in ph.get("questions", [])[:15]]},
            "answers": {k: {"text": _s(v.get("text"), 600), "by": v.get("by"), "who": _s(v.get("who"), 40), "call_at": v.get("call_at", ""),
                            "at": v.get("at", ""), "routed": v.get("routed", [])} for k, v in (d.get("answers") or {}).items()},
            "differentiation": [{"id": x.get("id"), "item": _s(x.get("item"), 60), "score": x.get("score"), "status": x.get("evidence_status"),
                                 "direction": _s(x.get("direction"), 200), "evidence": [_s(y, 160) for y in (x.get("evidence") or [])[:3]],
                                 "lessons": (x.get("lessons") or {}).get("tally")} for x in d.get("differentiation", [])[:4]],
            "chosen": (d.get("chosen") or {}).get("id") if isinstance(d.get("chosen"), dict) else d.get("chosen"),
            "sections": [{"id": x.get("id"), "title": _s(x.get("title"), 80), "level": x.get("level"), "guide": _s(x.get("guide"), 240),
                          "requirements": [{"id": r.get("id"), "text": _s(r.get("text"), 120)} for r in (x.get("requirements") or [])[:6]],
                          "tags": [_s(t, 40) for t in (x.get("tags") or [])[:8]], "strategy": _s(x.get("strategy"), 200),
                          "ai": _s(x.get("ai_body"), 6000), "ai_todo": [_s(t, 200) for t in (x.get("ai_todo") or [])[:6]]}
                         for x in d.get("sections", [])[:40]],
            "ai": {"model": (d.get("ai") or {}).get("model", ""), "at": (d.get("ai") or {}).get("generated_at", ""),
                   "refs": [_s(r.get("title"), 60) for r in ((d.get("ai") or {}).get("references") or [])[:3]],
                   "error": _s((d.get("ai") or {}).get("error"), 160)},
            "hwpx": _work_file(d.get("notice", ""), (d.get("hwpx") or {}).get("file", "")),
            "template": _s((d.get("hwpx") or {}).get("template"), 20),
            "pages": d.get("pages") or {},
            "unassigned": [{"id": r.get("id"), "text": _s(r.get("text"), 120), "suggest": _s(r.get("suggest"), 60)} for r in d.get("unassigned", [])[:20]]}


def _work_file(notice: str, rel: str) -> str:
    """서버가 만든 한글 파일의 Storage 위치(firestore_sync.work_files가 올림). 사이트가 내려받기 링크로 씀."""
    return f"work/{notice}/{Path(rel).name}" if notice and rel else ""


def _w4(d: dict | None) -> dict | None:
    if not d:
        return None
    return {"version": d.get("version"), "by": d.get("by"), "at": d.get("generated_at"), "pages": d.get("pages"),
            "spec": [{"item": x.get("item"), "rule": _s(x.get("rule"), 120), "value": _s(x.get("value"), 120), "ok": x.get("ok")} for x in d.get("spec", [])[:8]],
            "db_filled": len(d.get("db_filled") or []), "db_missing": [_s(x, 60) for x in (d.get("db_missing") or [])[:20]],
            "notes": [_s(x, 200) for x in d.get("notes", [])[:6]], "file": _name((d.get("files") or {}).get("hwpx") or (d.get("files") or {}).get("docx", "")),
            "hwpx": _work_file(d.get("_notice", ""), (d.get("files") or {}).get("hwpx", "")),
            "template": _s((d.get("template") or {}).get("kind"), 20)}


def _w5(d: dict | None) -> dict | None:
    if not d:
        return None
    return {"version": d.get("version"), "at": d.get("generated_at"), "status": d.get("status"), "counts": d.get("counts") or {},
            "items": [{"line": x.get("line"), "class": x.get("class"), "what": _s(x.get("what"), 100), "text": _s(x.get("text"), 200),
                       "value": _s(x.get("value"), 60), "db": _s(x.get("db"), 60), "fix": _s(x.get("fix"), 160), "source": _s(x.get("source"), 120)}
                      for x in d.get("items", []) if x.get("class") not in ("일치", "발주처 요구치")][:40],
            "rfp_numbers": [_s(x.get("text"), 120) for x in d.get("items", []) if x.get("class") == "발주처 요구치"][:10]}


def _w6(st: dict | None, rep: dict | None) -> dict | None:
    if not st and not rep:
        return None
    st, rep = st or {}, rep or {}
    return {"status": st.get("status", ""), "at": st.get("updated_at", ""), "blocking": [_s(x, 160) for x in st.get("blocking", [])[:20]],
            "manual": [_s(x, 120) for x in st.get("manual", [])[:8]], "deadline": st.get("deadline", ""),
            "approved": {k: st["approved"].get(k) for k in ("by", "at", "check_version", "accepted_risk")} if st.get("approved") else None,
            "bid": st.get("bid_entered") or None, "submitted": st.get("submitted") or None, "check_version": st.get("check_version"),
            "history": [{"at": h.get("at"), "event": _s(h.get("event"), 60), "by": h.get("by")} for h in st.get("history", [])[-10:]],
            "documents": [{"item": _s(x.get("item"), 80), "owner": x.get("owner"), "ok": x.get("ok"), "file": _name(x.get("file")), "fix": _s(x.get("fix"), 120)}
                          for x in rep.get("documents", [])[:30]],
            "fixed": [{"item": _s(x.get("item"), 60), "ok": x.get("ok"), "value": _s(x.get("value"), 80), "fix": _s(x.get("fix"), 120)} for x in rep.get("fixed", [])[:6]],
            "specs": [{"item": _s(x.get("item"), 40), "rule": _s(x.get("rule"), 120), "value": _s(x.get("value"), 120), "ok": x.get("ok"),
                       "manual": bool(x.get("manual")), "fix": _s(x.get("fix"), 120)} for x in rep.get("specs", [])[:10]],
            "numbers": {"status": (rep.get("numbers") or {}).get("status"), "version": (rep.get("numbers") or {}).get("version")},
            "files": [_name(x) for x in rep.get("files", [])[:10]], "notes": [_s(x, 200) for x in rep.get("notes", [])[:4]]}


def _retro(st: dict | None, r: dict | None) -> dict | None:
    if not st and not r:
        return None
    st, r = st or {}, r or {}
    res, A = st.get("result") or {}, (r.get("analysis") or {})
    op = st.get("opening")
    return {"status": st.get("status", ""), "at": st.get("updated_at", ""),
            "result": {k: res.get(k) for k in ("result", "winner", "amount", "source", "by", "at")} if res else None,
            "opening": op if isinstance(op, dict) and len(json.dumps(op, ensure_ascii=False)) < 20000 else None,
            "gap": A.get("gap"), "input": st.get("input"), "confirmed": st.get("confirmed"),
            "items": [{"item": _s(v.get("item"), 60), "kind": v.get("kind"), "ours": v.get("ours"), "max": v.get("max"), "top": v.get("top"),
                       "improve": _s(v.get("improve"), 240), "opinions": [_s(o.get("text"), 200) for o in (v.get("opinions") or [])[:3]]}
                      for v in (A.get("items") or [])[:12]],
            "qa": [{"q": _s(x.get("q"), 200), "item": _s(x.get("item"), 60)} for x in (A.get("qa") or [])[:8]],
            "differentiation": A.get("differentiation"), "retro": A.get("retro"),
            "opinion_raw": _s(r.get("opinion_raw"), 3000)}


def build(nid: str) -> dict | None:
    """공고 하나의 작업 문서. STEP 04 작업 폴더가 없으면(아직 참여 전) None."""
    try:
        n = c.Notice(nid)
    except SystemExit:
        return None
    if not n.ws.exists():
        return None
    part = lambda k, f: _j(n.ws / c.PARTS[k][0] / f)   # noqa: E731
    s5, s6, s7 = n.out / "step05", n.out / "step06", n.out / "step07"
    doc = {"notice": n.id, "name": n.name, "deadline": n.deadline.isoformat() if n.deadline else "",
           "posted": n.posted.isoformat() if n.posted else "", "generated_at": c.now(), "parts": _parts(n),
           "tasks": [{"id": t.get("id"), "persona": t.get("persona"), "title": _s(t.get("title"), 120), "detail": _s(t.get("detail"), 300),
                      "origin": t.get("origin"), "status": t.get("status"), "at": t.get("at")} for t in (_j(n.ws / "tasks.json") or [])[:40]],
           "w1": _w1(part("04-1", "A05_커리큘럼초안.json")), "w2": _w2(part("04-2", "A06_증빙서류.json")),
           "w3": _w3(part("04-3", "A07_작성.json")), "w4": _w4({**w4, "_notice": n.id} if (w4 := _latest(n.ws / c.PARTS["04-4"][0], "규격점검")) else None),
           "w5": _w5(_latest(s5, "수치검증")), "w6": _w6(_j(s6 / "status.json"), _latest(s6, "제출검수")),
           "retro": _retro(_j(s7 / "status.json"), _j(s7 / "회고.json"))}
    text = json.dumps(doc, ensure_ascii=False)
    bad = [s for s in SECRET if s in text]
    if bad:
        raise SystemExit(f"{n.id}: 작업 문서에 대외비 문자열이 있어 만들지 않습니다: {bad}")
    if MOBILE.search(text):
        doc = json.loads(MOBILE.sub("[연락처 가림]", text))
    return doc


def retro_kb_doc() -> dict | None:
    """공고를 넘어 쌓이는 회고 DB → 화면용 문서. 회고를 한 번도 확정하지 않았으면 None."""
    import step07_retrospective as a11
    kb = a11.load_kb()
    lessons, diffs = kb.get("lessons") or [], kb.get("differentiation") or []
    if not lessons and not diffs:
        return None
    keep = ("notice", "name", "result", "item", "kind", "ratio", "at")
    doc = {"generated_at": c.now(),
           "updated_at": max([x.get("at", "") for x in lessons + diffs] or [""]),
           "count": {"notices": len({x.get("notice") for x in lessons + diffs}), "lessons": len(lessons), "differentiation": len(diffs)},
           "tally": {r: len({x.get("notice") for x in lessons + diffs if x.get("result") == r}) for r in a11.RESULTS},
           "lessons": [{**{k: (_s(x.get(k), 120) if isinstance(x.get(k), str) else x.get(k)) for k in keep},
                        "opinion": _s(x.get("opinion"), 300), "improve": _s(x.get("improve"), 300)}
                       for x in sorted(lessons, key=lambda x: x.get("at", ""), reverse=True)[:500]],
           "differentiation": [{k: (_s(v, 300) if isinstance(v, str) else v) for k, v in x.items()}
                               for x in sorted(diffs, key=lambda x: x.get("at", ""), reverse=True)[:200]]}
    text = json.dumps(doc, ensure_ascii=False, default=str)
    bad = [s for s in SECRET if s in text]
    if bad:
        raise SystemExit(f"회고 DB에 대외비 문자열이 있어 올리지 않습니다: {bad}")
    if MOBILE.search(text):
        doc = json.loads(MOBILE.sub("[연락처 가림]", text))
    return doc


def notices() -> list[str]:
    return sorted(p.parent.parent.name for p in c.OUTPUT_DIR.glob("*/step04/status.json")) if c.OUTPUT_DIR.exists() else []


def iter_docs():
    """firestore_sync 용: ('work/<공고>', 문서)."""
    import firestore_sync as fs
    for nid in notices():
        try:
            d = build(nid)
        except SystemExit as e:
            print(f"  ⚠ {e}")
            continue
        if d:
            yield f"work/{fs.doc_id(nid)}", d
    try:
        kb = retro_kb_doc()
    except SystemExit as e:
        print(f"  ⚠ {e}")
        kb = None
    if kb:
        yield "site/retro_kb", kb


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    for nid in notices():
        d = build(nid)
        if d:
            p = OUT / f"{nid}.json"
            p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"{nid}: {', '.join(f'{k} {v['view']}' for k, v in d['parts'].items())} → {p} ({p.stat().st_size // 1024}KB)")
    kb = retro_kb_doc()
    if kb:
        p = OUT.parent / "retro_kb.json"
        p.write_text(json.dumps(kb, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"회고 DB: 공고 {kb['count']['notices']}건 · 교훈 {kb['count']['lessons']}건 → {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
