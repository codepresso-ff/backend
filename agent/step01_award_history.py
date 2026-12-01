"""STEP 01 · A13 낙찰 이력 Agent — 수집한 공고의 낙찰 결과 (비슷한 사업을 누가, 얼마에 땄는지)

우리가 공고 목록으로 수집한 공고(제외 · 취소 빼고) 중 개찰이 지난 공고만, 조달청 낙찰정보서비스 '낙찰된 목록 현황 용역조회'
(getScsbidListSttusServc, 조회구분 4 = 공고번호)로 낙찰 결과를 받아 공고 DB(data/proposal.db)의 awards 표에 쌓습니다.
공고 요약이 '비슷한 사업 낙찰 이력'(같은 기관 · 비슷한 사업명)을 여기서 찾습니다.

- 공고 하나에 1회 호출. 낙찰이 나온 공고는 다시 묻지 않고, 아직 없으면(협상 중 · 유찰) 하루 한 번 개찰 후 90일까지 다시 묻습니다.
- 매일 정기 수집 뒤 자동으로 돕니다. 이력의 깊이는 공고 수집을 시작한 날부터입니다.
- 업체는 업체명 · 사업자번호만 저장합니다(대표자 · 주소 · 전화 · 담당자는 버림).

사용법
    python agent/step01_award_history.py sync                 # 개찰 지난 수집 공고의 낙찰 결과 받기
    python agent/step01_award_history.py find R26BK01850754   # 이 공고와 비슷한 사업 낙찰 이력
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402

ENDPOINT = "https://apis.data.go.kr/1230000/as/ScsbidInfoService"
OP = "getScsbidListSttusServc"
COMPANY = "러닝메이트랩"
# 사업명에 늘 붙는 말 — 비슷한 사업을 찾을 때 세지 않음
GENERIC = set("용역 사업 위탁 운영 교육 과정 프로그램 지원 추진 관리 수행 연간 대행 기관 센터 산학협력단 대학교 학교 재단 진흥원 공단 공사 "
              "및 등 의 위한 대한 관련 통한 제공 실시 시행 계약 단가 년도 차년도 하반기 상반기".split())


def ensure_table(con) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS awards (
        bid_no TEXT, bid_ord TEXT, name TEXT, winner TEXT, winner_bizno TEXT, rate REAL, amount INTEGER, participants INTEGER,
        open_dt TEXT, dminstt TEXT, dminstt_cd TEXT, fnl_date TEXT, rgst_dt TEXT, PRIMARY KEY (bid_no, bid_ord, winner_bizno))""")
    con.execute("CREATE TABLE IF NOT EXISTS award_checked (bid_no TEXT PRIMARY KEY, checked_at TEXT, found INTEGER)")


def _num(v):
    try:
        return float(str(v).replace(",", "")) if str(v).strip() else None
    except ValueError:
        return None


def to_row(x: dict) -> tuple:
    amt = _num(x.get("sucsfbidAmt"))
    return (x.get("bidNtceNo", ""), str(x.get("bidNtceOrd", "000")).zfill(3), re.sub(r"\s+", " ", x.get("bidNtceNm", "")).strip(), x.get("bidwinnrNm", ""),
            re.sub(r"\D", "", x.get("bidwinnrBizno", "")), _num(x.get("sucsfbidRate")), int(amt) if amt else None, int(_num(x.get("prtcptCnum")) or 0),
            x.get("rlOpengDt", ""), x.get("dminsttNm", ""), x.get("dminsttCd", ""), x.get("fnlSucsfDate", ""), x.get("rgstDt", ""))


