"""STEP 07 (A11 회고) 오프라인 테스트 — 임시 폴더에서 실행(실제 결과물 · 알림함 · 회고 DB를 건드리지 않음).

    .\\.venv\\Scripts\\python tests\\test_step07_offline.py
"""

import datetime as dt
import json
import shutil
import os
import sys
from pathlib import Path

os.environ["PROPOSAL_AI"] = "0"   # AI 본문 초안(Claude API)을 부르지 않음 — test_hwpx_ai_offline이 가짜 클라이언트로 따로 시험
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_bid_collector as s01  # noqa: E402
import step04_common as c  # noqa: E402
import step04_proposal_writer as a07  # noqa: E402
import step07_retrospective as a11  # noqa: E402

NID = "R26BK01850754-000"   # 전남대 AI MASTER

OPINION = """수행 실적의 구체성이 부족함.
교육과정 설계는 체계적이고 우수함.
강사진 구성이 적절하나 품질보증 인력이 불명확함.
개인정보 보안 대책이 미흡함.
전반적으로 무난함."""


def _items():
    rfp = json.loads((ROOT / "data" / "output" / NID / "step03_RFP분석.json").read_text(encoding="utf-8"))
    return [e for e in rfp["evaluation"]["items"] if e.get("score")]


def test_opinion_to_item():
    items = _items()
    m = lambda s: a11._match_item(s, items)  # noqa: E731
    assert m("교육과정 설계는 체계적이고 우수함.") == "교육과정 설계"                    # 이름이 그대로
    assert m("수행 실적의 구체성이 부족함.") == "최근 3년 유사실적"                       # '실적' ↔ '유사실적', 동점이면 배점 큰 항목
    assert m("교수 대상 특화 실적이 1건뿐임.").startswith("최근 3년 대학 교수 AI 재교육 특화실적")
    assert m("개인정보 보안 대책이 미흡함.") == "교육운영·품질·보안"
    assert m("추진 일정이 촉박해 보임.") == "사업이해 및 추진전략"
    assert m("전반적으로 무난함.") == "전체"
    assert a11.NEG.search("실적이 1건뿐임") and a11.NEG.search("구체적이지 않음") and not a11.NEG.search("체계적이고 우수함")


def test_parse_form():
    f = a11.parse_form("## 1. 점수표\n\n| 평가항목 | 배점 | 우리 점수 | 1위 점수 |\n|---|---|---|---|\n| 교육과정 설계 | 25 | 17.5 | 22 |\n| 사업이해 및 추진전략 | 15 |  |  |\n\n"
                       "## 2. 평가 의견\n\n결과 통보 메일 · 평가 의견을 받은 그대로 붙여 넣으세요(고치지 말고).\n\n좋음\n\n"
                       "## 3. 발표 질의응답\n\n- Q: 보조강사는 몇 명?\n  A: 4명입니다\n- Q: \n\n## 4. 담당자 회고\n\n- 잘된 점: 발표 준비\n- 아쉬운 점: \n")
    assert f["scores"] == [{"item": "교육과정 설계", "max": 25.0, "ours": 17.5, "top": 22.0}]   # 빈 점수 줄은 뺌
    assert f["opinion"] == "좋음" and f["qa"] == [{"q": "보조강사는 몇 명?", "a": "4명입니다"}] and f["retro"] == {"good": ["발표 준비"], "bad": []}


