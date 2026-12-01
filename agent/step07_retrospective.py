"""STEP 07 · A11 회고 Agent (사업운영팀 매니저 입력)

제안 결과와 평가 의견에서 배운 것을 다음 제안(제안서 작성 · A07)이 참고하게 저장합니다. 탈락 · 유찰도 반드시 회고합니다.

  poll      제출 완료 공고의 결과(낙찰 업체 · 낙찰 금액 · 유찰)를 나라장터 낙찰정보 API로 조회 → 결과가 나오면 회고 입력 양식 알림
            (API를 쓸 수 없으면 매니저에게 '결과 직접 입력' 안내). 결과만 있고 회고가 7일 넘게 비어 있으면 다시 알림. 매일 정기 수집 뒤 자동.
  result    결과 직접 입력(낙찰 · 탈락 · 유찰, 낙찰 업체 · 금액)
  input     매니저가 채운 회고 입력 양식(점수표 · 평가 의견 원문 · 발표 질의응답 · 담당자 회고)을 올림 → 평가항목별 강점 · 약점, 차별화 성과, 개선 방향 정리
  confirm   담당자가 회고 내용을 확인 → '회고 완료' + 회고 DB에 저장(다음 제안의 차별화 후보가 참고)

평가 의견은 원문 그대로 저장하고, 요약(강점 · 약점 문장)은 따로 둡니다. 점수표는 늦게 오면 받는 대로 다시 input 하면 됩니다.

사용법
    python agent/step07_retrospective.py poll
    python agent/step07_retrospective.py result R26BK01850754-000 탈락 --winner "○○교육" --amount 132000000 --by 매니저이름
    python agent/step07_retrospective.py input R26BK01850754-000 --file 회고입력.md --by 매니저이름
    python agent/step07_retrospective.py confirm R26BK01850754-000 --by 매니저이름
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

KB_PATH = c.conv.DATA_DIR / "step07" / "회고DB.json"   # 공고를 넘어 쌓이는 회고(교훈 · 차별화 성과)
RESULTS = ("낙찰", "탈락", "유찰")
DEFAULT_API = {   # 조달청 낙찰정보서비스(2026-12-01 실제 호출로 확인). config/settings.json 'results_api'로 바꿀 수 있음
    "endpoint": "https://apis.data.go.kr/1230000/as/ScsbidInfoService",
    "opening_list": "getOpengResultListInfoServc",      # 개찰결과 용역 목록 — 진행구분(개찰완료 · 유찰 · 재입찰)
    "opening_ranks": "getOpengResultListInfoOpengCompt",  # 개찰완료 목록 — 업체별 순위 · 기술/가격/합계 점수 · 투찰 금액
    "failing": "getOpengResultListInfoFailing",           # 유찰 사유
    "rebid": "getOpengResultListInfoRebid",               # 재입찰 일정
    "award_list": "getScsbidListSttusServc",              # 낙찰된 목록 현황 용역 — 최종 낙찰 업체 · 금액(협상 끝난 뒤 나옴)
    "inqry_div": "4",                                     # 4 = 입찰공고번호로 조회
}
NEG = re.compile(r"부족|미흡|\d+\s*건뿐|에\s*그침|아쉬|불명확|모호|미비|약하|약함|낮[게은]|떨어|보완\s*(이\s*)?필요|개선\s*(이\s*)?필요|(구체적|명확|충실|체계적)\S{0,3}\s*(이지|하지)\s*(않|못)|없[어음다]")
POS = re.compile(r"우수|구체적|적절|충실|돋보|높[게이]\s*평가|탁월|체계적|명확|좋[은았]|인상적|강점")
HINTS = [(re.compile(r"구체|사례|근거|수치"), "구체 사례 · 수치를 회사 자료 DB 태그로 넣기"),
         (re.compile(r"실적|경험|레퍼런스"), "유사 실적을 대상 · 규모 기준으로 골라 표로 보여 주기"),
         (re.compile(r"강사|인력|전문|조직"), "강사 경력 · 전문 분야를 과업 내용과 하나씩 연결하기"),
         (re.compile(r"일정|운영|관리|계획"), "회차별 운영 일정 · 책임자 · 위험 대응을 표로 쓰기"),
         (re.compile(r"품질|성과|만족|평가|사후"), "성과 지표와 측정 방법 · 목표치를 제시하기"),
         (re.compile(r"이해|목적|배경|분석"), "발주처 현황 · 문제를 먼저 정리하고 과업과 연결하기"),
         (re.compile(r"차별|혁신|새로"), "다른 업체와 다른 점을 한 문장으로 앞에 두기")]


def _ws(n: c.Notice) -> Path:
    return n.out / "step07"


def load_state(n: c.Notice) -> dict:
    p = _ws(n) / "status.json"
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"status": "결과 대기", "history": []}
    return st


def save_state(n: c.Notice, st: dict, event: str, by: str = "", **extra) -> dict:
    st.setdefault("history", []).append({"at": c.now(), "event": event, "by": by, **extra})
    st["updated_at"] = c.now()
    c.write_json(_ws(n) / "status.json", st)
    return st


def load_kb() -> dict:
    return json.loads(KB_PATH.read_text(encoding="utf-8")) if KB_PATH.exists() else {"lessons": [], "differentiation": []}


# ---------------------------------------------------------------------------
# 결과 조회 · 입력
# ---------------------------------------------------------------------------

def _bid(n: c.Notice) -> tuple[str, str] | None:
    m = re.match(r"(R\d{2}[A-Z]{2}\d+)-(\d+)", n.id)
    return (m.group(1), m.group(2)) if m else None


def _num(v):
    try:
        return float(str(v).replace(",", "")) if str(v).strip() else None
    except ValueError:
        return None


def _is_us(name: str, bizno: str = "") -> bool:
    import step01_bid_collector as s01
    mine = re.sub(r"\D", "", str((s01.load_settings().get("company_profile") or {}).get("bizno", "")))
    return (bool(mine) and re.sub(r"\D", "", bizno or "") == mine) or (_norm(c.COMPANY_NAME) and _norm(c.COMPANY_NAME) in _norm(name))


def interpret(n: c.Notice, opening: list[dict], ranks: list[dict], award: list[dict], failing: list[dict], rebid: list[dict]) -> dict | None:
    """API 응답 → 결과. result가 None이면 아직 확정 아님(stage에 단계). 다른 업체는 이름 · 순위 · 점수만 남김(대표자 · 주소 · 전화는 버림)."""
    b = _bid(n)
    same = lambda x: str(x.get("bidNtceNo")) == b[0] and str(x.get("bidNtceOrd", b[1])).zfill(3) == b[1].zfill(3)  # noqa: E731
    opening, ranks, award, failing, rebid = ([x for x in L if same(x)] for L in (opening, ranks, award, failing, rebid))
    if not opening:
        return None
    prog = opening[-1].get("progrsDivCdNm") or opening[-1].get("opengRsltNtcCntnts") or ""
    base = {"opened_at": opening[-1].get("opengDt", ""), "participants": int(_num(opening[-1].get("prtcptCnum")) or 0), "source": "나라장터 낙찰정보 API"}
    if "유찰" in prog:
        return {**base, "result": "유찰", "stage": "유찰", "winner": "", "amount": None, "reason": (failing[0].get("nobidRsn") or failing[0].get("rmrk") or "") if failing else ""}
    if "재입찰" in prog:
        r = rebid[0] if rebid else {}
        return {**base, "result": None, "stage": "재입찰", "rebid": {"deadline": r.get("bidClseDt", ""), "opening": r.get("opengDt", ""), "reason": r.get("rbidRsn", "")}}
    rows = []
    for x in sorted(ranks, key=lambda x: _num(x.get("opengRank")) or 999):
        rows.append({"rank": int(_num(x.get("opengRank")) or 0), "name": x.get("prcbdrNm", ""), "us": _is_us(x.get("prcbdrNm", ""), x.get("prcbdrBizno", "")),
                     "tech": _num(x.get("techEvlVal")), "price": _num(x.get("bidPrceEvlVal")), "total": _num(x.get("totalEvlAmtVal")),
                     "amount": _num(x.get("bidprcAmt")), "rate": _num(x.get("bidprcrt")), "note": x.get("rmrk", "")})
    ours = next((r for r in rows if r["us"]), None)
    top = rows[0] if rows else None
    out = {**base, "ranks": rows[:10] + ([ours] if ours and ours not in rows[:10] else []), "ours": ours, "top": top}
    if award:
        a = award[-1]
        winner = a.get("bidwinnrNm", "")
        us = _is_us(winner, a.get("bidwinnrBizno", ""))
        return {**out, "result": "낙찰" if us else "탈락", "stage": "낙찰 확정", "winner": winner, "amount": int(_num(a.get("sucsfbidAmt")) or 0) or None,
                "rate": _num(a.get("sucsfbidRate"))}
    if not ours:
        return {**out, "result": None, "stage": "개찰 완료 · 개찰 명단에 우리 회사 없음(투찰 누락 · 무효 여부 확인)"}
    if ours["rank"] == 1:
        return {**out, "result": None, "stage": "개찰 1위 · 우선협상 진행"}
    return {**out, "result": None, "stage": f"개찰 {ours['rank']}위 · 1위 협상 중(결렬되면 다음 순위로 넘어감)"}


def fetch_result(n: c.Notice) -> dict | None:
    """나라장터 낙찰정보 API로 개찰 · 유찰 · 재입찰 · 낙찰을 차례로 봅니다. None = 아직 개찰 전. 호출 실패는 예외."""
    import step01_bid_collector as s01
    b = _bid(n)
    if not b:
        raise RuntimeError("나라장터 공고가 아니라 결과를 자동으로 조회할 수 없음(직접 추가 공고)")
    cfg = {**DEFAULT_API, **(s01.load_settings().get("results_api") or {})}
    cl = s01.G2BClient(s01.load_service_key(), num_of_rows=100)
    old = s01.ENDPOINT
    s01.ENDPOINT = cfg["endpoint"]
    try:
        get = lambda op, **p: cl._get(cfg[op], {"numOfRows": 100, "pageNo": 1, "bidNtceNo": b[0], **p})["items"]  # noqa: E731
        opening = get("opening_list", inqryDiv=cfg["inqry_div"])
        if not opening:
            return None
        prog = " ".join(str(x.get("progrsDivCdNm", "")) for x in opening)
        ranks = get("opening_ranks") if "개찰완료" in prog else []
        award = get("award_list", inqryDiv=cfg["inqry_div"]) if "개찰완료" in prog else []
        failing = get("failing") if "유찰" in prog else []
        rebid = get("rebid") if "재입찰" in prog else []
        return interpret(n, opening, ranks, award, failing, rebid)
    finally:
        s01.ENDPOINT = old


def _norm(s: str) -> str:
    return re.sub(r"\s+|\(주\)|주식회사|㈜", "", s or "")


def set_result(target: str, result: str, by: str, winner: str = "", amount: int | None = None, source: str = "직접 입력", info: dict | None = None) -> dict:
    if result not in RESULTS:
        raise SystemExit(f"결과는 {' · '.join(RESULTS)} 중 하나")
    n = c.Notice(target)
    st = load_state(n)
    if info:
        st["opening"] = {k: v for k, v in info.items() if k not in ("result",)}
    st.update(status=result if st.get("status") != "회고 완료" else "회고 완료", result={"result": result, "winner": winner, "amount": amount, "source": source,
                                                                                    "by": by, "at": c.now()})
    save_state(n, st, f"결과 {result}", by, source=source)
    form = _ws(n) / "회고_입력양식.md"
    if not form.exists():
        c.write(form, input_form(n, st["result"], st.get("opening")))
    c.notify("step07_result", "사업운영팀 매니저",
             f"[제안 결과] {n.name} — {result}" + (f" (낙찰 {winner}" + (f", {amount:,}원" if amount else "") + ")" if winner else "") + _score_line(st.get("opening")) +
             f". 회고 입력 양식을 채워 올려 주세요: 점수표 · 평가 의견 원문 · 발표 질의응답 · 담당자 회고 ({c.conv._rel(form)})", dedupe=f"s07:{n.id}:result:{result}")
    if result != "낙찰":
        c.notify("step07_result", "대표", f"[제안 결과] {n.name} — {result}. 탈락 · 유찰도 회고합니다(매니저 입력 대기)", dedupe=f"s07:{n.id}:result:{result}:c")
    return st


def _g(v) -> str:
    return "-" if v is None else f"{v:g}"


def _score_line(op: dict | None) -> str:
    """' · 우리 2위/12곳 (기술 77.25 · 가격 9.24 · 합계 86.49, 1위 기술 79.25 · 가격 8.81)'"""
    if not op or not op.get("ours"):
        return ""
    o, t = op["ours"], op.get("top") or {}
    s = f" · 우리 {o['rank']}위/{op.get('participants') or len(op.get('ranks', []))}곳"
    if o.get("tech") is not None or o.get("price") is not None:
        s += f" (기술 {_g(o.get('tech'))} · 가격 {_g(o.get('price'))} · 합계 {_g(o.get('total'))}"
        s += f", 1위 기술 {_g(t.get('tech'))} · 가격 {_g(t.get('price'))})" if t and t.get("rank") != o["rank"] else ")"
    return s


def gap_summary(op: dict | None) -> dict | None:
    """우리와 1위의 기술 · 가격 점수 차 → 어디서 졌는지."""
    if not op or not op.get("ours") or not op.get("top"):
        return None
    o, t = op["ours"], op["top"]
    if o["rank"] == 1:
        return {"where": "1위", "tech_gap": 0, "price_gap": 0, "text": "개찰 1위"}
    tg = round((t.get("tech") or 0) - (o.get("tech") or 0), 4) if t.get("tech") is not None and o.get("tech") is not None else None
    pg = round((t.get("price") or 0) - (o.get("price") or 0), 4) if t.get("price") is not None and o.get("price") is not None else None
    if tg is None and pg is None:
        return {"where": "점수 없음", "tech_gap": None, "price_gap": None, "text": f"{o['rank']}위 (점수 공개 안 됨)"}
    where = "기술" if (tg or 0) > (pg or 0) else "가격"
    return {"where": where, "tech_gap": tg, "price_gap": pg,
            "text": f"1위와 기술 {_g(tg)}점 · 가격 {_g(pg)}점 차 → 주로 {where}에서 밀림" + (" (가격은 우리가 앞섬)" if (pg or 0) < 0 else "") + (" (기술은 우리가 앞섬)" if (tg or 0) < 0 else "")}


def input_form(n: c.Notice, result: dict, opening: dict | None = None) -> str:
    items = [e for e in n.rfp.get("evaluation", {}).get("items", []) if e.get("score")]
    L = [f"# 회고 입력 — {n.name}", "", f"결과: {result['result']}" + (f" · 낙찰 {result['winner']}" if result.get("winner") else "") + _score_line(opening), ""]
    gs = gap_summary(opening)
    if gs:
        L += [f"개찰 결과(나라장터): {gs['text']} — 아래 항목별 점수표는 발주처 통보를 받는 대로 채우세요.", ""]
    L += [
         "## 1. 점수표", "", "받은 만큼만 채우세요(점수표가 늦게 오면 비워 두고 나중에 다시 올려도 됩니다).", "",
         "| 평가항목 | 배점 | 우리 점수 | 1위 점수 |", "|---|---|---|---|"]
    L += [f"| {e['name']} | {e['score']:g} |  |  |" for e in items]
    L += ["", "## 2. 평가 의견", "", "결과 통보 메일 · 평가 의견을 받은 그대로 붙여 넣으세요(고치지 말고).", "", "", "## 3. 발표 질의응답", "", "- Q: ", "  A: ", "",
          "## 4. 담당자 회고", "", "- 잘된 점: ", "- 아쉬운 점: ", ""]
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 회고 입력 → 정리
# ---------------------------------------------------------------------------

def parse_form(text: str) -> dict:
    secs, cur = {}, None
    for ln in text.splitlines():
        m = re.match(r"##\s*(\d)\.", ln)
        if m:
            cur = m.group(1)
            secs[cur] = []
            continue
        if cur:
            secs[cur].append(ln)
    scores = []
    for ln in secs.get("1", []):
        cells = [x.strip() for x in ln.strip().strip("|").split("|")] if ln.strip().startswith("|") else []
        if len(cells) >= 3 and cells[0] not in ("평가항목", "") and not re.fullmatch(r"[-:\s]+", cells[0]):
            num = lambda s: float(re.sub(r"[^\d.]", "", s)) if re.search(r"\d", s or "") else None  # noqa: E731
            scores.append({"item": cells[0], "max": num(cells[1]), "ours": num(cells[2]), "top": num(cells[3]) if len(cells) > 3 else None})
    guide = re.compile(r"^(받은 그대로|결과 통보 메일|받은 만큼만)")
    opinion = "\n".join(x for x in secs.get("2", []) if not guide.match(x.strip())).strip()
    qa, q = [], None
    for ln in secs.get("3", []):
        mq = re.match(r"\s*-\s*Q\s*[:：]\s*(.*)", ln)
        ma = re.match(r"\s*A\s*[:：]\s*(.*)", ln.strip())
        if mq:
            q = {"q": mq.group(1).strip(), "a": ""}
            qa.append(q)
        elif ma and q is not None:
            q["a"] = ma.group(1).strip()
    qa = [x for x in qa if x["q"]]
    retro = {"good": [], "bad": []}
    for ln in secs.get("4", []):
        m = re.match(r"\s*-\s*(잘된 점|아쉬운 점)\s*[:：]\s*(.*)", ln)
        if m and m.group(2).strip():
            retro["good" if m.group(1) == "잘된 점" else "bad"].append(m.group(2).strip())
    return {"scores": [s for s in scores if s["ours"] is not None], "opinion": opinion, "qa": qa, "retro": retro}


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.다음함])\s+|\n+|(?<=[.。])", text)
    return [p.strip(" -•·") for p in parts if len(p.strip()) >= 6]


def _hits(sw: set, ws: set) -> dict:
    """문장 낱말 → 항목 낱말 맞음 정도: 같으면 1, 붙여 쓴 말 안에 들어 있으면 0.6('실적' ↔ '유사실적')."""
    out = {}
    for s in sw:
        if s in ws:
            out[s] = 1.0
        elif len(s) >= 2 and any(w.endswith(s) for w in ws):   # '유사실적'의 '실적'처럼 끝말이 같으면 같은 말
            out[s] = 1.0
        elif len(s) >= 2 and any(s in w for w in ws):
            out[s] = 0.6
    return out


def _match_item(sentence: str, items: list[dict]) -> str:
    """평가항목 이름이 그대로 나오면 그 항목. 아니면 낱말 점수 — 여러 항목에 두루 나오는 낱말('실적' · '설계')은 가볍게(희소도 가중),
    이름에서 맞으면 세부 기준보다 3배. 맞는 항목이 없으면 '전체'."""
    sw = c.words(sentence)
    names = {e["name"]: c.words(e["name"]) for e in items}
    dets = {e["name"]: c.words(" ".join(e.get("details", []))) for e in items}
    df = {s: sum(1 for e in items if _hits({s}, names[e["name"]] | dets[e["name"]])) for s in sw}
    best, top = None, 0.0
    for e in items:
        if len(_norm(e["name"])) <= 20 and _norm(e["name"]) in _norm(sentence):
            return e["name"]
        hn, hd = _hits(sw, names[e["name"]]), _hits(sw, dets[e["name"]])
        sc = sum(v * 3 / df[s] for s, v in hn.items()) + sum(v / df[s] for s, v in hd.items() if s not in hn)
        if sc > top + 1e-9 or (abs(sc - top) <= 1e-9 and best and sc and (e.get("score") or 0) > (best.get("score") or 0)):   # 같으면 배점 큰 항목
            best, top = e, sc
    return best["name"] if best and top >= 1 else "전체"


def _hint(text: str) -> str:
    return next((h for rx, h in HINTS if rx.search(text)), "평가 의견을 반영해 해당 목차를 보강하기")


def analyze(n: c.Notice, form: dict, result: dict) -> dict:
    items = [e for e in n.rfp.get("evaluation", {}).get("items", []) if e.get("score")]
    per = {}
    for s in form["scores"]:
        e = next((x for x in items if c.overlap(x["name"], s["item"])[0] >= 1 or _norm(x["name"]) == _norm(s["item"])), None)
        name = e["name"] if e else s["item"]
        mx = s["max"] or (e["score"] if e else None)
        ratio = round(s["ours"] / mx, 2) if mx else None
        gap = round(s["top"] - s["ours"], 2) if s.get("top") is not None else None
        kind = ("강점" if (ratio is not None and ratio >= 0.85) or (gap is not None and gap <= 0) else
                "약점" if (ratio is not None and ratio < 0.7) or (gap is not None and mx and gap >= mx * 0.15) else "보통")
        per[name] = {"item": name, "max": mx, "ours": s["ours"], "top": s.get("top"), "ratio": ratio, "gap": gap, "kind": kind, "opinions": []}
    for sen in _sentences(form["opinion"]):
        pol = "약점" if NEG.search(sen) else ("강점" if POS.search(sen) else None)
        if not pol:
            continue
        name = _match_item(sen, items)
        per.setdefault(name, {"item": name, "max": None, "ours": None, "top": None, "ratio": None, "gap": None, "kind": "보통", "opinions": []})
        per[name]["opinions"].append({"polarity": pol, "text": sen})
        if per[name]["kind"] == "보통":
            per[name]["kind"] = pol
    for v in per.values():
        if v["kind"] == "약점":
            reason = next((o["text"] for o in v["opinions"] if o["polarity"] == "약점"), "")
            basis = f"{v['ours']:g}/{v['max']:g}점" if v["ours"] is not None and v["max"] else ""
            if v["gap"] is not None and v["gap"] > 0:
                basis += f" (1위보다 {v['gap']:g}점 낮음)"
            v["improve"] = f"{_hint(reason + ' ' + v['item'])}" + (f" — 평가 의견: \"{reason[:80]}\"" if reason else "") + (f" · {basis}" if basis else "")
    qa_lessons = [{"q": x["q"], "item": _match_item(x["q"], items), "improve": "발표에서 물어본 내용 — 다음 제안서 해당 목차에 미리 답을 써 두기"} for x in form["qa"]]
    diff = None
    a07 = n.ws / c.PARTS["04-3"][0] / "A07_작성.json"
    if a07.exists():
        A = json.loads(a07.read_text(encoding="utf-8"))
        ch = next((x for x in A.get("differentiation", []) if x["id"] == (A.get("chosen") or {}).get("id")), None)
        if ch:
            sc = per.get(ch["item"]) or next((v for k, v in per.items() if c.overlap(k, ch["item"])[0] >= 1), None)
            diff = {"item": ch["item"], "direction": ch["direction"], "evidence_status": ch["evidence_status"], "result": result["result"],
                    "item_ratio": sc["ratio"] if sc else None, "item_kind": sc["kind"] if sc else "점수 없음"}
    order = {"약점": 0, "강점": 1, "보통": 2}
    return {"items": sorted(per.values(), key=lambda v: (order[v["kind"]], -(v["max"] or 0))), "qa": qa_lessons, "differentiation": diff, "retro": form["retro"]}


def submit_input(target: str, file: Path, by: str) -> dict:
    if not by.strip():
        raise SystemExit("입력한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    st = load_state(n)
    if not st.get("result"):
        raise SystemExit("결과가 아직 없습니다. 결과가 나오면 poll이 기록하거나, result 명령으로 직접 입력하세요")
    text = Path(file).read_text(encoding="utf-8")
    form = parse_form(text)
    if not (form["scores"] or form["opinion"] or form["qa"] or form["retro"]["good"] or form["retro"]["bad"]):
        raise SystemExit("양식이 비어 있습니다. 점수표 · 평가 의견 · 발표 질의응답 · 담당자 회고 중 하나 이상 채워 주세요")
    k = len(list(_ws(n).glob("회고입력_원문_v*.md"))) + 1
    c.write(_ws(n) / f"회고입력_원문_v{k}.md", text)                       # 원문 그대로
    A = analyze(n, form, st["result"])
    A["gap"] = gap_summary(st.get("opening"))
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "result": st["result"], "opening": st.get("opening"), "by": by, "input_version": k,
         "opinion_raw": form["opinion"], "qa_raw": form["qa"], "analysis": A}
    c.write_json(_ws(n) / "회고.json", R)
    c.write(_ws(n) / "회고.md", render(R))
    st["input"] = {"by": by, "at": c.now(), "version": k, "has_scores": bool(form["scores"]), "has_opinion": bool(form["opinion"])}
    save_state(n, st, "회고 입력", by, version=k)
    c.notify("step07_review", "사업운영팀 매니저", f"[회고 정리] {n.name} — 약점 {sum(1 for v in A['items'] if v['kind'] == '약점')} · 강점 {sum(1 for v in A['items'] if v['kind'] == '강점')}. "
             "내용을 확인하고 confirm 하면 다음 제안에 반영됩니다", dedupe=f"s07:{n.id}:input{k}")
    return R


def render(R: dict) -> str:
    A, res = R["analysis"], R["result"]
    L = [f"# 제안 회고 — {R['name']}", "", f"> 결과 **{res['result']}**" + (f" · 낙찰 {res['winner']}" if res.get("winner") else "") +
         (f" · 낙찰 금액 {res['amount']:,}원" if res.get("amount") else "") + f" · 결과 출처 {res['source']} · 회고 입력 {R['by']} (v{R['input_version']})", ""]
    op = R.get("opening") or {}
    if op.get("ranks"):
        L += ["## 개찰 결과 (나라장터)", "", f"참가 {op.get('participants') or len(op['ranks'])}곳 · 개찰 {op.get('opened_at') or '-'}" + (f" · {A['gap']['text']}" if A.get("gap") else ""), "",
              "| 순위 | 업체 | 기술 | 가격 | 합계 | 비고 |", "|---|---|---|---|---|---|"]
        L += [f"| {r['rank']} | {('**' + r['name'] + ' (우리)**') if r['us'] else r['name']} | {_g(r['tech'])} | {_g(r['price'])} | {_g(r['total'])} | {r['note'] or '-'} |" for r in op["ranks"]]
        L.append("")
    weak = [v for v in A["items"] if v["kind"] == "약점"]
    if weak:
        L += ["## 다음 제안에서 고칠 것", ""] + [f"- **{v['item']}**: {v['improve']}" for v in weak] + [""]
    L += ["## 평가항목별 강점 · 약점", "", "| 평가항목 | 배점 | 우리 | 1위 | 판정 | 평가 의견(요약 문장) |", "|---|---|---|---|---|---|"]
    f = lambda x: "-" if x is None else f"{x:g}"  # noqa: E731
    for v in A["items"]:
        ops = " / ".join(f"[{o['polarity']}] {o['text'][:60]}" for o in v["opinions"][:2]) or "-"
        L.append(f"| {v['item'][:40]} | {f(v['max'])} | {f(v['ours'])} | {f(v['top'])} | {v['kind']} | {ops.replace('|', '/')} |")
    if not A["items"]:
        L.append("| (점수표 · 평가 의견 없음) | | | | | |")
    d = A["differentiation"]
    L += ["", "## 차별화 방향 성과", ""]
    L += [f"- 고른 방향: '{d['item'][:50]}' — {d['direction']}", f"- 결과 {d['result']} · 그 항목 판정 {d['item_kind']}" + (f" (득점률 {d['item_ratio']:.0%})" if d["item_ratio"] is not None else "")
          ] if d else ["- 제안서 작성 단계에서 고른 차별화 방향이 없습니다."]
    if A["qa"]:
        L += ["", "## 발표에서 물어본 것", ""] + [f"- ({q['item'][:30]}) {q['q']}" for q in A["qa"]]
    if A["retro"]["good"] or A["retro"]["bad"]:
        L += ["", "## 담당자 회고", ""] + [f"- 잘된 점: {x}" for x in A["retro"]["good"]] + [f"- 아쉬운 점: {x}" for x in A["retro"]["bad"]]
    if R["opinion_raw"]:
        L += ["", "<details><summary>평가 의견 원문</summary>", "", R["opinion_raw"], "", "</details>"]
    return "\n".join(L) + "\n"


def confirm(target: str, by: str) -> dict:
    if not by.strip():
        raise SystemExit("확인한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    st = load_state(n)
    p = _ws(n) / "회고.json"
    if not p.exists():
        raise SystemExit("회고 입력이 없습니다. 양식을 채워 input 하세요")
    R = json.loads(p.read_text(encoding="utf-8"))
    A, res = R["analysis"], R["result"]["result"]
    kb = load_kb()
    kb["lessons"] = [x for x in kb["lessons"] if x["notice"] != n.id]
    kb["differentiation"] = [x for x in kb["differentiation"] if x["notice"] != n.id]
    for v in A["items"]:
        if v["kind"] in ("강점", "약점"):
            kb["lessons"].append({"notice": n.id, "name": n.name, "result": res, "item": v["item"], "kind": v["kind"], "ratio": v["ratio"],
                                  "improve": v.get("improve", ""), "opinion": next((o["text"] for o in v["opinions"] if o["polarity"] == v["kind"]), ""), "at": c.now()})
    g = A.get("gap")
    if g and g["where"] in ("기술", "가격"):
        kb["lessons"].append({"notice": n.id, "name": n.name, "result": res, "item": f"{g['where']} 평가", "kind": "약점", "ratio": None, "opinion": g["text"], "at": c.now(),
                              "improve": "기술 점수가 1위보다 낮음 — 배점 큰 정성 항목(설계 · 운영 · 인력)의 구체성 보강" if g["where"] == "기술"
                              else "가격 점수에서 밀림 — 투찰 금액(낙찰률) 전략을 다시 보기"})
    for q in A["qa"]:
        kb["lessons"].append({"notice": n.id, "name": n.name, "result": res, "item": q["item"], "kind": "발표 질문", "ratio": None, "improve": q["improve"], "opinion": q["q"], "at": c.now()})
    if A["differentiation"]:
        kb["differentiation"].append({"notice": n.id, "name": n.name, **A["differentiation"], "at": c.now()})
    c.write_json(KB_PATH, kb)
    st["status"] = "회고 완료"
    st["confirmed"] = {"by": by, "at": c.now(), "input_version": R["input_version"]}
    save_state(n, st, "회고 완료", by)
    return st


# ---------------------------------------------------------------------------
# 다음 제안이 참고할 것 (A07 차별화 후보에서 부름)
# ---------------------------------------------------------------------------

def lessons_for(text: str, limit: int = 3) -> dict:
    """평가항목 글과 겹치는 지난 회고: 약점 · 발표 질문(고칠 것), 강점, 비슷한 차별화 방향의 결과."""
    kb = load_kb()
    rel = sorted(((c.overlap(text, x["item"] + " " + x.get("opinion", ""))[0], x) for x in kb["lessons"]), key=lambda t: -t[0])
    fix = [x for k, x in rel if k >= 1 and x["kind"] in ("약점", "발표 질문")][:limit]
    good = [x for k, x in rel if k >= 1 and x["kind"] == "강점"][:limit]
    hist = [x for x in kb["differentiation"] if c.overlap(text, x["item"])[0] >= 1]
    tally = {r: sum(1 for x in hist if x["result"] == r) for r in RESULTS}
    return {"fix": fix, "good": good, "diff_history": hist[:5], "tally": tally}


# ---------------------------------------------------------------------------
# 정기 조회
# ---------------------------------------------------------------------------

def poll(today: dt.date | None = None, fetch=None) -> list[str]:
    """제출 완료 공고 결과 조회 + 회고 미입력 7일 넘으면 알림. fetch는 테스트용 대체 함수."""
    today = today or dt.date.today()
    fetch = fetch or fetch_result
    done = []
    for p in sorted(c.OUTPUT_DIR.glob("*/step06/status.json")) if c.OUTPUT_DIR.exists() else []:
        s6 = json.loads(p.read_text(encoding="utf-8"))
        if s6.get("status_final") != "제출 완료":
            continue
        try:
            n = c.Notice(p.parent.parent.name)
        except SystemExit:
            continue
        st = load_state(n)
        if not st.get("result"):
            try:
                r = fetch(n)
            except Exception as e:   # 활용신청 전 · 주소 변경 · 직접 추가 공고
                if not st.get("api_error"):
                    st["api_error"] = {"at": c.now(), "error": str(e)[:200]}
                    save_state(n, st, "결과 자동 조회 실패", "자동", error=str(e)[:200])
                    c.notify("step07_result", "사업운영팀 매니저", f"[제안 결과] {n.name} — 결과를 자동으로 조회하지 못했습니다({str(e)[:60]}). "
                             f"결과가 나오면 직접 입력하세요: result {n.id} 낙찰|탈락|유찰 --by 이름", dedupe=f"s07:{n.id}:apierr")
                continue
            if r and r.get("result"):
                set_result(n.id, r["result"], "자동", r.get("winner", ""), r.get("amount"), r.get("source", "나라장터 API"), info=r)
                done.append(n.id)
            elif r and r.get("stage") and (st.get("opening") or {}).get("stage") != r["stage"]:   # 개찰은 됐지만 아직 확정 전 — 단계가 바뀔 때만 알림
                st["opening"] = r
                st["status"] = "결과 대기 · " + r["stage"]
                save_state(n, st, "개찰 정보", "자동", stage=r["stage"])
                extra = ""
                if r["stage"] == "재입찰":
                    rb = r.get("rebid") or {}
                    extra = f" — 재입찰 마감 {rb.get('deadline') or '-'} · 개찰 {rb.get('opening') or '-'}" + (f" · 사유 {rb['reason']}" if rb.get("reason") else "") + ". 다시 제출할지 대표 결정 필요"
                c.notify("step07_opening", "사업운영팀 매니저", f"[개찰] {n.name} — {r['stage']}{_score_line(r)}{extra}", dedupe=f"s07:{n.id}:stage:{r['stage']}")
                c.notify("step07_opening", "대표", f"[개찰] {n.name} — {r['stage']}{_score_line(r)}{extra}", dedupe=f"s07:{n.id}:stage:{r['stage']}:c")
            continue
        if st.get("status") != "회고 완료" and not st.get("input"):
            at = dt.date.fromisoformat(st["result"]["at"][:10])
            if (today - at).days >= 7:
                wk = (today - at).days // 7
                c.notify("step07_remind", "사업운영팀 매니저", f"[회고 대기] {n.name} — 결과 {st['result']['result']} 후 {(today - at).days}일째 회고 입력이 없습니다. 탈락 · 유찰도 회고합니다",
                         dedupe=f"s07:{n.id}:remind:{wk}")
    return done


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A11 회고 Agent")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("poll", help="제출 완료 공고 결과 조회 · 회고 대기 알림")
    a = sp.add_parser("result", help="결과 직접 입력")
    a.add_argument("target")
    a.add_argument("result", choices=list(RESULTS))
    a.add_argument("--winner", default="")
    a.add_argument("--amount", type=int)
    a.add_argument("--by", required=True)
    b = sp.add_parser("input", help="회고 입력 양식 올리기")
    b.add_argument("target")
    b.add_argument("--file", type=Path, required=True)
    b.add_argument("--by", required=True)
    d = sp.add_parser("confirm", help="회고 확인 → 회고 완료 · 회고 DB 저장")
    d.add_argument("target")
    d.add_argument("--by", required=True)
    x = ap.parse_args(argv)
    if x.cmd == "poll":
        r = poll()
        print(f"결과 확인: {len(r)}건 {', '.join(r)}")
    elif x.cmd == "result":
        st = set_result(x.target, x.result, x.by, x.winner, x.amount)
        print(f"{st['status']} → 회고 입력 양식: data/output/{c.Notice(x.target).id}/step07/회고_입력양식.md")
    elif x.cmd == "input":
        R = submit_input(x.target, x.file, x.by)
        print(f"회고 정리: data/output/{R['notice']}/step07/회고.md")
    else:
        st = confirm(x.target, x.by)
        print(f"{st['status']} ({x.by}) → 회고 DB에 저장, 다음 제안의 차별화 후보가 참고")
    return 0


if __name__ == "__main__":
    sys.exit(main())
