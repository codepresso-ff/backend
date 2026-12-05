"""제안 진행 전체 흐름(STEP 04~07)을 사이트 요청 경로(web_inputs.work_action)로 — 예시 공고(01_예시공고)로 임시 폴더에서.

참여 확정 → A05·A06·A07 초안 → 담당자 작업 완료 표시(권한) → A08 통합 → A09 숫자 검증 → A10 제출 검수 → 대표 승인 → 투찰·제출 완료
→ A11 결과 · 회고 입력 · 회고 확인, 그리고 화면 문서(work_export.build)가 단계마다 맞게 바뀌는지 봅니다.

    python tests/test_step04_07_flow_offline.py
"""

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
import step07_retrospective as a11  # noqa: E402
import web_inputs as wi  # noqa: E402
import work_export as we  # noqa: E402

NID = "01_예시공고"   # 저장소 예시 공고(STEP 02·03 결과가 data/output 에 있음)


def _sandbox(tmp: Path):
    shutil.rmtree(tmp, ignore_errors=True)
    dst = tmp / "output" / NID
    dst.mkdir(parents=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        if (ROOT / "data" / "output" / NID / f).exists():
            shutil.copy2(ROOT / "data" / "output" / NID / f, dst / f)
    orig = (c.OUTPUT_DIR, c.CONFIRMED_DIR, c.STEP00_HANDOFF, s01.OUTBOX, a11.KB_PATH)
    c.OUTPUT_DIR, c.CONFIRMED_DIR, c.STEP00_HANDOFF = tmp / "output", tmp / "확정본", tmp / "handoff.jsonl"
    s01.OUTBOX, a11.KB_PATH = tmp / "outbox.jsonl", tmp / "회고DB.json"
    return orig


def _restore(orig):
    c.OUTPUT_DIR, c.CONFIRMED_DIR, c.STEP00_HANDOFF, s01.OUTBOX, a11.KB_PATH = orig


def _expect_fail(fn, *a, has=""):
    try:
        fn(*a)
    except SystemExit as e:
        assert has in str(e), str(e)
        return
    raise AssertionError(f"실패해야 함: {a}")


def test_part_view():
    assert we.part_view("04-1", {"status": "작성 중", "history": [{"by": ""}]}) == "초안 준비됨"
    assert we.part_view("04-1", {"status": "작성 중", "history": [{"by": ""}, {"by": "문가람"}]}) == "작업 중"
    assert we.part_view("04-2", {"status": "확정"}) == "작업 완료"
    assert we.part_view("04-4", {"status": "요청됨"}) == "통합 대기"
    assert we.part_view("04-4", {"status": "통합 완료 · 규격 확인 필요"}).startswith("통합 완료")


def test_targets_ignore_bare_commas():
    import step04_curriculum as a05
    g = a05.targets([{"id": "R1", "text": "대상: 재학생, 교직원 등 , 명 내외 · 총 1,200시간 · 30명 이상"}])   # ', 명'(숫자 없음)에서 멈추지 않음
    assert g["hours"]["value"] == 1200 and g["people"]["value"] == 30


def test_flow_via_site_inputs(tmp=ROOT / "tests" / "_tmp_flow"):
    if not (ROOT / "data" / "output" / NID / "step03_RFP분석.json").exists():
        print(f"  ({NID} 결과 없음: 건너뜀)")
        return
    orig = _sandbox(tmp)
    try:
        assert we.build(NID) is None                                       # 참여 전: 작업 문서 없음
        wa = wi.work_action
        assert "04-1 초안" in wa(NID, "draft", "자동", "", {})               # 참여 확정 → 세 초안
        d = we.build(NID)
        assert [d["parts"][k]["view"] for k in ("04-1", "04-2", "04-3", "04-4")] == ["초안 준비됨"] * 3 + ["통합 대기"]
        assert d["w1"]["draft"] and d["w2"]["documents"] and d["w3"]["phone"]["questions"] and d["w3"]["sections"]
        _expect_fail(wa, NID, "complete", "오은재", "edu", {"part": "04-2"}, has="그 담당자만")       # 남의 작업 완료 표시 불가
        _expect_fail(wa, NID, "integrate", "서하늘", "biz", {}, has="통합 대기")                     # 세 명 완료 전 통합 불가
        q = d["w3"]["phone"]["questions"][0]["id"]
        assert q in wa(NID, "answer", "서하늘", "biz", {"qid": q, "text": "서면 질의로 받겠습니다.", "who": "사업단 담당자", "call_at": "2026-12-01 10:30"})
        did = d["w3"]["differentiation"][0]["id"]
        wa(NID, "choose", "서하늘", "biz", {"did": did})
        rows = [{"n": r["n"], "topic": r["topic"], "content": r["content"], "hours": r["hours"]} for r in d["w1"]["draft"]]
        wa(NID, "complete", "문가람", "edu", {"part": "04-1", "rows": rows, "instructors": [d["w1"]["instructors"][0]["name"]]})
        wa(NID, "complete", "오은재", "admin", {"part": "04-2"})
        secs = [{"title": s["title"], "level": s["level"], "body": f"{s['title']} 본문. 러닝메이트랩 임직원은 {{{{db:회사.임직원수}}}}명입니다."}
                for s in d["w3"]["sections"][:3]]
        wa(NID, "complete", "서하늘", "biz", {"part": "04-3", "sections": secs})
        d = we.build(NID)
        assert [d["parts"][k]["view"] for k in ("04-1", "04-2", "04-3")] == ["작업 완료"] * 3 and d["w3"]["chosen"] == did
        assert d["w3"]["answers"][q]["who"] == "사업단 담당자"
        assert "다시 작업" in wa(NID, "reopen", "문가람", "edu", {"part": "04-1"})                     # 다시 작업하기
        assert we.build(NID)["parts"]["04-1"]["view"] == "작업 중"
        wa(NID, "complete", "문가람", "edu", {"part": "04-1"})
        _expect_fail(wa, NID, "integrate", "문가람", "edu", {}, has="대표")                            # 통합은 매니저 · 대표만
        assert "통합 v1" in wa(NID, "integrate", "서하늘", "biz", {})
        d = we.build(NID)
        assert d["parts"]["04-4"]["view"].startswith("통합 완료") and d["w4"]["version"] == 1 and d["w4"]["file"].endswith(".hwpx") and d["w4"]["hwpx"] == f"work/{NID}/{d['w4']['file']}"
        assert d["w5"]["status"] and d["w6"]["status"].startswith("대표 검수 대기")                   # 통합 → 검증 → 제출 검수 자동
        if d["w6"]["blocking"]:
            _expect_fail(wa, NID, "approve", "권도윤", "ceo", {}, has="보완 필요")
            wa(NID, "approve", "권도윤", "ceo", {"accept_risk": "시험: 서류는 별도 준비"})
        else:
            wa(NID, "approve", "권도윤", "ceo", {})
        _expect_fail(wa, NID, "mark", "서하늘", "biz", {"what": "submitted"}, has="투찰")              # 투찰 체크 전 제출 완료 불가
        wa(NID, "mark", "서하늘", "biz", {"what": "bid"})
        wa(NID, "mark", "서하늘", "biz", {"what": "submitted"})
        d = we.build(NID)
        assert d["w6"]["status"] == "제출 완료" and d["w6"]["approved"]["by"] == "권도윤" and d["w6"]["submitted"]["by"] == "서하늘"
        assert "기록만" in wa(NID, "result", "서하늘", "biz", {"result": "공고 취소"})
        assert "탈락" in wa(NID, "result", "서하늘", "biz", {"result": "수주 실패", "winner": "다른교육(주)", "amount": "45000000"})
        form = ("## 1. 점수표\n\n| 평가항목 | 배점 | 우리 점수 | 1위 점수 |\n|---|---|---|---|\n| 기술 평가 | 80 | 61 | 70 |\n\n"
                "## 2. 평가 의견\n\n수행 실적의 구체성이 부족함.\n교육과정 설계는 체계적이고 우수함.\n\n"
                "## 3. 발표 질의응답\n\n- Q: 강사 교체 시 대책은?\n  A: 예비 강사 2명\n\n## 4. 담당자 회고\n\n- 잘된 점: 일정 준수\n- 아쉬운 점: 실적 근거 부족\n")
        assert "회고 입력 v1" in wa(NID, "retro", "서하늘", "biz", {"form": form})
        wa(NID, "retro_confirm", "서하늘", "biz", {})
        d = we.build(NID)
        assert d["retro"]["status"] == "회고 완료" and d["retro"]["result"]["result"] == "탈락"
        assert any(x["kind"] == "약점" for x in d["retro"]["items"]) and "구체성" in d["retro"]["opinion_raw"]
        s = json.dumps(d, ensure_ascii=False)
        assert len(s.encode()) < 900_000 and "/Users/" not in s and str(tmp) not in s   # 서버 경로 · 크기
        assert not any(x in s for x in we.SECRET)
        kb = we.retro_kb_doc()                                   # 공고를 넘어 쌓이는 회고 DB → site/retro_kb
        assert kb and kb["count"]["notices"] == 1 and kb["tally"]["탈락"] == 1
        assert any(x["kind"] == "약점" and x["notice"] == NID for x in kb["lessons"])
        assert ("site/retro_kb", kb) in [(k, {**v, "generated_at": kb["generated_at"]}) for k, v in we.iter_docs() if k == "site/retro_kb"]
        assert str(tmp) not in json.dumps(kb, ensure_ascii=False)
    finally:
        _restore(orig)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"\n{len(tests)}개 테스트 통과")