def test_full_flow(tmp=ROOT / "tests" / "_tmp_step07"):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    (dst / "step06").mkdir()
    orig = (c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH, c.CONFIRMED_DIR)
    c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH, c.CONFIRMED_DIR = tmp / "output", tmp / "outbox.jsonl", tmp / "kb.json", tmp / "확정본"
    try:
        # 제출 완료 전에는 조회하지 않음
        (dst / "step06" / "status.json").write_text(json.dumps({"status": "검수 완료"}), encoding="utf-8")
        assert a11.poll(fetch=lambda n: {"result": "탈락"}) == []
        (dst / "step06" / "status.json").write_text(json.dumps({"status": "제출 완료", "status_final": "제출 완료"}), encoding="utf-8")
        # API를 쓸 수 없으면 매니저에게 직접 입력 안내(한 번만)
        def boom(n):
            raise RuntimeError("HTTP Error 403: Forbidden")
        assert a11.poll(fetch=boom) == [] and a11.poll(fetch=boom) == []
        ev = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert sum(1 for e in ev if "직접 입력" in e["message"]) == 1
        # 결과 조회 → 탈락 · 회고 양식 · 알림(탈락은 대표에게도)
        assert a11.poll(fetch=lambda n: {"result": "탈락", "winner": "다른교육(주)", "amount": 132000000, "source": "테스트"}) == [NID]
        st = a11.load_state(c.Notice(NID))
        assert st["status"] == "탈락" and st["result"]["winner"] == "다른교육(주)"
        form = (dst / "step07" / "회고_입력양식.md").read_text(encoding="utf-8")
        assert "| 교육과정 설계 | 25 |  |  |" in form and "## 2. 평가 의견" in form
        ev = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert {e["to"] for e in ev if e["type"] == "step07_result" and "탈락" in e["message"]} >= {"사업운영팀 매니저", "대표"}
        # 7일 넘게 회고가 없으면 알림
        a11.poll(today=dt.date.today() + dt.timedelta(days=8))
        assert any(json.loads(x)["type"] == "step07_remind" for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines())
        # 차별화 방향을 골라 둔 상태(제안서 작성 단계)
        a07.draft(NID)
        a07.choose(NID, "1", "서하늘")
        # 회고 입력 → 강점 · 약점 · 개선 방향 · 차별화 성과
        filled = (form.replace("| 최근 3년 유사실적 | 6 |  |  |", "| 최근 3년 유사실적 | 6 | 3 | 6 |")
                  .replace("| 교육과정 설계 | 25 |  |  |", "| 교육과정 설계 | 25 | 23 | 22 |")
                  .replace("받은 그대로 붙여 넣으세요(고치지 말고).", "받은 그대로 붙여 넣으세요(고치지 말고).\n\n" + OPINION)
                  .replace("- Q: ", "- Q: 보조강사 4명 배치 계획은?").replace("  A: ", "  A: 운영 보조 2명, 실습 보조 2명")
                  .replace("- 아쉬운 점: ", "- 아쉬운 점: 실적 표가 길기만 했음"))
        p = tmp / "회고입력.md"
        p.write_text(filled, encoding="utf-8")
        try:
            a11.confirm(NID, "매니저")
            raise AssertionError("입력 없이 회고 완료")
        except SystemExit:
            pass
        R = a11.submit_input(NID, p, "매니저")
        k = {v["item"]: v for v in R["analysis"]["items"]}
        assert k["최근 3년 유사실적"]["kind"] == "약점" and "구체 사례" in k["최근 3년 유사실적"]["improve"] and "1위보다 3점" in k["최근 3년 유사실적"]["improve"]
        assert k["교육과정 설계"]["kind"] == "강점" and k["교육운영·품질·보안"]["kind"] == "약점"
        assert R["opinion_raw"] == OPINION                                                  # 원문 그대로
        assert R["analysis"]["differentiation"]["result"] == "탈락" and R["analysis"]["qa"][0]["q"] == "보조강사 4명 배치 계획은?"
        md = (dst / "step07" / "회고.md").read_text(encoding="utf-8")
        assert "## 다음 제안에서 고칠 것" in md and "STEP" not in md
        assert (dst / "step07" / "회고입력_원문_v1.md").read_text(encoding="utf-8") == filled
        # 확인 → 회고 완료 · 회고 DB
        assert a11.confirm(NID, "매니저")["status"] == "회고 완료"
        kb = json.loads(a11.KB_PATH.read_text(encoding="utf-8"))
        assert {x["kind"] for x in kb["lessons"]} >= {"약점", "강점", "발표 질문"} and len(kb["differentiation"]) == 1
        a11.confirm(NID, "매니저")                                                           # 다시 확인해도 중복 저장 안 함
        assert len(json.loads(a11.KB_PATH.read_text(encoding="utf-8"))["differentiation"]) == 1
        # 다음 제안: 차별화 후보에 지난 회고가 붙음
        L = a11.lessons_for("최근 3년 유사실적 수행 실적")
        assert L["fix"] and L["fix"][0]["item"] == "최근 3년 유사실적"
        R7 = a07.draft(NID)
        assert any(x["lessons"]["fix"] or x["lessons"]["good"] for x in R7["differentiation"])
        diff_md = (dst / "step04" / "04-3_제안서작성" / "A07_차별화.md").read_text(encoding="utf-8") if (dst / "step04" / "04-3_제안서작성").exists() else \
            next((dst / "step04").glob("04-3*/A07_차별화.md")).read_text(encoding="utf-8")
        assert "지난 회고" in diff_md
    finally:
        c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH, c.CONFIRMED_DIR = orig
        shutil.rmtree(tmp, ignore_errors=True)


def _api_rows(ours_rank=2, award=False, prog="개찰완료"):
    """나라장터 낙찰정보 API 응답 모양(2026-12-01 실제 응답 필드). 우리 회사 = 러닝메이트랩."""
    b = {"bidNtceNo": "R26BK01850754", "bidNtceOrd": "000"}
    opening = [{**b, "progrsDivCdNm": prog, "opengDt": "2026-12-08 11:00:00", "prtcptCnum": "3"}]
    names = ["다른교육(주)", "주식회사 셋째", "러닝메이트랩"]
    names.insert(ours_rank - 1, names.pop(2))
    scores = [("79.25", "8.8083", "88.0583"), ("77.25", "9.2416", "86.4916"), ("70.5", "9.9", "80.4")]
    ranks = [{**b, "opengRank": str(i + 1), "prcbdrNm": nm, "prcbdrBizno": "", "prcbdrCeoNm": "누구", "techEvlVal": t, "bidPrceEvlVal": p, "totalEvlAmtVal": s,
              "bidprcAmt": "", "bidprcrt": "", "rmrk": "정상"} for i, (nm, (t, p, s)) in enumerate(zip(names, scores))]
    aw = [{**b, "bidwinnrNm": names[0], "bidwinnrBizno": "", "sucsfbidAmt": "132000000", "sucsfbidRate": "94.2"}] if award else []
    return opening, ranks, aw


