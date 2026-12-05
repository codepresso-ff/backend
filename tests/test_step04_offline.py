"""STEP 04 (A05~A08) 오프라인 테스트 — 실제 결과물·알림함을 건드리지 않게 임시 폴더에서 실행.

    .\\.venv\\Scripts\\python tests\\test_step04_offline.py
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
import step04_curriculum as a05  # noqa: E402
import step04_evidence_docs as a06  # noqa: E402
import step04_integrator as a08  # noqa: E402
import step04_proposal_writer as a07  # noqa: E402

NID = "R26BK01850754-000"   # 전남대 AI MASTER (STEP 02·03 결과가 있는 실제 공고)


def test_rubric_and_career():
    r = a06.rubric("대학 또는 공공기관 교육 운영 실적 (6건 이상 6점, 1건당 1점, 없음: 0점)")
    assert [a06.score_for(r, k, 6) for k in (0, 1, 3, 6, 9)] == [0, 1, 3, 6, 6]
    r2 = a06.rubric("2건 이상: 2점 / 1건: 1점 / 없음: 0점")
    assert [a06.score_for(r2, k, 2) for k in (0, 1, 2, 5)] == [0, 1, 2, 2]
    assert a06.score_for(a06.rubric("경영상태(신용평가등급)"), 3, 10) is None          # 채점 구간이 없으면 계산하지 않음
    s = c.career_start("(재)다온교육연구원 연구원(2014~2019), 러닝메이트랩(2020~)")
    assert s == dt.date(2014, 1, 1) and c.years_at(s, dt.date(2026, 11, 24)) == 12.9   # 이력서 숫자가 아니라 공고일 기준


def _sandbox(tmp: Path):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    return (c.OUTPUT_DIR, c.CONFIRMED_DIR, c.STEP00_HANDOFF, c.FACTS_PATH, s01.OUTBOX)


def test_full_flow_a05_to_a08(tmp=ROOT / "tests" / "_tmp_step04"):
    orig = _sandbox(tmp)
    c.OUTPUT_DIR, c.CONFIRMED_DIR = tmp / "output", tmp / "확정본"
    c.STEP00_HANDOFF, c.FACTS_PATH, s01.OUTBOX = tmp / "handoff.jsonl", tmp / "facts.json", tmp / "outbox.jsonl"
    try:
        # A05: 초안(총 250시간 맞춤) → 확정(새 버전 · STEP 00 반영 대기열)
        R5 = a05.draft(NID)
        assert sum(r["시간"] for r in R5["draft"]) == 250 and R5["targets"]["hours"]["basis"] == "R037"
        assert all(not s["confirmed"] for s in R5["similar"]) and R5["instructors"][0]["years"] is not None   # STEP 00 미연동 → 후보
        try:
            a08.run(NID, "테스트")
            raise AssertionError("미확정인데 통합됨")
        except SystemExit as e:
            assert "통합 대기" in str(e)
        rec = a05.confirm(NID, "문가람", ["연서진", "정다솔"])
        assert rec["version"] == 1 and [p["name"] for p in rec["instructors"]] == ["연서진", "정다솔"]
        assert json.loads(c.STEP00_HANDOFF.read_text(encoding="utf-8").splitlines()[0])["status"] == "회사 자료 DB 반영 대기"
        assert a05.confirm(NID, "문가람")["version"] == 2                                   # 다시 확정하면 새 버전
        # A06: 서류 판단 · 실적 집계(교수 대상 특화실적은 대상이 맞는 실적만) → 확정
        R6 = a06.draft(NID)
        special = next(q for q in R6["quant"] if "교수" in q["item"])
        assert all(any(x in m["title"] + m["client"] for x in ("교수", "교원", "교직원")) for m in special["matched"])
        assert any("단위 오류" in w for w in R6["record_warnings"])                         # 공공기관 E 185,000원
        a06.confirm(NID, "오은재")
        # A07: 전화 질의 → 답변 기록 → 담당자 업무 · 알림 / 차별화 선택 / 본문 확정
        R7 = a07.draft(NID)
        assert R7["phone"]["deadline"] == "2026-12-04 18:00" and R7["phone"]["recipients"][0]["phone"]
        r = a07.answer(NID, "Q03", "실습 계정은 수행사가 준비합니다.", "서하늘", who="센터 담당자")
        assert "사업운영팀 매니저" in r["routed"]
        tasks = json.loads((c.OUTPUT_DIR / NID / "step04" / "tasks.json").read_text(encoding="utf-8"))
        assert any(t["origin"] == "inquiry:Q03" for t in tasks)
        assert a07.answer(NID, "Q03", "같은 답", "서하늘")["routed"] == []                 # 같은 질의는 업무 중복 없음
        assert a07.choose(NID, "D1", "서하늘")["id"] == "D1"
        body = tmp / "본문_최종.md"
        body.write_text("## Ⅱ. 제안사 일반사항\n\n러닝메이트랩은 임직원 {{db:회사.임직원수}}명입니다.\n\n### 3. 주요 사업영역 및 관련사업 실적\n\n실적은 아래와 같습니다.\n\n"
                        "## Ⅲ. 사업 수행 부문\n\n### 1. 교육과정 설계\n\n모듈 단위로 설계합니다. 매출 {{db:재무.매출액}}.\n", encoding="utf-8")
        a07.confirm(NID, "서하늘", [body])
        # A08: STEP 00 확정값 1개만 있는 상태로 통합 → 태그 채움/못 채움 · 표 삽입 · 규격 점검 · docx
        c.FACTS_PATH.write_text(json.dumps({"facts": [{"key": "회사.임직원수", "value": 42, "source": "4대보험", "as_of": "2026-11-01", "version": "3",
                                                         "confirmed_by": "경영지원팀장", "status": "확정"}]}, ensure_ascii=False), encoding="utf-8")
        R8 = a08.run(NID, "서하늘")
        md = (ROOT / R8["files"]["md"]).read_text(encoding="utf-8") if (ROOT / R8["files"]["md"]).exists() else Path(R8["files"]["md"]).read_text(encoding="utf-8")
        assert "임직원 42명" in md and "{{db:재무.매출액}}" in md and "재무.매출액" in R8["db_missing"]
        assert "**교육과정 (커리큘럼 확정 v2" in md and md.index("교육과정 (커리큘럼 확정") > md.index("1. 교육과정 설계")   # 커리큘럼 표는 교육과정 목차 아래
        assert "**주요 수행 실적 (증빙·서류)**" in md or "**참여 인력 (증빙·서류)**" in md
        spec = {x["item"]: x for x in R8["spec"]}
        assert spec["글자 크기"]["value"].startswith("본문 14pt") and spec["페이지 수"]["ok"] is False and "최소 20쪽" in spec["페이지 수"]["fix"]   # 시험 본문은 짧아 최소 20쪽에 못 미침
        assert Path(ROOT / R8["files"]["docx"]).exists() or Path(R8["files"]["docx"]).exists()
        st = c.Notice(NID).status()
        assert st["04-4"]["status"].startswith("통합 완료") and st["04-4"]["version"] == 1
        events = [json.loads(x)["type"] for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert {"step04_confirmed", "inquiry_answer", "step04_integrated", "step05_verified"} <= set(events)
        assert R8["verification"].startswith("확인할 항목")                               # 통합 직후 숫자·사실 검증 자동 실행(남은 DB 태그 = 근거 없음)
    finally:
        c.OUTPUT_DIR, c.CONFIRMED_DIR, c.STEP00_HANDOFF, c.FACTS_PATH, s01.OUTBOX = orig
        shutil.rmtree(tmp, ignore_errors=True)


def test_docx_tables_and_bold(tmp=ROOT / "tests" / "_tmp_step04_docx"):
    """통합본 .docx: Markdown 표는 실제 표로, **굵게**는 굵은 글씨로(기호가 남지 않음)."""
    import step04_integrator as a08
    from docx import Document
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        md = "## 운영규모\n\n| 대상 | 과정 수 |\n|---|---|\n| 고등학생 | 8개 |\n\n- **기관 연계 모집**: 직접 방문\n"
        d = Document(a08.to_docx(md, tmp / "t.docx", 11))
        assert len(d.tables) == 1 and d.tables[0].cell(1, 1).text == "8개" and d.tables[0].cell(0, 0).paragraphs[0].runs[0].bold
        bullet = next(p for p in d.paragraphs if "기관 연계 모집" in p.text)
        assert "**" not in bullet.text and bullet.runs[0].bold and bullet.runs[0].text == "기관 연계 모집"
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
