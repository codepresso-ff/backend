"""STEP 05 · A09 숫자·사실 검증 Agent (자동, 담당 없음)

제안서(통합본) 속 숫자·사실을 회사 자료 DB 확정값과 대조해 제출 전에 오류를 잡고, 대표가 볼 범위를 줄입니다.

  1. 금액 · 기간 · 인원 · 건수 · 시간 · 비율 · 점수 · 경력 · 실적 사업명 · 인증명을 뽑습니다(문장 속, 표 안 모두).
  2. 회사 자료 DB 확정값과 대조합니다. 제안요청서에 있는 숫자는 '발주처 요구치'로 따로 둡니다(회사 숫자가 아님).
  3. 분류: 일치 / 불일치 / 근거 없음(DB에 없는 숫자) / 기준일 오래됨
  4. 같은 문서 안에서 같은 항목이 다르게 쓰인 곳(문서 안 불일치)을 찾습니다.
  5. 표시한 항목마다 수정안과 출처(출처 파일 · 기준일 · 유효기간 · 버전 · 확정자)를 붙입니다.

과잉 표시 원칙: 놓치는 것보다 많이 표시합니다. 애매하면 표시합니다. 새 통합본이 생길 때마다 다시 검증합니다(이전 결과 재사용 안 함).

사용법
    python agent/step05_number_verifier.py R26BK01850754-000            # 최신 통합본
    python agent/step05_number_verifier.py R26BK01850754-000 --file 제안서_수정.docx
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

STALE_DAYS = 365
CLASSES = ("불일치", "근거 없음", "기준일 오래됨", "문서 안 불일치", "일치", "발주처 요구치")
FLAGGED = CLASSES[:4]

MONEY = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*억(?:\s*(\d[\d,]*)\s*만)?\s*원|(\d[\d,]*)\s*만\s*원|(\d[\d,]*)\s*천\s*원|(\d{1,3}(?:,\d{3})+|\d{4,})\s*원")
PERIOD = re.compile(r"(20\d{2})[.\-/년]\s*(\d{1,2})\s*월?(?:[.\-/]\s*\d{1,2})?\s*[~∼–]\s*(20\d{2})[.\-/년]\s*(\d{1,2})")
UNITS = [("인원", re.compile(r"(?<![\d.\-])(\d[\d,]*)\s*(명|인)(?![증감정력원터건쇄])")), ("건수", re.compile(r"(?<![\d.])(\d[\d,]*)\s*건")),
         ("개수", re.compile(r"(?<![\d.])(\d[\d,]*)\s*개(?!월)")), ("개월", re.compile(r"(?<![\d.])(\d+)\s*개월")),
         ("주", re.compile(r"(?<![\d.])(\d+)\s*주(?![차관요제의최식])")),
         ("시간", re.compile(r"(?<![\d.])(\d[\d,]*)\s*시간")), ("회차", re.compile(r"(?<![\d.])(\d+)\s*(회차|차시|차수|기수)")),
         ("비율", re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%")), ("점수", re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*점(?![검])")),
         ("경력", re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d)?)\s*년\s*(?:이상|경력|차|간의?\s*경력)?(?![도])"))]
COMPANY_KEYS = [(re.compile(r"임직원|(?<![가-힣])직원(?!\s*(교육|연수|대상))|구성원|상시\s*근로자|인력\s*규모|정규직|전\s*직원|소속\s*인력"), "회사.임직원수", "인원"),
                (re.compile(r"매출"), "재무.매출액", "금액"), (re.compile(r"자본금|자본\s*총계"), "재무.자본금", "금액"),
                (re.compile(r"설립|창립"), "회사.설립일", "연도"),
                (re.compile(r"누적\s*(수강|교육|수료|참여)|수료생|교육\s*인원\s*누계|배출"), "실적.누적수강생", "인원")]
# 회사 자료 DB는 '회사.<회사명>.임직원수', '회사.<회사명>.2025년매출액'처럼 회사명·연도가 붙은 키로도 확정합니다.
# 정해진 키가 없으면 마지막 마디가 같은 확정값을 씁니다(연도가 붙어 있으면 가장 최근 연도).
COMPANY_ALIAS = {"회사.임직원수": r"임직원수$", "재무.매출액": r"매출액$", "재무.자본금": r"자본금$",
                 "회사.설립일": r"설립일$", "실적.누적수강생": r"누적수강생$"}
REQ_ID = re.compile(r"(?<![A-Za-z0-9])R\d{3}(?!\d)")   # 제안요청서 요구사항 번호(R058 등)
CERTS = [(re.compile(r"ISO\s*9001|품질경영"), "인증.ISO9001"), (re.compile(r"벤처기업"), "인증.벤처기업"),
         (re.compile(r"기업부설\s*연구소|연구개발전담"), "인증.기업부설연구소"), (re.compile(r"직접생산"), "자격.직접생산확인"),
         (re.compile(r"신용(평가)?\s*등급"), "재무.신용평가등급"), (re.compile(r"여성기업|사회적기업"), "인증.기업유형")]


def money_value(m: re.Match) -> int:
    g = m.groups()
    if g[0]:
        return int(float(g[0].replace(",", "")) * 1e8) + (int(g[1].replace(",", "")) * 10000 if g[1] else 0)
    if g[2]:
        return int(g[2].replace(",", "")) * 10000
    if g[3]:
        return int(g[3].replace(",", "")) * 1000
    return int(g[4].replace(",", ""))


def _company_fact(facts: c.Facts, key: str) -> dict | None:
    """회사 수치의 확정값: 정해진 키, 없으면 별칭(마지막 마디)으로 찾은 것 중 가장 최근 연도."""
    f = facts.value(key)
    if f or key not in COMPANY_ALIAS:
        return f
    hits = [x for x in facts.confirmed if re.search(COMPANY_ALIAS[key], x.get("key", "").split(".")[-1])]
    year = lambda x: max([int(y) for y in re.findall(r"(?:19|20)\d\d", x.get("key", ""))] or [0])
    hits.sort(key=lambda x: (year(x), str(x.get("as_of") or "")), reverse=True)
    return hits[0] if hits else None


def _fact_num(f: dict | None, kind: str):
    """확정값을 숫자로. '39명 (제안서 2026-10-16)', '31억 원'처럼 글이 섞여 있어도 해당 단위의 첫 숫자를 읽음."""
    if not f:
        return None
    v = f.get("value")
    n = _int(v)
    if n is not None:
        return n
    return next((tk["value"] for tk in tokens(str(v)) if tk["kind"] == kind), None)


def won(n) -> str:
    if n is None:
        return "-"
    n = int(n)
    if n >= 1e8:
        e, m = divmod(round(n / 1e4), 10000)
        return f"{e}억" + (f" {m:,}만" if m else "") + " 원"
    return f"{n / 1e4:,.0f}만 원" if n >= 1e4 else f"{n:,}원"


def tokens(text: str) -> list[dict]:
    """한 줄에서 숫자 표현을 뽑습니다(금액은 다른 단위보다 먼저, 기간은 날짜 쌍으로)."""
    out, used = [], []
    for m in MONEY.finditer(text):
        out.append({"kind": "금액", "value": money_value(m), "raw": m.group(0), "pos": m.start()})
        used.append(m.span())
    for m in PERIOD.finditer(text):
        out.append({"kind": "기간", "value": (f"{m.group(1)}-{int(m.group(2)):02d}", f"{m.group(3)}-{int(m.group(4)):02d}"), "raw": m.group(0), "pos": m.start()})
        used.append(m.span())
    for kind, rx in UNITS:
        for m in rx.finditer(text):
            if any(a <= m.start() < b for a, b in used):
                continue
            v = float(m.group(1).replace(",", ""))
            out.append({"kind": kind, "value": int(v) if v.is_integer() else v, "raw": m.group(0), "pos": m.start()})
    return sorted(out, key=lambda t: t["pos"])


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def rfp_numbers(n: c.Notice) -> set:
    """제안요청서·공고문에 나온 숫자(종류·값) — 이 숫자는 회사 숫자가 아니라 발주처 요구치."""
    texts = [r["text"] for r in n.rfp.get("requirements", [])] + [str(v.get("value", "")) for v in n.rfp.get("info", {}).values()]
    for e in n.rfp.get("evaluation", {}).get("items", []):
        texts += [e["name"]] + e.get("details", [])
        for s in (e.get("score"), e.get("area_score")):
            if isinstance(s, (int, float)):
                texts.append(f"{s:g}점")
    total = n.rfp.get("evaluation", {}).get("total")
    if isinstance(total, (int, float)):
        texts.append(f"{total:g}점")
    out = set()
    for t in texts:
        for tk in tokens(t):
            out.add((tk["kind"], str(tk["value"])))
        for m in re.finditer(r"(\d+)\s*주차", t):   # '7주차 금요일' → 제안서의 '7주'
            out.add(("주", m.group(1)))
    return out


def _stale(f: dict, basis: dt.date, deadline: dt.date | None, aging: bool = True) -> str:
    """유효기간이 제출 마감 전에 끝나거나, (변하는 값이면) 기준일이 1년 넘게 지난 경우. 끝난 사업의 실적은 기준일로 낡지 않음(aging=False)."""
    asof = c._date(str(f.get("as_of") or ""))
    vu = c._date(str(f.get("valid_until") or ""))
    if vu and deadline and vu < deadline:
        return f"유효기간 {vu}이 제출 마감 {deadline} 전에 끝남"
    if aging and asof and (basis - asof).days > STALE_DAYS:
        return f"기준일 {asof}가 1년 넘게 지남"
    return ""


def verify(target: str, file: Path | None = None) -> dict:
    n = c.Notice(target)
    facts = c.Facts()
    src, ver = _source(n, file)
    items = check(n, facts, read_text(src))
    counts = {k: sum(1 for x in items if x["class"] == k) for k in CLASSES}
    flagged = sum(counts[k] for k in FLAGGED)
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "source": c.conv._rel(src), "version": ver, "db_connected": facts.connected,
         "counts": counts, "flagged": flagged, "items": items, "status": "이상 없음" if flagged == 0 else f"확인할 항목 {flagged}건"}
    out = n.ws.parent / "step05"
    c.write_json(out / f"수치검증_v{ver}.json", R)
    c.write(out / f"수치검증_v{ver}.md", render(R))
    c.write_json(out / "status.json", {"status": R["status"], "version": ver, "at": R["generated_at"], "flagged": flagged, "report": c.conv._rel(out / f"수치검증_v{ver}.md")})
    c.notify("step05_verified", "대표", f"[숫자·사실 검증] {n.name} 통합본 v{ver} — {R['status']} → 최종 수치 검수에서 표시된 항목만 확인", dedupe=f"s05:{n.id}:v{ver}:c")
    c.notify("step05_verified", "사업운영팀 매니저", f"[숫자·사실 검증] {n.name} 통합본 v{ver} — 불일치 {counts['불일치']} · 근거 없음 {counts['근거 없음']} · 기준일 오래됨 {counts['기준일 오래됨']} · 문서 안 불일치 {counts['문서 안 불일치']}",
             dedupe=f"s05:{n.id}:v{ver}:m")
    return R


def read_text(src: Path) -> str:
    return src.read_text(encoding="utf-8") if src.suffix.lower() in (".md", ".txt") else _convert(src)


def check(n: c.Notice, facts: c.Facts, text: str) -> list[dict]:
    """본문 한 벌을 검사해 항목 목록을 돌려줍니다(파일·알림 없음 — 재현율 측정에서도 씀)."""
    basis = n.posted
    rfp_set = rfp_numbers(n)
    recs = c.facts_records(facts)
    rec_facts = {f["key"]: f for f in facts.get("실적")}
    cand_recs = c.company_records()
    multi = {k for k, v in Counter(r["client"] for r in recs + cand_recs).items() if v > 1}
    people = {p["name"]: p for p in (c.facts_people(facts) or [])}
    cand_people = {p["name"]: p for p in c.company_people()}
    db_nums = [(tk["kind"], tk["value"], f) for f in facts.confirmed for tk in tokens(str(f.get("value", "")))]   # 통합 때 DB 태그로 채운 값
    items, groups = [], defaultdict(list)

    def add(line_no, line, cls, what, value, db=None, fix="", source="", key=""):
        it = {"line": line_no, "text": line.strip()[:160], "class": cls, "what": what, "value": value, "db": db, "fix": fix, "source": source, "key": key}
        items.append(it)
        if key:
            groups[key].append(it)

    for i, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or re.fullmatch(r"\|[\s:\-|]+\|", line) or line.startswith(">"):
            continue
        # DB 태그가 아직 남아 있으면 근거 없음
        for m in re.finditer(r"\{\{db:([^}]+)\}\}", re.sub(r"`[^`]*`", "", line)):   # `{{db:키}}` 같은 작성 안내 예시는 제외
            add(i, line, "근거 없음", f"회사 숫자 자리(태그) '{m.group(1)}'", "(빈칸)", fix="회사 자료 DB에서 값을 확정한 뒤 다시 통합하거나, 문장에서 빼기", key=f"tag:{m.group(1)}")
        mentions = record_mentions(line, recs) or record_mentions(line, cand_recs)
        person = next((p for nm, p in people.items() if nm in line), None) or next((p for nm, p in cand_people.items() if nm in line), None)
        # 인증·등급
        for rx, key in CERTS:
            if rx.search(line):
                f = (facts.get(key) or [None])[0]
                if not f:
                    add(i, line, "근거 없음", f"인증·자격 '{rx.pattern.split('|')[0]}'", "언급", fix="회사 자료 DB에 확정된 증빙이 없음 — 증빙 확인 후 등록, 없으면 문장에서 빼기", key=key)
                elif (why := _stale(f, basis, n.deadline)):
                    add(i, line, "기준일 오래됨", f"인증·자격 '{key.split('.')[-1]}'", "언급", db=str(f.get("value")), fix=f"{why} — 새 증빙으로 갱신", source=c.source_line(f), key=key)
                else:
                    mval = re.search(r"\b(AAA|AA|A|BBB|BB|B|CCC|CC|C|D)[+\-0]?\b", line) if key == "재무.신용평가등급" else None
                    if mval and str(f.get("value")) not in line:
                        add(i, line, "불일치", "신용평가등급", mval.group(0), db=str(f.get("value")), fix=f"'{f.get('value')}'로 고치기", source=c.source_line(f), key=key)
                    else:
                        add(i, line, "일치", f"인증·자격 '{key.split('.')[-1]}'", "언급", db=str(f.get("value")), source=c.source_line(f), key=key)
        for tk in tokens(line):
            kind, val = tk["kind"], tk["value"]
            before = line[max(0, tk["pos"] - 25): tk["pos"]]
            # ⓪ 제안요청서 요구사항 번호(R058 등)와 함께 인용한 발주처 숫자 — 실적·회사 수치로 오인하지 않음
            if REQ_ID.search(line) and (kind, str(val)) in rfp_set:
                add(i, line, "발주처 요구치", f"제안요청서의 {kind}", _show(kind, val))
                continue
            # ① 실적(발주처 이름이나 사업명이 있는 줄) — 숫자 바로 앞에 나온 실적에 붙임(한 줄에 실적이 여럿이어도)
            cands = _nearest(mentions, tk["pos"]) if kind in ("금액", "기간", "인원") else []
            if cands and cands[0]["confirmed"]:
                got = val if kind != "기간" else tuple(val)
                wants = [(r, _rec_value(r, kind)) for r in cands]
                hit = next(((r, w) for r, w in wants if w not in (None, "", ()) and _same(kind, got, w)), None)
                r, want = hit or wants[0]
                label = _rec_label(r, cands, multi)
                k = f"실적:{r['client']}:{r['title']}:{kind}"
                if hit:
                    st = _stale(rec_facts.get(r.get("key"), {}), basis, n.deadline, aging=False)
                    add(i, line, "기준일 오래됨" if st else "일치", f"실적 {label} {kind}", _show(kind, val), db=_show(kind, want), fix=st, source=r["source"], key=k)
                elif want in (None, "", ()):
                    add(i, line, "근거 없음", f"실적 {label} {kind}", _show(kind, val), fix="이 실적의 해당 값이 회사 자료 DB에 없음", key=k)
                else:
                    others = [f"{x['title']} {_show(kind, w)}" for x, w in wants[1:] if w not in (None, "", ())]
                    add(i, line, "불일치", f"실적 {label} {kind}", _show(kind, val), db=_show(kind, want),
                        fix=f"{_show(kind, want)}로 고치기" + (f" (같은 발주처 다른 실적: {', '.join(others)} — 어느 실적인지 확인)" if others else ""), source=r["source"], key=k)
                continue
            if cands:
                r = cands[0]
                cv = r["period"] if kind == "기간" else _rec_value(r, kind)
                add(i, line, "근거 없음", f"실적 {_rec_label(r, cands, multi)} {kind}", _show(kind, val), db=None,
                    fix=f"회사 자료 후보값 {cv if kind == '기간' else _show(kind, cv)} ({r['source'].split('/')[-1]}) — 회사 자료 DB에서 확정 필요" + (f" · 후보 자료 확인: {', '.join(r['flags'])}" if r.get("flags") else ""),
                    key=f"실적:{r['client']}:{r['title']}:{kind}")
                continue
            # ② 사람 경력
            if person and kind == "경력":
                yrs = c.years_at(person.get("career_start"), basis)
                k = f"인력:{person['name']}:경력"
                if yrs is None:
                    add(i, line, "근거 없음", f"{person['name']} 경력", f"{val}년", fix="경력 시작 시점이 없음 — 회사 자료 DB에 경력 시작 등록", key=k)
                elif not person.get("confirmed"):
                    add(i, line, "근거 없음", f"{person['name']} 경력", f"{val}년", db=f"후보 {yrs}년(공고일 기준)", fix=f"이력서 후보로는 {yrs}년 — 회사 자료 DB에서 확정 필요", key=k)
                elif abs(float(val) - yrs) >= 1:
                    add(i, line, "불일치", f"{person['name']} 경력", f"{val}년", db=f"{yrs}년(공고일 기준)", fix=f"공고일 기준 {int(yrs)}년으로 고치기(이력서 숫자를 쓰지 않음)", source=person.get("source", ""), key=k)
                else:
                    add(i, line, "일치", f"{person['name']} 경력", f"{val}년", db=f"{yrs}년", source=person.get("source", ""), key=k)
                continue
            # ③ 회사 수치(임직원 · 매출 · 설립 …)
            ck = _company_key(before, line[tk["pos"]: tk["pos"] + len(tk["raw"]) + 12])
            if ck and (kind == "금액" or ck[1] == "인원" and kind == "인원"):
                f = _company_fact(facts, ck[0])
                if not f:
                    add(i, line, "근거 없음", ck[0].split(".")[-1], _show(kind, val), fix="회사 자료 DB에 확정값 없음 — 확정 후 숫자 쓰기", key=ck[0])
                else:
                    want = _fact_num(f, kind)
                    if want is not None and not _same(kind, val, want):
                        add(i, line, "불일치", ck[0].split(".")[-1], _show(kind, val), db=_show(kind, want), fix=f"{_show(kind, want)}로 고치기", source=c.source_line(f), key=ck[0])
                    elif (st := _stale(f, basis, n.deadline)):
                        add(i, line, "기준일 오래됨", ck[0].split(".")[-1], _show(kind, val), db=_show(kind, want), fix=f"{st} — 최신 값으로 갱신", source=c.source_line(f), key=ck[0])
                    else:
                        add(i, line, "일치", ck[0].split(".")[-1], _show(kind, val), db=_show(kind, want), source=c.source_line(f), key=ck[0])
                continue
            # ④ 제안요청서에 있는 숫자 → 발주처 요구치
            if (kind, str(val)) in rfp_set:
                add(i, line, "발주처 요구치", f"제안요청서의 {kind}", _show(kind, val))
                continue
            # ④-2 회사 자료 DB 확정값과 같은 숫자(DB 태그로 채운 값) → 일치
            hit = next((f for k2, v2, f in db_nums if k2 == kind and _same(kind, val, v2)), None)
            if hit:
                add(i, line, "일치", hit["key"].split(".")[-1], _show(kind, val), db=_show(kind, val), source=c.source_line(hit), key=hit["key"])
                continue
            # ⑤ 나머지는 근거 없음(과잉 표시) — 단, 목차 번호·연도 같은 것은 단위가 없어 처음부터 안 뽑힘
            add(i, line, "근거 없음", f"{kind}", _show(kind, val), fix="회사 자료 DB에도 제안요청서에도 없는 숫자 — 근거를 확인해 DB에 등록하거나 문장에서 빼기",
                key=f"label:{_label(before)}:{kind}" if _label(before) else "")

    # 문서 안 불일치: 같은 항목이 다른 값으로
    incons = []
    for k, its in groups.items():
        vals = {str(x["value"]) for x in its if x["class"] != "발주처 요구치" and x["value"] not in ("언급", "(빈칸)")}
        if len(vals) > 1:
            incons.append({"key": k, "what": its[0]["what"], "values": sorted(vals), "lines": [x["line"] for x in its]})
    for inc in incons:
        items.append({"line": inc["lines"][0], "text": f"같은 항목 '{inc['what']}'이 {', '.join(inc['values'])}로 다르게 쓰임 ({', '.join(map(str, inc['lines']))}번째 줄)",
                      "class": "문서 안 불일치", "what": inc["what"], "value": " / ".join(inc["values"]), "db": None,
                      "fix": "한 값으로 맞추기(회사 자료 DB 확정값 기준)", "source": "", "key": inc["key"]})
    return items


# ---------------------------------------------------------------------------
# 재현율 측정: 일부러 틀린 숫자를 넣어 보고 몇 개를 잡는지 잽니다
# ---------------------------------------------------------------------------

def _wrong(kind: str, v):
    """확정값과 확실히 다른 값."""
    if kind == "금액":
        return int(v * 1.2) if v else 10_000_000
    if kind == "기간":
        y, m = int(v[0][:4]), int(v[0][5:7])
        return (f"{y - 1}-{m:02d}", v[1])
    if kind == "경력":
        return int(v) + 3
    return int(v) + max(3, int(v * 0.2))


def _write_val(kind: str, v) -> str:
    if kind == "금액":
        return f"{v:,}원" if v % 10000 else won(v).replace(" 원", "원")
    if kind == "기간":
        return f"{v[0].replace('-', '.')} ~ {v[1].replace('-', '.')}"
    return f"{v}{'명' if kind == '인원' else '년' if kind == '경력' else ''}"


def probe_sentences(n: c.Notice, facts: c.Facts) -> list[dict]:
    """확정값마다 여러 표현의 문장을 만들어 (맞는 값 / 틀린 값) 쌍으로 돌려줍니다."""
    S = []

    def pair(what, kind, right, templates):
        for t in templates:
            S.append({"what": what, "kind": kind, "right": t.format(v=_write_val(kind, right)), "wrong": t.format(v=_write_val(kind, _wrong(kind, right)))})

    f = _company_fact(facts, "회사.임직원수")
    if f and _fact_num(f, "인원"):
        pair("임직원수", "인원", _fact_num(f, "인원"), ["러닝메이트랩은 임직원 {v}입니다.", "| 상시 근로자 | {v} |", "전 직원 {v}이 교육 운영을 지원합니다.", "구성원은 총 {v}으로 이루어져 있습니다."])
    f = _company_fact(facts, "재무.매출액")
    if f and _fact_num(f, "금액"):
        pair("매출액", "금액", _fact_num(f, "금액"), ["최근 연도 매출액은 {v}입니다.", "| 매출액 | {v} |"])
    for r in c.facts_records(facts):
        for kind in ("금액", "인원", "기간"):
            v = _rec_value(r, kind)
            if v in (None, "", ()):
                continue
            pair(f"실적 {r['client']} {kind}", kind, v, [f"{r['client']} '{r['title']}' 사업을 {{v}} 규모로 수행했습니다." if kind != "기간" else f"{r['client']} '{r['title']}' 사업({{v}})을 수행했습니다.",
                                                      f"| {r['client']} | {r['title']} | {{v}} |", f"{r['title']} 과정은 {{v}}로 진행했습니다." if kind != "기간" else f"{r['title']} 과정({{v}})"])
    for p in c.facts_people(facts) or []:
        y = c.years_at(p.get("career_start"), n.posted)
        if y is not None:
            pair(f"{p['name']} 경력", "경력", int(y), [f"{p['name']} 책임강사는 {{v}} 경력의 전문가입니다.", f"| {p['name']} | 책임연구원 | {{v}} |"])
    return S


def mutate_document(text: str, items: list[dict]) -> list[dict]:
    """실제 제안서에서 '일치'로 판정된 숫자를 하나씩 틀리게 바꾼 사본들."""
    lines = text.splitlines()
    out = []
    for x in items:
        if x["class"] != "일치" or not re.search(r"\d", str(x["value"])):
            continue
        raw = lines[x["line"] - 1]
        tk = next((t for t in tokens(raw) if _show(t["kind"], t["value"]) == x["value"]), None)
        if not tk:
            continue
        bad = _write_val(tk["kind"], _wrong(tk["kind"], tk["value"])) if tk["kind"] in ("금액", "기간", "인원", "경력") else None
        if not bad:
            continue
        new = lines[:]
        new[x["line"] - 1] = raw[:tk["pos"]] + bad + raw[tk["pos"] + len(tk["raw"]):]
        out.append({"what": x["what"], "line": x["line"], "text": "\n".join(new)})
    return out


def measure(target: str, file: Path | None = None) -> dict:
    """재현율(틀린 값을 잡은 비율)과 헛표시율(맞는 값을 잘못 표시한 비율)을 잽니다. 결과: step05/재현율_측정.md·json"""
    n = c.Notice(target)
    facts = c.Facts()
    rows = []
    for s in probe_sentences(n, facts):
        caught = any(x["class"] in FLAGGED for x in check(n, facts, s["wrong"]))
        false = any(x["class"] in FLAGGED and x["class"] != "기준일 오래됨" for x in check(n, facts, s["right"]))   # 낡은 확정값 표시는 헛표시가 아님
        rows.append({"kind": "표현별 문장", "what": s["what"], "sentence": s["wrong"], "caught": caught, "false_alarm": false, "right": s["right"]})
    doc = None
    try:
        src, ver = _source(n, file)
        text = read_text(src)
        base = check(n, facts, text)
        doc = {"source": c.conv._rel(src), "version": ver}
        for m in mutate_document(text, base):
            got = check(n, facts, m["text"])
            caught = any(x["class"] in FLAGGED and x["line"] == m["line"] for x in got)
            rows.append({"kind": "실제 제안서 변형", "what": m["what"], "sentence": m["text"].splitlines()[m["line"] - 1][:120], "caught": caught, "false_alarm": False})
    except SystemExit:
        pass
    n_all = len(rows)
    caught = sum(r["caught"] for r in rows)
    probes = [r for r in rows if r["kind"] == "표현별 문장"]
    R = {"generated_at": c.now(), "notice": n.id, "name": n.name, "db_connected": facts.connected, "document": doc, "tests": n_all,
         "recall": round(caught / n_all, 3) if n_all else None, "false_alarm_rate": round(sum(r["false_alarm"] for r in probes) / len(probes), 3) if probes else None,
         "missed": [r for r in rows if not r["caught"]], "false_alarms": [r for r in probes if r["false_alarm"]], "rows": rows}
    out = n.ws.parent / "step05"
    c.write_json(out / "재현율_측정.json", R)
    L = [f"# 숫자·사실 검증 재현율 측정 — {n.name}", "", f"> {R['generated_at']} · 회사 자료 DB {'연결됨' if facts.connected else '연결 전'}" +
         (f" · 실제 제안서 {doc['source']}" if doc else ""), ""]
    if not n_all:
        L += ["측정할 확정값이 없습니다. 회사 자료 DB가 연결되고 확정값(임직원·매출·실적·인력 경력)이 생기면 다시 재세요.", ""]
    else:
        L += [f"- **재현율 {R['recall']:.0%}** ({caught}/{n_all}) — 일부러 틀리게 쓴 숫자 중 표시한 비율",
              f"- 헛표시율 {R['false_alarm_rate']:.0%} — 맞게 쓴 문장을 잘못 표시한 비율" if probes else "- 헛표시율: 표현별 문장 없음", ""]
        if R["missed"]:
            L += ["## 놓친 것", "", "| 종류 | 항목 | 문장 |", "|---|---|---|"] + [f"| {r['kind']} | {r['what']} | {r['sentence'].replace('|', '/')} |" for r in R["missed"]] + [""]
        if R["false_alarms"]:
            L += ["## 잘못 표시한 것", "", "| 항목 | 문장 |", "|---|---|"] + [f"| {r['what']} | {r['right'].replace('|', '/')} |" for r in R["false_alarms"]] + [""]
    c.write(out / "재현율_측정.md", "\n".join(L))
    return R


def _company_key(before: str, after: str):
    """숫자에 가장 가까운 회사 수치 이름(앞말 우선, '9,000명 배출'처럼 뒷말도). 없으면 None."""
    best = None
    for rx, key, unit in COMPANY_KEYS:
        for m in rx.finditer(before):
            if best is None or m.end() > best[0]:
                best = (m.end(), key, unit)
    if best:
        return best[1], best[2]
    for rx, key, unit in COMPANY_KEYS:
        if rx.search(after):
            return key, unit
    return None


def record_mentions(line: str, recs: list[dict]) -> list[tuple[int, list[dict]]]:
    """줄 안에서 실적을 가리키는 곳: (위치, 후보 실적들). 발주처 이름(같은 발주처 실적이 여럿이면 사업명으로 좁힘) 또는
    사업명(띄어쓰기·약칭 차이는 낱말 60% 이상 겹치면 같은 사업으로 봄)."""
    nline, lw = _norm(line), c.words(line)
    out, seen = [], set()
    by_client = defaultdict(list)
    for r in recs:
        if _norm(r["client"]):
            by_client[_norm(r["client"])].append(r)
    for k, rs in by_client.items():
        if len(k) < 3 or k not in nline:
            continue
        pos = _raw_pos(line, k)
        titled = [r for r in rs if _title_hit(r["title"], nline, lw)]
        group = titled or rs
        out.append((pos, group))
        seen.update(id(r) for r in group)
    for r in recs:   # 발주처 이름 없이 사업명만 쓴 경우
        if id(r) not in seen and _title_hit(r["title"], nline, lw):
            w = sorted(c.words(r["title"]) & lw)
            low = line.lower()
            out.append((min((low.find(x) for x in w if x in low), default=0), [r]))
    return sorted(out, key=lambda x: x[0])


def _title_hit(title: str, nline: str, lw: set) -> bool:
    nt = _norm(title)
    if len(nt) >= 4 and nt in nline:
        return True
    tw = c.words(title)
    return len(tw) >= 2 and len(tw & lw) / len(tw) >= 0.6


def _raw_pos(line: str, normed: str) -> int:
    """공백을 뺀 글자열이 원래 줄에서 시작하는 위치."""
    idx = [j for j, ch in enumerate(line) if not ch.isspace()]
    p = "".join(line[j] for j in idx).find(normed)
    return idx[p] if p >= 0 else 0


def _nearest(mentions, pos: int) -> list[dict]:
    before = [m for m in mentions if m[0] <= pos]
    return (before[-1] if before else mentions[0])[1] if mentions else []


def _rec_value(r: dict, kind: str):
    if kind == "금액":
        return r.get("amount")
    if kind == "인원":
        return _int(r.get("people"))
    parts = [x.strip() for x in str(r.get("period") or "").split("~")]
    if len(parts) != 2:
        return ()
    ym = [re.sub(r"[.\-/]\s*", "-", x)[:7] for x in parts]
    ym = [f"{x[:4]}-{int(x[5:7]):02d}" if re.fullmatch(r"20\d{2}-\d{1,2}.*", x) else x for x in ym]
    return tuple(ym)


def _rec_label(r: dict, cands: list[dict], multi: set = frozenset()) -> str:
    return f"'{r['client']}'" + (f"({r['title']})" if len(cands) > 1 or not r["client"] or r["client"] in multi else "")


def _int(v):
    try:
        return int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return None


def _same(kind, a, b) -> bool:
    if kind == "기간":
        return tuple(a) == tuple(b)
    try:
        return abs(float(a) - float(b)) < 0.5
    except (TypeError, ValueError):
        return str(a) == str(b)


def _show(kind, v) -> str:
    if kind == "금액":
        return won(v)
    if kind == "기간":
        return f"{v[0]} ~ {v[1]}" if isinstance(v, (list, tuple)) else str(v)
    unit = {"인원": "명", "건수": "건", "개수": "개", "개월": "개월", "주": "주", "시간": "시간", "회차": "회", "비율": "%", "점수": "점", "경력": "년"}.get(kind, "")
    return f"{v}{unit}"


def _label(before: str) -> str:
    w = re.findall(r"[가-힣]{2,}", before)
    return w[-1] if w else ""


def _source(n: c.Notice, file: Path | None) -> tuple[Path, int]:
    if file:
        return Path(file), 0
    d = n.ws / c.PARTS["04-4"][0]
    vs = sorted(d.glob("통합제안서_v*.md"), key=lambda p: int(re.search(r"v(\d+)", p.stem).group(1))) if d.exists() else []
    if not vs:
        raise SystemExit("통합본이 없습니다. 제안서 통합을 먼저 실행하거나 --file로 제안서를 지정하세요")
    return vs[-1], int(re.search(r"v(\d+)", vs[-1].stem).group(1))


def _convert(p: Path) -> str:
    md, meta = c.conv.convert_file(p)
    if not md:
        raise SystemExit(f"제안서를 읽지 못했습니다: {p.name} ({'; '.join(meta.get('warnings', []))})")
    return md


def render(R: dict) -> str:
    cn = R["counts"]
    L = [f"# 숫자·사실 검증 — {R['name']}", "",
         f"> 숫자·사실 검증 Agent · {R['generated_at']} · 대상 {R['source']}" + (f" (통합본 v{R['version']})" if R["version"] else "") +
         f" · 회사 자료 DB {'연결됨' if R['db_connected'] else '연결 전 — 회사 숫자는 모두 근거 없음으로 표시됨'}", "",
         f"**{R['status']}** — 불일치 {cn['불일치']} · 근거 없음 {cn['근거 없음']} · 기준일 오래됨 {cn['기준일 오래됨']} · 문서 안 불일치 {cn['문서 안 불일치']}"
         f" (참고: 일치 {cn['일치']} · 발주처 요구치 {cn['발주처 요구치']})", "",
         "> 대표 최종 수치 검수에서는 아래 표시된 항목만 확인하면 됩니다. 단, 표 안·문장 속 숫자는 뽑히지 않을 수 있어(재현율 측정 전), 검증 결과만 믿고 검수를 생략하지 마세요.", ""]
    for cls in FLAGGED:
        rows = [x for x in R["items"] if x["class"] == cls]
        if not rows:
            continue
        L += [f"## {cls} {len(rows)}건", "", "| 줄 | 항목 | 제안서 값 | DB 확정값 | 수정안 | 출처 | 문장 |", "|---|---|---|---|---|---|---|"]
        for x in rows:
            L.append(f"| {x['line']} | {x['what']} | {x['value']} | {x['db'] or '-'} | {x['fix'] or '-'} | {x['source'] or '-'} | {x['text'][:80].replace('|', '/')} |")
        L.append("")
    if not any(x["class"] in FLAGGED for x in R["items"]):
        L += ["표시할 항목이 없습니다.", ""]
    req = [x for x in R["items"] if x["class"] == "발주처 요구치"]
    if req:
        L += [f"<details><summary>발주처 요구치 {len(req)}건 (제안요청서 숫자 — 회사 숫자 아님)</summary>", ""] + [f"- {x['line']}번째 줄: {x['value']} — {x['text'][:70]}" for x in req[:40]] + ["", "</details>", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="숫자·사실 검증 Agent: 통합본(또는 지정 파일)의 숫자를 회사 자료 DB 확정값과 대조")
    ap.add_argument("target", help="공고(예: R26BK01850754-000)")
    ap.add_argument("--file", type=Path, help="검증할 제안서 파일(.md/.docx/.hwpx/.pdf). 없으면 최신 통합본")
    ap.add_argument("--measure", action="store_true", help="재현율 측정: 틀린 숫자를 일부러 넣어 몇 개를 잡는지(결과 step05/재현율_측정.md)")
    a = ap.parse_args(argv)
    if a.measure:
        M = measure(a.target, a.file)
        print(f"{M['name']}: 시험 {M['tests']}건 · 재현율 {M['recall']} · 헛표시율 {M['false_alarm_rate']} · 놓친 것 {len(M['missed'])}건")
        return 0
    R = verify(a.target, a.file)
    print(f"{R['name']}: {R['status']} · " + " · ".join(f"{k} {v}" for k, v in R["counts"].items()))
    print(f"→ {c.conv._rel(c.OUTPUT_DIR / R['notice'] / 'step05' / ('수치검증_v' + str(R['version']) + '.md'))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