def test_api_interpret(tmp=ROOT / "tests" / "_tmp_step07a"):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    (dst / "step06").mkdir()
    (dst / "step06" / "status.json").write_text(json.dumps({"status": "제출 완료", "status_final": "제출 완료"}), encoding="utf-8")
    orig = (c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH)
    c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH = tmp / "output", tmp / "outbox.jsonl", tmp / "kb.json"
    try:
        n = c.Notice(NID)
        # 유찰 · 재입찰 · 개찰 명단에 없음
        o, _, _ = _api_rows(prog="유찰")
        r = a11.interpret(n, o, [], [], [{"bidNtceNo": "R26BK01850754", "bidNtceOrd": "000", "nobidRsn": "단독 응찰"}], [])
        assert r["result"] == "유찰" and r["reason"] == "단독 응찰"
        o, _, _ = _api_rows(prog="재입찰")
        r = a11.interpret(n, o, [], [], [], [{"bidNtceNo": "R26BK01850754", "bidNtceOrd": "000", "bidClseDt": "2026-12-20 10:00", "opengDt": "2026-12-20 11:00"}])
        assert r["result"] is None and r["stage"] == "재입찰" and r["rebid"]["deadline"] == "2026-12-20 10:00"
        o, rk, _ = _api_rows()
        assert "명단에 우리 회사 없음" in a11.interpret(n, o, [x for x in rk if "러닝" not in x["prcbdrNm"]], [], [], [])["stage"]
        assert a11.interpret(n, [], [], [], [], []) is None                                       # 개찰 전
        # 개찰 2위 · 협상 중 → 단계 알림(한 번만) → 낙찰 확정되면 탈락 + 점수 차
        assert a11.poll(fetch=lambda n_: a11.interpret(n_, *_api_rows(), [], [])) == []
        a11.poll(fetch=lambda n_: a11.interpret(n_, *_api_rows(), [], []))
        st = a11.load_state(n)
        assert st["status"].startswith("결과 대기 · 개찰 2위") and st["opening"]["ours"]["tech"] == 77.25
        ev = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        stage = [e for e in ev if e["type"] == "step07_opening"]
        assert len(stage) == 2 and "우리 2위/3곳" in stage[0]["message"] and "1위 기술 79.25" in stage[0]["message"]   # 매니저 · 대표 각 1번
        assert all("누구" not in json.dumps(st, ensure_ascii=False) for _ in [0])                 # 다른 업체 대표자 이름은 안 남김
        assert a11.poll(fetch=lambda n_: a11.interpret(n_, *_api_rows(award=True), [], [])) == [NID]
        st = a11.load_state(n)
        assert st["status"] == "탈락" and st["result"]["winner"] == "다른교육(주)" and st["result"]["amount"] == 132000000
        g = a11.gap_summary(st["opening"])
        assert g["where"] == "기술" and g["tech_gap"] == 2.0 and "가격은 우리가 앞섬" in g["text"]
        form = (dst / "step07" / "회고_입력양식.md").read_text(encoding="utf-8")
        assert "주로 기술에서 밀림" in form
        p = tmp / "in.md"
        p.write_text(form.replace("- 아쉬운 점: ", "- 아쉬운 점: 설계 설명이 짧았음"), encoding="utf-8")
        R = a11.submit_input(NID, p, "매니저")
        md = (dst / "step07" / "회고.md").read_text(encoding="utf-8")
        assert "## 개찰 결과 (나라장터)" in md and "**러닝메이트랩 (우리)**" in md
        a11.confirm(NID, "매니저")
        kb = json.loads(a11.KB_PATH.read_text(encoding="utf-8"))
        assert any(x["item"] == "기술 평가" and x["kind"] == "약점" for x in kb["lessons"])
        # 우리가 1위로 낙찰
        o, rk, aw = _api_rows(ours_rank=1, award=True)
        r = a11.interpret(n, o, rk, aw, [], [])
        assert r["result"] == "낙찰" and a11.gap_summary(r)["where"] == "1위"
    finally:
        c.OUTPUT_DIR, s01.OUTBOX, a11.KB_PATH = orig
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    # 고정 공고(NID)의 STEP 02·03 결과는 저장소에 없고 실제 수집 데이터에만 있음 → 없으면 그 공고를 쓰는 테스트는 건너뜀
    import inspect
    if not (Path(__file__).resolve().parent.parent / "data" / "output" / NID / "step03_RFP분석.json").exists():
        skipped = [v.__name__ for v in tests if any(x in inspect.getsource(v) for x in ("NID", "_sandbox", "_items()"))]
        tests = [v for v in tests if v.__name__ not in skipped]
        print(f"  (공고 {NID} 결과 없음: {', '.join(skipped)} 건너뜀 — tests/test_step04_07_flow_offline.py 가 예시 공고로 같은 흐름을 확인)")
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
