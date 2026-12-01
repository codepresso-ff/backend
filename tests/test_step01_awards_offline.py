"""수집한 공고의 낙찰 결과 · 비슷한 사업 낙찰 이력 오프라인 테스트 (임시 DB, 가짜 API).

    .\\.venv\\Scripts\\python tests\\test_step01_awards_offline.py
"""

import datetime as dt
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_award_history as aw  # noqa: E402
import step01_bid_collector as s01  # noqa: E402
import step03_rfp_analyzer as s03  # noqa: E402

NOW = dt.datetime(2026, 12, 1, 9, 0)
NOTICES = [  # (공고번호, 공고명, 수요기관, 개찰일시, 상태, 사업 라인)
    ("R26BK00000001", "2026 교원 생성형 AI 활용 연수 운영 용역", "○○교육청", "2026-11-20 11:00:00", "수집됨", "AI·디지털 교육 운영"),
    ("R26BK00000002", "대학 교수 AI 역량강화 연수 위탁운영", "한빛대학교", "2026-11-21 11:00:00", "수집됨", "AI·디지털 교육 운영"),
    ("R26BK00000003", "청사 시설 청소 용역", "○○시청", "2026-11-22 11:00:00", "제외됨", ""),          # 제외 → 묻지 않음
    ("R26BK00000004", "직원 리더십 교육", "한빛대학교", "2026-11-23 11:00:00", "수집됨", ""),           # 낙찰 아직 없음
    ("R26BK00000005", "AI 교육 운영", "바다시청", "2026-12-05 11:00:00", "수집됨", ""),                 # 개찰 전 → 묻지 않음
    ("R26BK00000009", "제3기 교수 AI 역량강화 연수 운영 용역", "한빛대학교", "2026-12-20 11:00:00", "대표 검토 대기", "AI·디지털 교육 운영"),
]
AWARDS = {
    "R26BK00000001": {"bidwinnrNm": "다른교육(주)", "bidwinnrBizno": "1234567890", "sucsfbidAmt": "52000000", "sucsfbidRate": "93.1", "prtcptCnum": "5"},
    "R26BK00000002": {"bidwinnrNm": "다른교육(주)", "bidwinnrBizno": "1234567890", "sucsfbidAmt": "88000000", "sucsfbidRate": "95.5", "prtcptCnum": "4"},
}


class FakeClient:
    def __init__(self):
        self.calls, self.asked = 0, []

    def _get(self, op, params):
        assert op == aw.OP and params["inqryDiv"] == "4"
        self.calls += 1
        no = params["bidNtceNo"]
        self.asked.append(no)
        a = AWARDS.get(no)
        n = next(x for x in NOTICES if x[0] == no)
        return {"items": [{"bidNtceNo": no, "bidNtceOrd": "000", "bidNtceNm": n[1], "dminsttNm": n[2], "rlOpengDt": n[3], "fnlSucsfDate": n[3][:10],
                           "bidwinnrCeoNm": "누구", "bidwinnrAdrs": "어딘가", **a}] if a else [], "total": 1 if a else 0}


def test_sync_and_similar(tmp=ROOT / "tests" / "_tmp_awards"):
    tmp.mkdir(parents=True, exist_ok=True)
    orig = s01.DB_PATH
    s01.DB_PATH = tmp / "test.db"
    try:
        con = s01.connect()
        for no, name, org, opened, status, lines in NOTICES:
            con.execute("INSERT INTO notices (bid_no, bid_ord, name, dminstt, openg_dt, status, lines) VALUES (?,?,?,?,?,?,?)", (no, "000", name, org, opened, status, lines))
        con.commit()
        con.close()
        assert aw.find_similar("아무거나") is None                                   # 조회 전
        fc = FakeClient()
        r = aw.sync(now=NOW, client=fc)
        assert sorted(fc.asked) == ["R26BK00000001", "R26BK00000002", "R26BK00000004"]   # 제외 · 개찰 전 · 대표 검토 대기(개찰 전)는 안 물음
        assert r["found"] == 2 and r["total"] == 2
        fc2 = FakeClient()
        aw.sync(now=NOW, client=fc2)
        assert fc2.asked == []                                                         # 같은 날 다시 안 물음, 낙찰 나온 공고는 다시 안 물음
        fc3 = FakeClient()
        aw.sync(now=NOW + dt.timedelta(days=1), client=fc3)
        assert fc3.asked == ["R26BK00000004"]                                          # 낙찰 아직 없는 공고만 다음 날 다시
        aw.sync(now=NOW + dt.timedelta(days=100), client=FakeClient())
        aw.sync(now=NOW + dt.timedelta(days=101), client=(fc4 := FakeClient()))
        assert "R26BK00000004" not in fc4.asked                                       # 개찰 후 90일 지나면 그만(나중에 개찰한 공고만 물음)
        con = s01.connect()
        assert "누구" not in str([tuple(x) for x in con.execute("SELECT * FROM awards")])                # 대표자 · 주소 저장 안 함
        con.close()
        # 비슷한 사업: 같은 기관 + 같은 사업 라인 + 공통 낱말
        m = aw.find_similar("제3기 교수 AI 역량강화 연수 운영 용역", "한빛대학교", "R26BK00000009", lines="AI·디지털 교육 운영")
        assert m["count"] == 2 and m["items"][0]["bid_no"] == "R26BK00000002" and m["items"][0]["same_org"]
        assert m["top_winners"][0] == ("다른교육(주)", 2) and m["median_rate"] == 94.3
        adv, risk, line = aw.market_lines(m)
        assert "다른교육(주)(2)" in line and adv == [] and risk == []                 # 같은 기관에서 2번은 아님
        assert "없음" in aw.market_lines(aw.find_similar("청사 시설 경비", "○○시청"))[2]
        # 공고 요약에 붙음
        out = tmp / "R26BK00000009-000"
        out.mkdir()
        S = s03.build_summary(out, {"name": "제3기 교수 AI 역량강화 연수 운영 용역", "info": {}, "requirements": []}, {},
                              {"bid_no": "R26BK00000009", "name": "제3기 교수 AI 역량강화 연수 운영 용역", "dminstt": "한빛대학교", "lines": "AI·디지털 교육 운영"},
                              today=NOW.date())
        assert S["market"]["count"] == 2
        md = "\n".join(s03._summary_top(S))
        assert "**비슷한 사업 낙찰 이력**" in md and "다른교육(주)" in md and "같은 기관" in md
    finally:
        s01.DB_PATH = orig
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
