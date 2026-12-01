"""STEP 06 · A10 제출 검수 Agent (대표 수치 확인 · 사업운영팀 매니저 제출)

서류 누락 · 입력 누락 · 형식 오류로 탈락하지 않도록 제출 직전에 검수하고 대표 승인을 받습니다.
Agent는 나라장터에 투찰하거나 제안서를 올리지 않습니다. 제출은 매니저가 직접 하고 완료를 표시합니다.

  check     자동 검수: 제출서류 누락 · 고정 항목(신용평가 확인서, 투찰 입력 체크) · 파일 규격(형식·용량·페이지·글자 크기·블라인드)
            · 숫자·사실 검증에서 표시된 항목 → 검수 리포트, 상태 '대표 검수 대기'
  approve   대표 승인 → '검수 완료' + 매니저에게 마감일시가 들어간 제출 요청 알림 (보완 필요가 남아 있으면 거부, --accept-risk로만)
  mark      매니저 체크: bid(전자입찰 투찰 입력 완료) · submitted(제출 완료)
  remind    마감 D-3 · D-1에 미완료 항목이 있으면 담당자와 대표에게 알림 (매일 정기 수집 뒤 자동)

제출본은 data/output/<공고>/step06/제출본/ 에 매니저가 넣습니다(또는 --files). 비어 있으면 최신 통합본 + 증빙·서류 최종본으로 검수합니다.

사용법
    python agent/step06_submission_check.py check R26BK01850754-000
    python agent/step06_submission_check.py check R26BK01850754-000 --files 제안서.pdf 신용평가확인서.pdf
    python agent/step06_submission_check.py approve R26BK01850754-000 --by 대표이름
    python agent/step06_submission_check.py mark R26BK01850754-000 bid --by 매니저이름
    python agent/step06_submission_check.py mark R26BK01850754-000 submitted --by 매니저이름
    python agent/step06_submission_check.py remind
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

GENERIC = set("서류 제출 사본 원본 1부 각1부 증명 확인 관련 첨부 서식 양식 해당 경우 기관 발급 제출서류 입찰 참가 등록".split())
NOTICE_LIKE = re.compile(r"(함|음|됨|것|있다|없다|한다|된다|바람)\.?\s*$|하여야|않으며|책임은|(일자|일시|장소|기한|방법|유의사항)\s*(및\s*\S+)?$|^제출서류$")
CHARS_PER_PAGE = {10: 2300, 11: 2000, 12: 1800, 13: 1600, 14: 1400, 15: 1250, 16: 1100}


def _ws(n: c.Notice) -> Path:
    return n.out / "step06"


def load_state(n: c.Notice) -> dict:
    p = _ws(n) / "status.json"
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    st.setdefault("status", "자동 검수 전")
    st.setdefault("history", [])
    return st


def save_state(n: c.Notice, st: dict, event: str, by: str = "", **extra) -> dict:
    st["history"].append({"at": c.now(), "event": event, "by": by, **extra})
    st["updated_at"] = c.now()
    c.write_json(_ws(n) / "status.json", st)
    return st


# ---------------------------------------------------------------------------
# 제출본 모으기
# ---------------------------------------------------------------------------

def latest_integrated(n: c.Notice) -> tuple[int, Path | None]:
    d = n.ws / c.PARTS["04-4"][0]
    vs = sorted(d.glob("통합제안서_v*.docx"), key=lambda p: int(re.search(r"v(\d+)", p.stem).group(1))) if d.exists() else []
    return (int(re.search(r"v(\d+)", vs[-1].stem).group(1)), vs[-1]) if vs else (0, None)


def gather(n: c.Notice, files: list[Path] | None) -> tuple[list[Path], Path | None, list[str]]:
    """(제출 파일들, 제안서 파일, 안내). 제안서 = 이름에 제안서가 들어간 파일 → 없으면 가장 큰 PDF/DOCX/HWPX."""
    notes = []
    if files:
        fs = [Path(f) for f in files]
        missing = [f.name for f in fs if not f.is_file()]
        if missing:
            raise SystemExit(f"파일이 없습니다: {', '.join(missing)}")
    else:
        box = _ws(n) / "제출본"
        fs = sorted(p for p in box.glob("*") if p.is_file()) if box.exists() else []
        if not fs:
            _, integ = latest_integrated(n)
            fs = ([integ] if integ else []) + sorted(p for p in (n.ws / c.PARTS["04-2"][0] / "최종").glob("*") if p.is_file()) if n.ws.exists() else []
            notes.append("제출본 폴더가 비어 있어 최신 통합본과 증빙·서류 최종본으로 검수했습니다. 실제 제출할 파일(PDF 등)을 step06/제출본/에 넣고 다시 검수하세요.")
    docs = [p for p in fs if p.suffix.lower() in (".pdf", ".docx", ".hwpx", ".hwp")]
    prop = next((p for p in docs if re.search(r"제안서|통합제안", p.stem)), None) or (max(docs, key=lambda p: p.stat().st_size) if docs else None)
    return fs, prop, notes


# ---------------------------------------------------------------------------
# 파일 읽기 (페이지 · 글자 크기 · 머리글/바닥글 글자)
# ---------------------------------------------------------------------------

def inspect_file(p: Path) -> dict:
    """페이지 수(PDF는 실제, 나머지는 어림), 본문 글자 크기(가장 많이 쓴 크기), 본문·머리글·바닥글 글자, 이미지 수."""
    info = {"pages": None, "pages_exact": False, "font": None, "text": "", "header_footer": "", "images": 0}
    suf = p.suffix.lower()
    if suf == ".pdf":
        import pdfplumber
        with pdfplumber.open(p) as pdf:
            info["pages"], info["pages_exact"] = len(pdf.pages), True
            sizes, texts, edges = Counter(), [], []
            for pg in pdf.pages:
                for ch in pg.chars:
                    if ch.get("text", "").strip():
                        sizes[round(float(ch.get("size", 0)))] += 1
                texts.append(pg.extract_text() or "")
                h = float(pg.height)
                edges.append(" ".join(w["text"] for w in pg.extract_words() if w["top"] < h * 0.08 or w["bottom"] > h * 0.92))
                info["images"] += len(pg.images)
            info["font"] = sizes.most_common(1)[0][0] if sizes else None
            info["text"], info["header_footer"] = "\n".join(texts), " ".join(edges)
    elif suf == ".docx":
        from docx import Document
        d = Document(p)
        sizes = Counter()
        normal = d.styles["Normal"].font.size
        for para in d.paragraphs:
            if para.style.name.lower().startswith(("heading", "title")):
                continue
            for r in para.runs:
                if r.text.strip():
                    s = r.font.size or para.style.font.size or normal
                    if s:
                        sizes[round(s.pt)] += len(r.text)
        info["font"] = sizes.most_common(1)[0][0] if sizes else None
        body = "\n".join(x.text for x in d.paragraphs) + "\n" + "\n".join(cell.text for t in d.tables for row in t.rows for cell in row.cells)
        hf = []
        for s in d.sections:
            for part in (s.header, s.footer, s.first_page_header, s.first_page_footer):
                try:
                    hf += [x.text for x in part.paragraphs]
                except Exception:
                    pass
        info["text"], info["header_footer"] = body, " ".join(hf)
        info["images"] = len(d.inline_shapes)
        chars = len(re.sub(r"\s+", "", body))
        info["pages"] = max(1, round(chars / CHARS_PER_PAGE.get(info["font"] or 11, 2000)))
    else:
        md, _ = c.conv.convert_file(p)
        info["text"] = md or ""
        chars = len(re.sub(r"\s+", "", info["text"]))
        info["pages"] = max(1, round(chars / 2000)) if chars else None
    return info


# ---------------------------------------------------------------------------
# 자동 검수
# ---------------------------------------------------------------------------

def _spec(n: c.Notice, key: str) -> str:
    return " / ".join(x["quote"][:160] for x in n.rfp.get("specs", {}).get(key, [])[:3])


def _blind_rule(n: c.Notice) -> str:
    q = _spec(n, "블라인드")
    if q:
        return q
    for r in n.rfp.get("requirements", []):
        if re.search(r"블라인드|(회사명|업체명|기관명|로고).{0,15}(노출|기재|표기).{0,6}(금지|불가|말 것|않)", r["text"]):
            return r["text"][:160]
    return ""


def doc_check(n: c.Notice, files: list[Path], prop: Path | None) -> tuple[list[dict], list[str]]:
    """증빙·서류 판단(없으면 제출 체크리스트)의 서류마다 제출 파일이 있는지. 안내 문장(유의사항)은 참고로만."""
    p = n.ws / c.PARTS["04-2"][0] / "A06_증빙서류.json"
    if p.exists():
        docs = [{"name": d["name"], "type": d.get("type", ""), "owner": d.get("owner", ""), "decision": d.get("decision", ""), "basis": d.get("basis", "")}
                for d in json.loads(p.read_text(encoding="utf-8")).get("documents", [])]
    else:
        docs = [{"name": x["항목"], "type": x.get("유형", ""), "owner": x.get("담당", ""), "decision": "", "basis": x.get("근거", "")}
                for x in n.rfp.get("submission_checklist", []) if x.get("구분") == "제출서류"]
    names = [f.stem for f in files]
    rows, notices = [{"item": "제안서", "owner": "사업운영팀 매니저", "ok": prop is not None, "file": prop.name if prop else "", "basis": "",
                      "fix": "" if prop else "제안서 파일을 제출본에 넣기"}], []
    for d in docs:
        nm = d["name"]
        if d["decision"] == "해당 없음":
            continue
        if NOTICE_LIKE.search(nm) or len(nm) > 45:
            notices.append(nm)
            continue
        if d["type"] == "작성" or re.search(r"제안서|가격", nm) and not re.search(r"확인서|증명", nm):
            continue   # 제안서 줄 하나로 확인
        key = c.words(nm) - GENERIC
        core = sorted(key, key=len, reverse=True)[:1]   # 가장 긴 낱말(예: '등기부등본')이 파일 이름에 붙여 써도 들어 있으면 같은 서류
        hit = next((f for f in names if key and ((c.words(f) - GENERIC) & key or any(w in re.sub(r"\s+", "", f).lower() for w in core))), None)
        rows.append({"item": nm, "owner": d["owner"] or "경영지원팀장", "ok": bool(hit), "file": hit or "", "basis": d["basis"],
                     "fix": "" if hit else f"'{nm}' 파일을 제출본에 넣기(파일 이름에 서류 이름이 들어가게)"})
    return rows, notices


def spec_check(n: c.Notice, files: list[Path], prop: Path | None, draft: bool = False) -> tuple[list[dict], dict]:
    out = []
    info = inspect_file(prop) if prop else {}
    quotes = [x["quote"] for k in ("파일 형식", "글자 크기", "제출 방법") for x in n.rfp.get("specs", {}).get(k, [])]
    pdfq = next((q for q in quotes if re.search(r"PDF\s*(변환|파일|형식|로)", q, re.I)), "")
    want_pdf, fmt_rule = bool(pdfq), pdfq.strip()
    if prop is None:
        out.append({"item": "제안서 파일", "rule": "제출본에 제안서 필요", "value": "없음", "ok": False, "fix": "제안서 파일을 제출본에 넣기"})
        return out, info
    not_pdf = want_pdf and prop.suffix.lower() != ".pdf"
    if not_pdf and draft:   # 제출본을 아직 안 넣은 단계: 변환은 매니저 할 일(Agent는 변환하지 않음)
        out.append({"item": "파일 형식", "rule": fmt_rule[:160], "value": f"{prop.suffix.lstrip('.').upper()} (통합본 — 아직 PDF 변환 전)", "ok": None, "manual": True,
                    "fix": "매니저가 PDF로 변환해 제출본에 넣기"})
    else:
        out.append({"item": "파일 형식", "rule": fmt_rule[:160] if want_pdf else "명시 없음", "value": prop.suffix.lstrip(".").upper(),
                    "ok": (not not_pdf) if want_pdf else None, "fix": "매니저가 PDF로 변환해 제출본에 다시 넣기" if not_pdf else ""})
    size = sum(f.stat().st_size for f in files)
    mb = re.search(r"(\d{1,4})\s*MB", _spec(n, "용량"), re.I)
    out.append({"item": "용량", "rule": _spec(n, "용량") or "명시 없음", "value": f"{size / 1048576:.1f}MB (제출 파일 {len(files)}개 합계)",
                "ok": (size <= int(mb.group(1)) * 1048576) if mb else None, "fix": "이미지 압축·첨부 분리" if mb and size > int(mb.group(1)) * 1048576 else ""})
    lim = re.search(r"(\d{1,3})\s*(?:쪽|페이지|매|page)\s*이내", _spec(n, "페이지 수"), re.I)
    pv = f"{info['pages']}쪽" + ("" if info.get("pages_exact") else " (어림 — PDF로 넣으면 실제 쪽수로 셈)")
    out.append({"item": "페이지 수", "rule": _spec(n, "페이지 수") or "명시 없음", "value": pv,
                "ok": (info["pages"] <= int(lim.group(1))) if lim and info.get("pages") else None,
                "fix": f"{lim.group(1)}쪽 이내로 줄이기(표지·목차·증빙 제외 여부는 규정 확인)" if lim and info.get("pages") and info["pages"] > int(lim.group(1)) else ""})
    fq = _spec(n, "글자 크기")
    body = [int(x) for x in re.findall(r"본문[^\d\n]{0,12}(\d{1,2})\s*(?:p|pt|포인트|point)", fq, re.I)]
    floor = [int(x) for x in re.findall(r"(\d{1,2})\s*(?:p|pt|포인트|point)\s*이상", fq, re.I)]
    need = max(body) if body else (max(floor) if floor else None)
    f = info.get("font")
    out.append({"item": "글자 크기", "rule": fq or "명시 없음", "value": f"본문 {f}pt (가장 많이 쓴 크기)" if f else "읽지 못함",
                "ok": (f >= need) if need and f else None, "fix": f"본문을 {need}pt 이상으로" if need and f and f < need else ("글자 크기를 사람이 확인" if need and not f else "")})
    rule = _blind_rule(n)
    if rule:
        names = [c.COMPANY_NAME] + [p["name"] for p in c.company_people()] + [p["name"] for p in c.facts_people(c.Facts())]
        leaks = []
        for where, txt in (("본문", info.get("text", "")), ("머리글·바닥글", info.get("header_footer", ""))):
            for nm in dict.fromkeys(names):
                k = txt.count(nm)
                if k:
                    leaks.append(f"{where} '{nm}' {k}곳")
        files_named = [x.name for x in files if c.COMPANY_NAME in x.name]
        if files_named:
            leaks.append(f"파일 이름 {', '.join(files_named)}")
        out.append({"item": "블라인드", "rule": rule, "value": ("노출: " + ", ".join(leaks)) if leaks else "글자 노출 없음", "ok": not leaks,
                    "fix": "회사명·인명을 '제안사'·'책임강사 A' 등으로 바꾸기(머리글·바닥글·파일 이름 포함)" if leaks else ""})
        if info.get("images"):
            out.append({"item": "블라인드(이미지 속 글자)", "rule": rule, "value": f"이미지 {info['images']}개 — 로고·회사명은 글자로 읽을 수 없음",
                        "ok": None, "manual": True, "fix": "이미지 속 로고·회사명을 사람이 확인"})
    else:
        out.append({"item": "블라인드", "rule": "명시 없음", "value": "해당 없음", "ok": None, "fix": ""})
    return out, info


def numbers_check(n: c.Notice, prop_version: int) -> dict:
    """숫자·사실 검증 결과: 최신 통합본 기준인지 + 대표에게 보여 줄 표시 항목."""
    d = n.out / "step05"
    st = json.loads((d / "status.json").read_text(encoding="utf-8")) if (d / "status.json").exists() else None
    if not st:
        return {"ok": False, "status": "숫자·사실 검증 안 함", "items": [], "fix": "숫자·사실 검증을 먼저 실행"}
    if prop_version and st.get("version") not in (prop_version, 0):
        return {"ok": False, "status": f"검증이 통합본 v{st.get('version')} 기준(최신 v{prop_version})", "items": [], "fix": "최신 통합본으로 숫자·사실 검증 다시 실행"}
    rp = d / f"수치검증_v{st.get('version')}.json"
    R = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {"items": []}
    flagged = [x for x in R["items"] if x["class"] in ("불일치", "근거 없음", "기준일 오래됨", "문서 안 불일치")]
    return {"ok": True, "status": st["status"], "version": st.get("version"), "items": flagged, "report": st.get("report", "")}


def check(target: str, files: list[Path] | None = None, by: str = "자동") -> dict:
    n = c.Notice(target)
    st = load_state(n)
    st["status"] = "자동 검수 중"
    save_state(n, st, "자동 검수 시작", by)
    fs, prop, notes = gather(n, files)
    ver, _ = latest_integrated(n)
    docs, notices = doc_check(n, fs, prop)
    specs, info = spec_check(n, fs, prop, draft=bool(notes))
    credit = next((f.name for f in fs if re.search(r"신용(평가|등급)", f.name)), "")
    fixed = [{"item": "신용평가 확인서 첨부", "ok": bool(credit), "value": credit or "제출본에 없음", "owner": "경영지원팀장",
              "fix": "" if credit else "신용평가 확인서(유효기간이 제출 마감 이후까지) 파일을 제출본에 넣기"},
             {"item": "전자입찰 투찰 입력 완료(담당자 체크)", "ok": bool(st.get("bid_entered")), "manual": True, "owner": "사업운영팀 매니저",
              "value": f"체크됨 · {st['bid_entered']['by']} {st['bid_entered']['at'][:16]}" if st.get("bid_entered") else "체크 안 됨",
              "fix": "" if st.get("bid_entered") else "나라장터 투찰 입력 후 'mark … bid'로 체크(시스템이 확인할 수 없음)"}]
    nums = numbers_check(n, ver)
    blocking = ([f"서류 누락: {d['item']}" for d in docs if not d["ok"]] + [f"규격: {s['item']} — {s['value']}" for s in specs if s["ok"] is False]
                + ([f"신용평가 확인서 없음"] if not credit else []) + ([f"숫자·사실 검증: {nums['status']}"] if not nums["ok"] else []))
    manual = [x["item"] for x in fixed if x.get("manual") and not x["ok"]] + [s["item"] for s in specs if s.get("manual")]
    if len(docs) <= 1:
        manual.append("제출서류 목록 확인(공고문에서 제안서 외 서류를 뽑지 못함 — 공고문의 제출서류 표를 사람이 대조)")
    sub = {x["항목"]: x.get("근거", "") for x in n.rfp.get("submission_checklist", []) if x.get("유형") == "규격" and x["항목"] in ("부수", "제출 방법", "발표")}
    file_sig = [{"name": f.name, "size": f.stat().st_size, "mtime": int(f.stat().st_mtime)} for f in fs]
    if st.get("approved") and st["approved"].get("files") != file_sig:   # 승인 뒤 파일이 바뀌면 승인 무효
        st["approved_old"] = st.pop("approved")
        notes.append("대표 승인 뒤 제출 파일이 바뀌어 승인을 다시 받아야 합니다.")
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "deadline": (n.rfp.get("info", {}).get("제출마감") or {}).get("value", ""),
         "files": [f.name for f in fs], "proposal": prop.name if prop else "", "integrated_version": ver, "notes": notes,
         "documents": docs, "notices": notices, "fixed": fixed, "specs": specs, "numbers": nums, "blocking": blocking, "manual": manual,
         "submit_guide": sub, "file_sig": file_sig}
    k = len(list(_ws(n).glob("제출검수_v*.json"))) + 1
    c.write_json(_ws(n) / f"제출검수_v{k}.json", R)
    c.write(_ws(n) / f"제출검수_v{k}.md", render(R))
    if st.get("status_final") == "제출 완료":
        st["status"] = "제출 완료"
    elif st.get("approved"):
        st["status"] = "검수 완료"
    else:
        st["status"] = "대표 검수 대기" + (f" · 보완 필요 {len(blocking)}건" if blocking else "")
    st.update(report=c.conv._rel(_ws(n) / f"제출검수_v{k}.md"), check_version=k, blocking=blocking, manual=manual, file_sig=file_sig,
              flagged=len(nums["items"]), deadline=R["deadline"])
    save_state(n, st, "자동 검수 완료", by, blocking=len(blocking))
    if not st.get("approved"):
        c.notify("step06_check", "대표", f"[제출 검수] {n.name} — 대표 검수 대기 · 숫자 확인 {len(nums['items'])}건" + (f" · 보완 필요 {len(blocking)}건" if blocking else "") + f" (마감 {R['deadline']})",
                 dedupe=f"s06:{n.id}:check{k}:c")
        if blocking:
            c.notify("step06_check", "사업운영팀 매니저", f"[제출 검수] {n.name} 보완 필요: " + " / ".join(blocking[:5]), dedupe=f"s06:{n.id}:check{k}:m")
    R["status"] = st["status"]
    return R


def render(R: dict) -> str:
    ok = lambda v: "✅" if v is True else ("❌" if v is False else "—")  # noqa: E731
    L = [f"# 제출 검수 — {R['name']}", "", f"> 제출 검수 Agent · {R['generated_at']} · 제출 마감 {R['deadline'] or '-'} · 제안서 {R['proposal'] or '없음'}"
         + (f" (통합본 v{R['integrated_version']})" if R["integrated_version"] else ""), ""]
    L += [f"> {x}" for x in R["notes"]] + ([""] if R["notes"] else [])
    L += [f"**보완 필요 {len(R['blocking'])}건** · 사람 확인 {len(R['manual'])}건 · 대표가 볼 숫자 {len(R['numbers']['items'])}건", ""]
    if R["blocking"]:
        L += ["## 보완 필요 (대표 승인 전에 고치기)", ""] + [f"- {b}" for b in R["blocking"]] + [""]
    L += ["## 1. 제출서류", "", "| 서류 | 담당 | 제출 파일 | 확인 | 할 일 |", "|---|---|---|---|---|"]
    L += [f"| {d['item'][:50]} | {d['owner']} | {d['file'] or '-'} | {ok(d['ok'])} | {d['fix'] or '-'} |" for d in R["documents"]] or ["| (서류 목록 없음) | | | — | |"]
    L += ["", "## 2. 고정 항목", "", "| 항목 | 상태 | 확인 | 할 일 |", "|---|---|---|---|"]
    L += [f"| {x['item']} | {x['value']} | {ok(x['ok'])} | {x['fix'] or '-'} |" for x in R["fixed"]]
    L += ["", "## 3. 파일 규격", "", "| 항목 | 규정 | 제출본 | 확인 | 할 일 |", "|---|---|---|---|---|"]
    L += [f"| {s['item']} | {s['rule'][:70].replace('|', '/')} | {s['value']} | {ok(s['ok'])} | {s.get('fix') or '-'} |" for s in R["specs"]]
    nm = R["numbers"]
    L += ["", f"## 4. 대표 숫자 확인 — {nm['status']}", ""]
    if nm["items"]:
        L += ["숫자·사실 검증에서 표시된 항목만 보면 됩니다.", "", "| 줄 | 분류 | 항목 | 제안서 값 | 자료 DB 값 | 수정안 |", "|---|---|---|---|---|---|"]
        L += [f"| {x['line']} | {x['class']} | {x['what']} | {x['value']} | {x['db'] or '-'} | {x['fix'] or '-'} |" for x in nm["items"][:60]]
    elif nm["ok"]:
        L += ["표시된 숫자가 없습니다."]
    else:
        L += [f"{nm.get('fix', '')}"]
    if R["submit_guide"]:
        L += ["", "## 제출 안내 (매니저)", ""] + [f"- {k}: 제안요청서 {v}" for k, v in R["submit_guide"].items()]
    if R["notices"]:
        L += ["", f"<details><summary>공고문 유의사항 {len(R['notices'])}건 (서류 아님, 참고)</summary>", ""] + [f"- {x}" for x in R["notices"]] + ["", "</details>"]
    L += ["", "> 대표 승인 없이는 '검수 완료'가 되지 않습니다. Agent는 투찰·제출을 하지 않습니다 — 제출은 매니저가 직접 하고 '제출 완료'를 표시합니다."]
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 대표 승인 · 매니저 체크
# ---------------------------------------------------------------------------

def approve(target: str, by: str, accept_risk: str = "") -> dict:
    if not by.strip():
        raise SystemExit("승인한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    st = load_state(n)
    if not st.get("check_version"):
        raise SystemExit("자동 검수를 먼저 실행하세요(check)")
    if st.get("blocking") and not accept_risk.strip():
        raise SystemExit("보완 필요가 남아 있어 승인할 수 없습니다: " + " / ".join(st["blocking"][:5]) + " — 고친 뒤 다시 검수하거나, 감수하고 승인하려면 --accept-risk \"사유\"")
    st["approved"] = {"by": by, "at": c.now(), "check_version": st["check_version"], "flagged_seen": st.get("flagged", 0), "files": st.get("file_sig"),
                      **({"accepted_risk": accept_risk, "blocking": st["blocking"]} if st.get("blocking") else {})}
    st["status"] = "검수 완료"
    save_state(n, st, "대표 승인", by, **({"accept_risk": accept_risk} if accept_risk else {}))
    guide = json.loads((_ws(n) / f"제출검수_v{st['check_version']}.json").read_text(encoding="utf-8")).get("submit_guide", {})
    todo = [] if st.get("bid_entered") else ["전자입찰 투찰 입력 후 체크"]
    msg = (f"[제출 요청] {n.name} — 마감 {st.get('deadline') or '-'} · 대표 검수 완료({by}). 제출본 그대로 제출하고 '제출 완료'를 표시하세요"
           + (f" · 남은 일: {', '.join(todo)}" if todo else "") + (f" · 제출 방법·부수: 제안요청서 {', '.join(guide.values())}" if guide else ""))
    c.notify("step06_submit_request", "사업운영팀 매니저", msg, dedupe=f"s06:{n.id}:approve{st['check_version']}")
    return st


def mark(target: str, what: str, by: str) -> dict:
    if not by.strip():
        raise SystemExit("체크한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    st = load_state(n)
    if what == "bid":
        st["bid_entered"] = {"by": by, "at": c.now()}
        st["blocking"] = st.get("blocking", [])
        st["manual"] = [m for m in st.get("manual", []) if "투찰" not in m]
        return save_state(n, st, "투찰 입력 완료 체크", by)
    if what == "submitted":
        if not st.get("approved"):
            raise SystemExit("대표 검수 완료 전에는 제출 완료로 표시할 수 없습니다")
        if not st.get("bid_entered"):
            raise SystemExit("전자입찰 투찰 입력 체크가 없습니다. 투찰 입력을 마쳤으면 먼저 'mark … bid'")
        st["status"] = st["status_final"] = "제출 완료"
        st["submitted"] = {"by": by, "at": c.now()}
        save_state(n, st, "제출 완료", by)
        c.notify("step06_submitted", "대표", f"[제출 완료] {n.name} — {by} 제출 ({st['submitted']['at'][:16]}). 결과가 나오면 회고로 이어집니다", dedupe=f"s06:{n.id}:submitted")
        return st
    raise SystemExit("mark 항목은 bid(투찰 입력 완료) 또는 submitted(제출 완료)")


# ---------------------------------------------------------------------------
# 마감 D-3 · D-1 재점검
# ---------------------------------------------------------------------------

def remind(today: dt.date | None = None) -> list[str]:
    """참여 중인 공고(작업 폴더가 있는 공고) 중 마감 3일 · 1일 전인데 끝나지 않은 일이 있으면 알림."""
    today = today or dt.date.today()
    sent = []
    for d in sorted(c.OUTPUT_DIR.glob("*/step04")) if c.OUTPUT_DIR.exists() else []:
        try:
            n = c.Notice(d.parent.name)
        except SystemExit:
            continue
        if not n.deadline:
            continue
        left = (n.deadline - today).days
        if left not in (3, 1):
            continue
        st = load_state(n)
        if st.get("status_final") == "제출 완료":
            continue
        if st.get("check_version"):   # 다시 자동 검수(파일이 바뀌었을 수 있음)
            try:
                check(n.id, by=f"마감 D-{left} 재점검")
                st = load_state(n)
            except SystemExit:
                pass
        parts = n.status()
        todo = [f"{k} {v['owner']}({v['status']})" for k, v in parts.items() if k != "04-4" and not str(v["status"]).startswith("확정")]
        if not str(parts["04-4"]["status"]).startswith("통합 완료"):
            todo.append("제안서 통합")
        todo += st.get("blocking", []) + st.get("manual", [])
        if not st.get("approved"):
            todo.append("대표 검수 승인")
        if not st.get("bid_entered"):
            todo.append("투찰 입력 체크")
        if not todo:
            continue
        msg = f"[마감 D-{left}] {n.name} — 남은 일 {len(todo)}건: " + " / ".join(todo[:6])
        owners = {"대표", "사업운영팀 매니저"} | {v["owner"] for k, v in parts.items() if any(t.startswith(k) for t in todo)}
        for who in sorted(owners):
            c.notify("step06_deadline", who, msg, dedupe=f"s06:{n.id}:D-{left}:{who}")
        sent.append(n.id)
    return sent


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A10 제출 검수 Agent")
    sp = ap.add_subparsers(dest="cmd", required=True)
    a = sp.add_parser("check", help="자동 검수")
    a.add_argument("target")
    a.add_argument("--files", nargs="*", type=Path)
    b = sp.add_parser("approve", help="대표 승인 → 검수 완료 · 제출 요청 알림")
    b.add_argument("target")
    b.add_argument("--by", required=True)
    b.add_argument("--accept-risk", default="", help="보완 필요가 남은 채 승인할 때 사유")
    m = sp.add_parser("mark", help="매니저 체크: bid · submitted")
    m.add_argument("target")
    m.add_argument("what", choices=["bid", "submitted"])
    m.add_argument("--by", required=True)
    sp.add_parser("remind", help="마감 D-3 · D-1 재점검 알림")
    x = ap.parse_args(argv)
    if x.cmd == "check":
        R = check(x.target, x.files)
        print(f"{R['name']}: {R['status']} · 대표가 볼 숫자 {len(R['numbers']['items'])}건 · 사람 확인 {len(R['manual'])}건")
        for b_ in R["blocking"]:
            print(f"  - {b_}")
    elif x.cmd == "approve":
        st = approve(x.target, x.by, x.accept_risk)
        print(f"검수 완료 ({x.by}) → 매니저에게 제출 요청 알림")
    elif x.cmd == "mark":
        st = mark(x.target, x.what, x.by)
        print(f"{st['status']} · {x.what} 체크 ({x.by})")
    else:
        s = remind()
        print(f"마감 재점검 알림: {len(s)}건 {', '.join(s)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