def save(con, items: list[dict]) -> int:
    ensure_table(con)
    rows = [to_row(x) for x in items if x.get("bidNtceNo") and x.get("bidwinnrNm")]
    con.executemany("INSERT OR REPLACE INTO awards VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    return len(rows)


RECHECK_DAYS = 90


def targets(con, now: dt.datetime) -> list[str]:
    """낙찰 결과를 물어볼 공고: 수집한 공고(제외 · 취소 빼고) 중 개찰이 지났고, 아직 낙찰을 못 찾았고, 오늘 안 물어봤고, 개찰 후 90일 안."""
    ensure_table(con)
    rows = con.execute("""SELECT n.bid_no, n.openg_dt, c.checked_at, c.found FROM notices n LEFT JOIN award_checked c ON c.bid_no = n.bid_no
                          WHERE n.status NOT IN ('제외됨', '취소') AND IFNULL(n.openg_dt, '') != '' AND n.openg_dt <= ?""",
                       (now.isoformat(sep=" ", timespec="seconds"),)).fetchall()
    out = []
    for bid, opened, checked, found in rows:
        if found:
            continue
        if checked and checked[:10] == now.date().isoformat():
            continue
        try:
            if checked and (now - dt.datetime.fromisoformat(opened[:19])).days > RECHECK_DAYS:
                continue
        except ValueError:
            pass
        out.append(bid)
    return out


def sync(now: dt.datetime | None = None, client=None, limit: int = 300) -> dict:
    """개찰 지난 수집 공고마다 공고번호로 낙찰 결과를 묻습니다(공고당 1회)."""
    now = now or dt.datetime.now()
    cl = client or s01.G2BClient(s01.load_service_key(), num_of_rows=100)
    old = s01.ENDPOINT
    s01.ENDPOINT = ENDPOINT
    con = s01.connect()
    found, failed = 0, []
    try:
        todo = targets(con, now)[:limit]
        for bid in todo:
            try:
                items = [x for x in cl._get(OP, {"numOfRows": 100, "pageNo": 1, "inqryDiv": "4", "bidNtceNo": bid})["items"] if x.get("bidNtceNo") == bid]
            except Exception as e:   # 한 건이 실패해도 나머지는 계속(내일 다시)
                failed.append(f"{bid}: {str(e)[:80]}")
                continue
            if items:
                save(con, items)
                found += 1
            con.execute("INSERT OR REPLACE INTO award_checked VALUES (?, ?, ?)", (bid, now.isoformat(timespec="seconds"), 1 if items else 0))
            con.commit()
        total = con.execute("SELECT COUNT(*) FROM awards").fetchone()[0]
    finally:
        s01.ENDPOINT = old
        con.close()
    return {"asked": len(todo), "found": found, "total": total, "failed": failed, "calls": getattr(cl, "calls", 0)}


# ---------------------------------------------------------------------------
# 비슷한 사업 찾기
# ---------------------------------------------------------------------------

def words(text: str) -> set[str]:
    out = set()
    for t in re.findall(r"[A-Za-z][A-Za-z0-9+#]{1,}|[가-힣]{2,}", text or ""):
        t = re.sub(r"(을|를|이|가|은|는|의|에|로|으로|과|와|및)$", "", t)
        if len(t) >= 2 and t not in GENERIC:
            out.add(t.lower())
    return out


def _line_set(s: str) -> set[str]:
    """'공고 유형 / 사업 · 사업'(또는 옛 'A, B') → {유형, 사업, …}"""
    return {x.strip() for x in re.split(r"\s*/\s*|\s*·\s*|,\s*", s or "") if x.strip() and x.strip() != "기타 유형"}


def _org_key(s: str) -> str:
    return re.sub(r"\s+|\(.*?\)|산학협력단", "", s or "")


def _won(n) -> str:
    if not n:
        return "-"
    return f"{n / 1e8:.1f}억 원" if n >= 1e8 else f"{n / 1e4:,.0f}만 원"


def find_similar(name: str, org: str = "", exclude: str = "", limit: int = 5, con=None, lines: str = "") -> dict | None:
    """비슷한 사업: 비슷한 사업명(공통 낱말 2개 이상이고 공고명 낱말의 40% 이상), 같은 수요기관이거나 같은 사업 라인이면 공통 낱말 1개 이상.
    낙찰 이력이 하나도 없으면 None(동기화 전)."""
    own = con is None
    con = con or s01.connect()
    try:
        ensure_table(con)
        if not con.execute("SELECT 1 FROM awards LIMIT 1").fetchone():
            return None
        nw = words(name)
        ok = _org_key(org)
        rows = con.execute("""SELECT a.bid_no, a.name, a.winner, a.winner_bizno, a.rate, a.amount, a.participants, a.open_dt, a.dminstt, a.fnl_date,
                              IFNULL(n.lines, '') FROM awards a LEFT JOIN notices n ON n.bid_no = a.bid_no WHERE a.bid_no != ?""", (exclude or "",)).fetchall()
        since = con.execute("SELECT MIN(fnl_date), MAX(fnl_date), COUNT(*) FROM awards").fetchone()
    finally:
        if own:
            con.close()
    hits = []
    for r in rows:
        same_org = bool(ok) and _org_key(r[8]) == ok
        same_line = bool(lines) and bool(_line_set(lines) & _line_set(r[10]))
        k = nw & words(r[1])
        ratio = len(k) / len(nw) if nw else 0
        if (len(k) >= 2 and ratio >= 0.4) or ((same_org or same_line) and len(k) >= 1):
            hits.append({"bid_no": r[0], "name": r[1], "winner": r[2], "rate": r[4], "amount": r[5], "participants": r[6], "date": r[9] or (r[7] or "")[:10],
                         "org": r[8], "same_org": same_org, "same_line": same_line, "common": sorted(k),
                         "score": round(ratio + (0.5 if same_org else 0) + (0.3 if same_line else 0), 3),
                         "us": COMPANY in (r[2] or "")})
    hits.sort(key=lambda h: (-h["score"], h["date"]), reverse=False)
    hits.sort(key=lambda h: -h["score"])
    wins = Counter(h["winner"] for h in hits)
    rates = [h["rate"] for h in hits if h["rate"]]
    org_hits = [h for h in hits if h["same_org"]]
    repeat = [(w, k) for w, k in Counter(h["winner"] for h in org_hits).most_common() if k >= 2 and COMPANY not in w]
    return {"basis": {"from": since[0], "to": since[1], "count": since[2]}, "count": len(hits), "same_org": len(org_hits),
            "top_winners": wins.most_common(3), "median_rate": round(statistics.median(rates), 2) if rates else None,
            "our_wins": sum(1 for h in hits if h["us"]), "repeat_at_org": repeat, "items": hits[:limit]}


def market_lines(m: dict | None) -> tuple[list[dict], list[dict], str]:
    """공고 요약용: (유리한 점, 리스크, 한 줄 요약)."""
    if not m or not m["count"]:
        return [], [], ("비슷한 사업 낙찰 이력 없음" + (f" (수집한 공고의 낙찰 {m['basis']['count']:,}건 중 — 공고 수집을 시작한 뒤로 쌓이는 중)" if m else " (낙찰 결과 조회 전)"))
    b = m["basis"]
    basis = f"나라장터 낙찰정보 — 수집한 공고의 낙찰 {b['count']:,}건({b['from']}~{b['to']}) 중 비슷한 사업 {m['count']}건"
    adv, risk = [], []
    if m["our_wins"]:
        adv.append({"text": f"비슷한 사업을 우리가 {m['our_wins']}번 낙찰", "basis": basis})
    for w, k in m["repeat_at_org"][:1]:
        risk.append({"text": f"같은 기관 비슷한 사업을 {w}가 {k}번 낙찰 — 기존 수행사 강세", "basis": basis})
    top = ", ".join(f"{w}({k})" for w, k in m["top_winners"])
    line = f"비슷한 사업 {m['count']}건(같은 기관 {m['same_org']}) · 자주 딴 업체 {top}" + (f" · 낙찰률 중간값 {m['median_rate']:g}%" if m["median_rate"] else "")
    return adv, risk, line


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="나라장터 용역 낙찰 이력")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("sync")
    b = sp.add_parser("find")
    b.add_argument("bid_no")
    x = ap.parse_args(argv)
    if x.cmd == "sync":
        r = sync()
        print(f"낙찰 결과: 공고 {r['asked']}건 조회 → 낙찰 나온 공고 {r['found']}건 · 저장된 낙찰 {r['total']:,}건 · API 호출 {r['calls']}회" + (f" · 실패 {len(r['failed'])}건" if r["failed"] else ""))
        for f in r["failed"]:
            print("  -", f)
    else:
        con = s01.connect()
        row = con.execute("SELECT name, dminstt, ntce_instt, lines FROM notices WHERE bid_no=?", (re.sub(r"-\d+$", "", x.bid_no),)).fetchone()
        con.close()
        if not row:
            raise SystemExit("공고 DB에 없는 공고입니다")
        m = find_similar(row[0], row[1] or row[2], re.sub(r"-\d+$", "", x.bid_no), lines=row[3] or "")
        print(market_lines(m)[2])
        for h in (m or {}).get("items", []):
            print(f"  {h['date']} {'[같은 기관] ' if h['same_org'] else ''}{h['name'][:50]} → {h['winner']} {_won(h['amount'])} 낙찰률 {h['rate']}% (공통: {', '.join(h['common'])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
