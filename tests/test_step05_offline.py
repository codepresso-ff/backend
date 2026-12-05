"""STEP 05 (A09 숫자·사실 검증) 오프라인 테스트 — 오류를 일부러 심은 제안서로 재현율을 잽니다. 임시 폴더에서 실행.

    .\\.venv\\Scripts\\python tests\\test_step05_offline.py
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_bid_collector as s01  # noqa: E402
import step04_common as c  # noqa: E402
import step05_number_verifier as a09  # noqa: E402

NID = "R26BK01850754-000"   # 전남대 AI MASTER (사업예산 140,000,000원)

FACTS = [
    {"key": "회사.임직원수", "value": 42, "source": "4대보험 가입자 명부", "as_of": "2026-11-01", "version": "3", "confirmed_by": "경영지원팀장", "status": "확정"},
    {"key": "재무.매출액", "value": 3000000000, "source": "2023 재무제표", "as_of": "2024-03-31", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"},
    {"key": "인증.ISO9001", "value": "보유", "source": "인증서", "as_of": "2023-01-02", "valid_until": "2026-01-01", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"},
    {"key": "실적.한빛대학교.교수AI", "value": {"고객": "한빛대학교", "사업명": "교수 AI 역량강화", "유형": "대학", "시작": "2025-03-01", "종료": "2025-06-30",
                                          "금액": 48000000, "인원": 60}, "source": "계약서", "as_of": "2025-07-10", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"},
    {"key": "인력.연서진.경력시작", "value": "2014.03~", "source": "경력증명서", "as_of": "2026-10-01", "version": "1", "confirmed_by": "교육기획팀장", "status": "확정"},
    {"key": "회사.누적수강생", "value": 9000, "source": "LMS", "as_of": "2026-10-01", "version": "1", "confirmed_by": "교육기획팀장", "status": "미확정"},   # 확정 아님 → 쓰지 않음
]

PROPOSAL = """## Ⅱ. 제안사 일반사항

러닝메이트랩은 임직원 45명입니다.
상시 근로자 42명이 근무합니다.
매출액 30억 원 규모입니다.
ISO 9001 품질경영 인증을 보유하고 있습니다.
자본금은 {{db:재무.자본금}}입니다.

| 발주처 | 사업명 | 기간 | 금액 | 인원 |
|---|---|---|---|---|
| 한빛대학교 | 교수 AI 역량강화 | 2025.03 ~ 2025.06 | 4,800만 원 | 60명 |

한빛대학교 교수 AI 과정은 5,000만 원 규모였습니다.

## Ⅲ. 사업 수행 부문

연서진 책임강사는 15년 경력의 AI 교육 전문가입니다.
교육생 만족도 4.8점을 달성했습니다.
누적 수강생 9,000명을 배출했습니다.
사업예산 140,000,000원 범위 안에서 운영합니다.
"""

# 심은 오류(놓치면 안 되는 것) → (분류, 항목 일부)
SEEDED = [("불일치", "임직원수"), ("문서 안 불일치", "임직원수"), ("기준일 오래됨", "매출액"), ("기준일 오래됨", "ISO9001"),
          ("근거 없음", "재무.자본금"), ("불일치", "한빛대학교' 금액"), ("불일치", "연서진 경력"), ("근거 없음", "점수"), ("근거 없음", "누적수강생")]


def test_parse_numbers():
    t = a09.tokens("총 1억 2,000만 원, 2025.03 ~ 2025.12, 30명, 4.5점, 12년 경력, 250시간, 95%")
    kinds = {x["kind"]: x["value"] for x in t}
    assert kinds["금액"] == 120_000_000 and kinds["기간"] == ("2025-03", "2025-12")
    assert kinds["인원"] == 30 and kinds["점수"] == 4.5 and kinds["경력"] == 12 and kinds["시간"] == 250 and kinds["비율"] == 95
    assert not [x for x in a09.tokens("2024년 매출") if x["kind"] == "경력"]          # 연도는 경력이 아님
    assert a09.won(48_000_000) == "4,800만 원" and a09.won(140_000_000) == "1억 4,000만 원"


def test_seeded_errors_recall(tmp=ROOT / "tests" / "_tmp_step05"):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    orig = (c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX)
    c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX = tmp / "output", tmp / "facts.json", tmp / "outbox.jsonl"
    try:
        c.FACTS_PATH.write_text(json.dumps({"facts": FACTS}, ensure_ascii=False), encoding="utf-8")
        f = tmp / "제안서.md"
        f.write_text(PROPOSAL, encoding="utf-8")
        R = a09.verify(NID, f)
        items = R["items"]
        missed = [s for s in SEEDED if not any(x["class"] == s[0] and s[1] in (x["what"] + x.get("key", "")) for x in items)]
        assert not missed, f"놓친 오류: {missed}"                                        # 재현율 100%(심은 오류 기준)
        cls = lambda what: {x["class"] for x in items if what in x["what"]}  # noqa: E731
        assert "일치" in cls("한빛대학교' 기간") and "일치" in cls("한빛대학교' 인원")
        assert any(x["class"] == "발주처 요구치" and "1억 4,000만" in x["value"] for x in items)   # 제안요청서 숫자는 회사 숫자로 보지 않음
        wrong = next(x for x in items if x["class"] == "불일치" and "임직원수" in x["what"])
        assert wrong["db"] == "42명" and "4대보험" in wrong["source"] and "고치기" in wrong["fix"]       # 수정안 + 출처
        assert R["status"].startswith("확인할 항목") and R["flagged"] >= len(SEEDED)
        out = c.OUTPUT_DIR / NID / "step05"
        md = (out / "수치검증_v0.md").read_text(encoding="utf-8")
        assert "## 불일치" in md and "STEP" not in md and "R0" not in md                    # 사람이 읽는 말만
        assert json.loads((out / "status.json").read_text(encoding="utf-8"))["flagged"] == R["flagged"]
        events = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert {e["type"] for e in events} == {"step05_verified"}
        # 고친 제안서는 다시 검증하면 이상 없음
        clean = tmp / "제안서_수정.md"
        clean.write_text("러닝메이트랩은 임직원 42명입니다.\n\n| 한빛대학교 | 교수 AI 역량강화 | 2025.03 ~ 2025.06 | 4,800만 원 | 60명 |\n\n"
                         "사업예산 140,000,000원 범위 안에서 운영합니다.\n", encoding="utf-8")
        R2 = a09.verify(NID, clean)
        assert R2["status"] == "이상 없음", [x for x in R2["items"] if x["class"] in a09.FLAGGED]
        # 사업명만 쓴 줄 · 약칭 · 한 줄에 실적 둘 · 회사 수치 다른 표현
        facts2 = FACTS + [{"key": "실적.한빛대학교.직원DX", "value": {"고객": "한빛대학교", "사업명": "직원 DX 리터러시", "유형": "대학", "시작": "2024-09-01", "종료": "2024-11-30",
                                                             "금액": 22000000, "인원": 40}, "source": "계약서", "as_of": "2024-12-10", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"},
                          {"key": "실적.바다시청.공무원AI", "value": {"고객": "바다시청", "사업명": "공무원 생성형 AI 실무", "유형": "공공", "시작": "2025-05-01", "종료": "2025-08-31",
                                                            "금액": 35000000, "인원": 80}, "source": "계약서", "as_of": "2025-09-05", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"}]
        c.FACTS_PATH.write_text(json.dumps({"facts": facts2}, ensure_ascii=False), encoding="utf-8")
        n, facts = c.Notice(NID), c.Facts()
        cls_of = lambda text: [(x["class"], x["what"]) for x in a09.check(n, facts, text) if x["class"] != "발주처 요구치"]  # noqa: E731
        assert cls_of("교수AI역량강화 과정은 4,800만 원 규모였습니다.") == [("일치", "실적 '한빛대학교'(교수 AI 역량강화) 금액")]   # 발주처 없이 사업명(띄어쓰기 다름)
        assert cls_of("한빛대학교 직원 DX 리터러시 2,200만 원") == [("일치", "실적 '한빛대학교'(직원 DX 리터러시) 금액")]  # 같은 발주처 실적 둘 → 사업명으로 좁힘
        assert [k for k, _ in cls_of("한빛대학교(4,800만 원), 바다시청(3,500만 원)")] == ["일치", "일치"]                # 한 줄에 실적 둘
        assert cls_of("바다시청 공무원 AI 과정 4,000만 원")[0][0] == "불일치"
        assert cls_of("전 직원 45명이 지원합니다.")[0] == ("불일치", "임직원수") and cls_of("구성원은 42명입니다.")[0] == ("일치", "임직원수")
        # 재현율 측정: 확정값마다 여러 표현으로 틀린 값을 넣어 봄
        M = a09.measure(NID)
        assert M["tests"] >= 20 and M["recall"] == 1.0 and M["false_alarm_rate"] == 0.0, (M["missed"], M["false_alarms"])
        assert (c.OUTPUT_DIR / NID / "step05" / "재현율_측정.md").exists()
    finally:
        c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX = orig
        shutil.rmtree(tmp, ignore_errors=True)


def test_db_filled_values_and_rfp_ids(tmp=ROOT / "tests" / "_tmp_step05_alias"):
    """회사 자료 DB의 실제 키 모양('회사.<회사명>.임직원수', 글이 섞인 값)과 요구사항 번호로 인용한 발주처 숫자."""
    import datetime as dt
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        meta = {"source": "회사소개서", "as_of": "2026-11-29", "version": "1", "confirmed_by": "경영지원팀장", "status": "확정"}
        facts_path = tmp / "facts.json"
        facts_path.write_text(json.dumps({"facts": [
            {"key": "회사.러닝메이트랩.임직원수", "value": "39명 (제안서 2026-10-16)", **meta},
            {"key": "회사.러닝메이트랩.2024년매출액", "value": "28억 원", **meta},
            {"key": "회사.러닝메이트랩.2025년매출액", "value": "31억 원", **meta},
            {"key": "회사.러닝메이트랩.누적수강생", "value": "21,000명 (2025-12)", **meta},
            {"key": "인력.외부강사정다솔.생성형AI강의경력", "value": "5년", **meta},
        ]}, ensure_ascii=False), encoding="utf-8")
        facts = c.Facts(facts_path)

        class N:   # 제안요청서 숫자만 있는 공고
            posted, deadline = dt.date(2026, 11, 27), dt.date(2026, 12, 8)
            rfp = {"requirements": [{"text": "총 20개 과정, 400명 이상"}], "info": {}, "evaluation": {}}

        def cls_of(line):
            return [(x["class"], x["what"], x["value"]) for x in a09.check(N, facts, line)]
        assert cls_of("- 임직원 수: 39명 · 2025년 매출액: 31억 원") == [("일치", "임직원수", "39명"), ("일치", "매출액", "31억 원")]
        assert cls_of("러닝메이트랩은 임직원 45명입니다.")[0][:2] == ("불일치", "임직원수")
        assert cls_of("매출액 28억 원 규모입니다.")[0][:2] == ("불일치", "매출액")   # 가장 최근 연도와 비교
        assert cls_of("- 누적 수강생: 21,000명")[0][0] == "일치"
        assert cls_of("- 강사: 생성형 AI 강의 경력 5년의 전문 강사")[0][0] == "일치"          # 이름 없이 DB 태그로 채운 값
        assert ("발주처 요구치", "제안요청서의 인원", "400명") in cls_of("총 20개 과정, 400명 이상(R058)의 교육을 운영합니다.")
        assert cls_of("교육생 만족도 4.8점을 달성했습니다.")[0][0] == "근거 없음"               # 근거 없는 숫자는 그대로 표시
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    # 고정 공고(NID)의 STEP 02·03 결과는 저장소에 없고 실제 수집 데이터에만 있음 → 없으면 그 공고를 쓰는 테스트는 건너뜀
    import inspect
    if not (Path(__file__).resolve().parent.parent / "data" / "output" / NID / "step03_RFP분석.json").exists():
        skipped = [v.__name__ for v in tests if "NID" in inspect.getsource(v) or "_sandbox" in inspect.getsource(v)]
        tests = [v for v in tests if v.__name__ not in skipped]
        print(f"  (공고 {NID} 결과 없음: {', '.join(skipped)} 건너뜀 — tests/test_step04_07_flow_offline.py 가 예시 공고로 같은 흐름을 확인)")
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
