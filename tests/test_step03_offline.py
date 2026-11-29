"""STEP 03 오프라인 테스트 (API 없이 실행). 실제 RFP 2건(예시 공고, 동의대 공고)에서 확인한 구조를 고정합니다.

    .\\.venv\\Scripts\\python tests\\test_step03_offline.py
"""

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_bid_collector as s01  # noqa: E402
import step02_qualification as q2  # noqa: E402
import step03_rfp_analyzer as a  # noqa: E402


def _doc(lines, name="제안요청서.hwpx"):
    return q2.Doc(name, f"data/x/{name}", f"data/converted/x/{name}.md", ["---", "---", *lines])


EXAMPLE_EVAL = [  # 예시 공고 평가기준표(세로 병합 복제, 소계 줄, 정성 70 소계 열)
    "| 구분 | 평가 항목 |  |  | 배점 |  |", "|---|---|---|---|---|---|",
    "| 구분 | 영역 | 항목 | 평가요소 | 배점 |  |",
    "| 기술평가<br>(80) | 정량<br>평가 | 재무구조·경영상태 | ⋄경영상태(신용평가등급) | 10 | 10 |",
    "| 기술평가<br>(80) | 정성<br>평가 | 사업수행 | ⋄사업 내용 이해의 정확성<br>⋄총괄 계획 | 30 | 70 |",
    "| 기술평가<br>(80) | 정성<br>평가 | 성과 및 사업관리 | ⋄운영 절차 | 30 | 70 |",
    "| 기술평가<br>(80) | 정성<br>평가 | 기타 | ⋄프로그램 관련 차별적 제안 | 10 | 70 |",
    "| 기술평가<br>(80) | 계 |  |  | 80 |  |",
    "| 가격평가<br>(20) | 제안가격 |  | ⋄입찰 가격 평가 | 20 | 20 |",
    "| 총 계 |  |  |  | 100 |  |",
]

DONGEUI_EVAL = [  # 동의대 평가기준표(채점 구간 줄, 영역 배점 공유)
    "| 분야 |  | 세부기준 | 세부평가 항목 |  | 배점 |", "|---|---|---|---|---|---|",
    "| 기술<br>평가 | 업체 역량<br>(20점) | 유사사업<br>수행실적<br>(정량평가) | 최근 3년 이내 수행실적 |  | 5 |",
    "| 기술<br>평가 | 업체 역량<br>(20점) | 유사사업<br>수행실적<br>(정량평가) | -  10건 이상 : | 5점 | 5 |",
    "| 기술<br>평가 | 업체 역량<br>(20점) | 기관의<br>적합성<br>(정성평가) | 인력 확보 및 인력의 전문성 |  | 15 |",
    "| 기술<br>평가 | 과업 1 수행능력<br>(25점) | 진단 수행계획의 적절성 | 진단계획의 구체성 |  | 25 |",
    "| 기술<br>평가 | 과업 1 수행능력<br>(25점) | 진단 및 개선방안의 전문성 | 개선과제의 적절성 |  | 25 |",
    "| 기술<br>평가 | 사업 관리 부문<br>(55점) |  | 관리 계획의 적절성 |  | 55 |",
    "| 총계 |  |  |  |  | 100 |",
]


def test_eval_example_format():
    items, total, notes = a.find_eval([_doc(EXAMPLE_EVAL)])
    assert [i.name for i in items] == ["재무구조·경영상태", "사업수행", "성과 및 사업관리", "기타", "제안가격"]
    assert [i.score for i in items] == [10, 30, 30, 10, 20]       # 소계(70) 열이 아니라 항목 배점
    assert total == 100 and not notes and items[0].kind == "정량"


def test_eval_shared_area_and_rubric_rows():
    items, total, notes = a.find_eval([_doc(DONGEUI_EVAL)])
    names = [i.name for i in items]
    assert names[0] == "유사사업 수행실적" and len(items) == 5      # 채점 구간 줄은 같은 항목으로 묶음
    assert any("10건 이상" in d and "5점" in d for d in items[0].details)
    shared = [i for i in items if i.shared]
    assert [i.name for i in shared] == ["진단 수행계획의 적절성", "진단 및 개선방안의 전문성"]
    assert total == 100 and not notes                               # 공유 배점은 한 번만 더해 검산 일치


def test_eval_total_mismatch_flagged():
    bad = EXAMPLE_EVAL[:-1] + ["| 총 계 |  |  |  | 90 |  |"]
    _, _, notes = a.find_eval([_doc(bad)])
    assert notes and "다릅니다" in notes[0]


def test_headings_and_background():
    assert a._heading("가. 진단 수행계획 및 진단기준 정비") == (3, "진단 수행계획 및 진단기준 정비")
    assert a._heading("다. (운영 기간) 계약체결일로부터 2개월 이내") is None      # '(항목) 내용'은 내용
    assert a._heading("| 2 |  | 과업내용 및 제안요청사항 |") == (1, "과업내용 및 제안요청사항")
    d = _doc(["| 2 |  | 과업내용 및 제안요청사항 |", "가. (배경 및 필요성)", "- 지역문제는 복합적으로 얽혀 있어 파악하기 어려움",
              "나. (목표)", "- 시민체감형 문제 이슈 카드 10건 이상", "| 3 |  | 입찰참가자격 및 업체선정방법 |", "- 이 줄은 범위 밖입니다 충분히 긴 문장"])
    reqs = a.find_requirements([d])
    assert [r.text for r in reqs] == ["시민체감형 문제 이슈 카드 10건 이상"] and reqs[0].numbers == ["10건 이상"]


def test_mapping_prefers_specific_section():
    toc = [a.TocEntry("T01", 2, "1. 제안개요", ["사업수행 방향 및 제안의 특징 제시"], "Ⅰ. 개요", None),
           a.TocEntry("T02", 2, "2. 조직 및 인원", ["제안업체의 조직현황과 참여 전문인력의 경력 및 전문성"], "Ⅱ. 제안업체 일반", None)]
    ev = [a.EvalItem("E01", ["기술 평가", "업체 역량 및 수행 능력 (20점)", "기관의 적합성"], "기관의 적합성", "정성", 15, 20, False,
                     ["업체 개요", "인력 확보 및 인력의 전문성", "사업수행을 위한 인력투입 계획"], None)]
    assert a.map_all(ev, toc, [])["E01"][0] == "T02"


def test_real_example_notice():
    r, _ = a.analyze(ROOT / "data" / "01_예시공고")
    ev = r["evaluation"]
    assert ev["total"] == 100 and not ev["notes"] and len(ev["items"]) == 5
    assert {e["name"]: e["toc"] for e in ev["items"]}["기타"] == "T06"          # 기타(차별적 제안) → Ⅵ. 기타(차별화 방안)
    assert any(q["type"] == "분량 미지정" for q in r["questions"])
    assert any(c["항목"].startswith("신용평가등급") for c in r["submission_checklist"])


def test_pre_decision_extract_then_approval_issues_requests(tmp=ROOT / "tests" / "_tmp_decide"):
    """①~⑦은 대표 결정 전에 추출(⑧ 없음) → 대표 승인 → ⑧ 담당자 요청·알림. 실제 출력·알림함을 건드리지 않게 임시 폴더에서 실행."""
    orig = (q2.OUTPUT_DIR, a.OUTPUT_DIR, s01.OUTBOX)
    tmp.mkdir(exist_ok=True)
    q2.OUTPUT_DIR = a.OUTPUT_DIR = tmp
    s01.OUTBOX = tmp / "outbox.jsonl"
    try:
        folder = ROOT / "data" / "01_예시공고"
        res, _, _ = q2.review(folder, None)
        rfp, rfp_md, brief = q2.preview_rfp(folder, None, res)          # 대표 결정 전
        assert rfp["requests"] == {} and "대표 승인 후 생성" in rfp_md.read_text(encoding="utf-8")
        assert brief.exists() and "발주처 담당자" in brief.read_text(encoding="utf-8")
        assert not s01.OUTBOX.exists()                                  # 담당자 요청 알림 없음
        try:
            q2.decide(str(folder), "참여", "")
            raise AssertionError("결정자 없이 기록됨")
        except SystemExit:
            pass
        out = q2.decide(str(folder), "참여", "테스트 결정자", "시험")        # 대표 승인
        for f in ("step02_자격검토.md", "공고요약.md"):
            md = (tmp / "01_예시공고" / f).read_text(encoding="utf-8")
            assert "- [x] 참여" in md and "테스트 결정자" in md, f
        assert json.loads((tmp / "01_예시공고" / "step02_자격검토.json").read_text(encoding="utf-8"))["decision"]["value"] == "참여"
        r2 = json.loads((tmp / "01_예시공고" / "step03_RFP분석.json").read_text(encoding="utf-8"))
        assert out["rfp"] and r2["requests"] and r2["requests_issued_at"]
        events = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert {e["type"] for e in events} >= {"rfp_request"}
    finally:
        q2.OUTPUT_DIR, a.OUTPUT_DIR, s01.OUTBOX = orig
        shutil.rmtree(tmp, ignore_errors=True)


def test_source_links_open_originals():
    """원문 확인 링크: 문서 위치 기준 상대 경로가 실제 파일을 가리키고, 웹 주소는 그대로."""
    import re
    from urllib.parse import unquote
    out_dir = ROOT / "data" / "output" / "x"
    assert q2.md_link("공고", "https://www.g2b.go.kr/a?b=1", out_dir) == "[공고](https://www.g2b.go.kr/a?b=1)"
    assert q2.md_link("파일", "data/01_예시공고/제안요청서.hwpx", out_dir) == "[파일](<../../01_예시공고/제안요청서.hwpx>)"
    assert "파일 없음" in q2.md_link("없음", "data/없는파일.hwp", out_dir)
    assert q2.md_link("[앵커] 공고", "https://x", out_dir).startswith("[(앵커) 공고]")   # 링크 글자 속 [] 는 () 로
    r, md = a.analyze(ROOT / "data" / "01_예시공고")
    assert {f["name"] for f in r["sources"]["files"]} >= {"제안요청서.hwpx", "입찰공고문(유의서 포함).hwp"}
    text = md.read_text(encoding="utf-8")
    assert "## 원문 (공고 화면·첨부파일)" in text
    for m in re.finditer(r"\]\(<([^>]+)>\)", text):                                   # 모든 내 PC 링크가 열림
        assert (md.parent / unquote(m.group(1))).exists(), m.group(1)
    brief = a.write_notice_summary(md.parent, r, None).read_text(encoding="utf-8")
    assert "## 원문 바로가기" in brief and "제안요청서.hwpx" in brief


def test_notice_summary_top_block():
    """공고 요약: 한 줄 개요·종합 판정·3단(유리/리스크/확인)·제출까지·투입·평가 방식이 규칙대로 채워짐."""
    import datetime as dt
    assert a._josa("전남대학교", ("이", "가")) == "가" and a._josa("교육혁신본부", ("이", "가")) == "가" and a._josa("공단", ("이", "가")) == "이"
    assert a._won_kr(140_000_000) == "1억 4,000만 원" and a._won_kr(47_200_000) == "4,720만 원" and a._won_kr(200_000_000) == "2억 원"
    assert a.workdays_until(dt.date(2026, 11, 27), dt.date(2026, 12, 7)) == 6          # 금 → 다음다음 월, 주말 제외
    reqs = [{"id": "R001", "text": "프로젝트 책임자(PM) 1인 이상을 지정하여야 함"},
            {"id": "R002", "text": "전담 운영인력 2인 이상을 배치"},
            {"id": "R004", "text": "보조강사는 최소 4인을 배치해야 하며"},
            {"id": "R009", "text": "교수 25명 내외를 대상으로 총 250시간, 7주 과정 운영"}]
    roles = a._roles(reqs)
    assert roles["PM"]["n"] == 1 and roles["운영"]["n"] == 2 and roles["보조강사"] == {"n": 4, "plus": True, "basis": "R004"} and "강사" not in roles
    assert a._target(reqs) == ("교수 25명 내외", "R009") and a._scale(reqs) == ["250시간", "7주"]
    assert "보조강사" not in a._roles([{"id": "R037", "text": "대면 멘토링 28h 구성과 1개 트랙 25명 내외 운영"}])   # 인원 아닌 숫자
    assert a._period("2027년 1월 ~ 2027년 12월", dt.date(2026, 12, 1)) != "27년간" and a._period("계약일로부터 1년간", None) == "1년간"
    r, md = a.analyze(ROOT / "data" / "01_예시공고")
    rv, _, _ = q2.review(ROOT / "data" / "01_예시공고", None)
    S = a.build_summary(md.parent, r, rv, notice={}, today=dt.date(2026, 10, 20))
    assert S["title"] == "공고 요약" and "과업" in S["one_line"] and "원" not in S["one_line"].split("발주")[0]   # 금액은 넣지 않음
    assert a._work([{"id": "R1", "text": "교육과정 설계 및 교안 개발"}, {"id": "R2", "text": "커리큘럼 구성"}, {"id": "R3", "text": "멘토링 운영"}])[0][0] == "교육과정 설계"
    assert S["verdict"]["label"] == rv["recommendation"]
    assert S["footer"]["deadline"]["text"].startswith("D-13 · 작업일") and S["footer"]["evaluation"]["text"].startswith("기술 80 : 가격 20")
    assert all(x["basis"] for k in ("advantages", "risks", "confirm") for x in S[k])     # 모든 줄에 근거
    late = a.build_summary(md.parent, r, rv, notice={}, today=dt.date(2026, 11, 28))
    assert late["footer"]["deadline"]["text"] == "마감 지남"


def test_contacts_four_formats():
    lines = [
        "가. 입찰 및 계약관련 : 동의대학교 산학협력단 산학기획팀 김담당 (051-000-1001, contract@univ-a.ac.kr)",          # 동의대
        "* 담당자 연락처: 동의대학교 앵커사업단 부산AI혁신센터 (051-000-1002)", "", "* 담당자 이메일 : center@univ-a.ac.kr",
        "○ 사업 담당: 이담당 책임연구원(Tel: 062-000-2001)",                                                   # 전남대
        "오류·누락 또는 해석상 의문이 있는 경우 2026. 12. 4.(금) 18:00까지 전자우편(inquiry@univ-b.ac.kr)으로 서면 질의할 수 있음.",
        "| 사업<br>담당 | 박담당 | 미래인재교육처 | 033-000-3001 | biz@agency-c.or.kr |",                           # 도로교통공단
        "| ○ 계약담당자(입찰공고, 개찰, 계약방법 등): |  | 강원지방조달청 물자구매과, 최담당, ☎ 070-0000-4001, FAX 0505-000-4002 |",
        "등록절차는 정부조달콜센터(☎ 1588-0800, FAX: 042-472-2297)로 문의하시기 바랍니다.",                       # 무관(제외)
    ]
    cs = {c.phone or c.email: c for c in a.find_contacts([_doc(lines, "입찰공고문.hwp")])}
    assert cs["051-000-1001"].name == "김담당" and cs["051-000-1001"].purpose == "계약·입찰"
    assert cs["051-000-1002"].email == "center@univ-a.ac.kr"                     # 나뉜 연락처·이메일 합침
    assert cs["062-000-2001"].name == "이담당" and cs["062-000-2001"].title == "책임연구원"
    assert cs["inquiry@univ-b.ac.kr"].purpose == "질의 접수" and not cs["inquiry@univ-b.ac.kr"].name
    assert cs["033-000-3001"].name == "박담당" and cs["033-000-3001"].email == "biz@agency-c.or.kr"
    assert cs["070-0000-4001"].name == "최담당" and "0505-000-4002" not in cs  # 팩스는 연락처 아님
    assert "042-472-2297" not in cs                                          # 콜센터·팩스 제외
    rules = a.find_inquiry_rules([_doc(lines)])
    assert rules and rules[0]["deadline"] == "2026-12-04 18:00" and rules[0]["emails"] == ["inquiry@univ-b.ac.kr"]


def test_toc_cell_and_text_formats():
    cell = _doc(["| 목차 | 작    성    지    침 | 비 고 |", "|---|---|---|",
                 "| Ⅱ. 제안사 일반사항<br>1. 일반현황 및 연혁<br>2. 조직 및 인원<br>3. 주요 사업영역 및 <br>관련사업 실적 | - 제안사의 일반현황 기술 | 서식2호 |"])
    t = a.find_toc([cell])
    assert [x.title for x in t] == ["Ⅱ. 제안사 일반사항", "1. 일반현황 및 연혁", "2. 조직 및 인원", "3. 주요 사업영역 및 관련사업 실적"]
    txt = _doc(["<제안서 목차>", "Ⅰ. 제안업체 현황", "1. 일반현황(별지서식 참조)", "Ⅱ. 제안내용", "1. 교육과정",
                "- 공단 특성 이해 노력 및 니즈 반영", "<기타 제출서류 첨부>", "1. 서약서"])
    t = a.find_toc([txt])
    assert [x.title for x in t] == ["Ⅰ. 제안업체 현황", "1. 일반현황(별지서식 참조)", "Ⅱ. 제안내용", "1. 교육과정"]
    assert t[-1].guide == ["공단 특성 이해 노력 및 니즈 반영"]


def test_eval_distinct_subcriteria_same_score():
    rows = ["| 구 분 |  |  | 평가요소 | 배점 |", "|---|---|---|---|---|",          # 도로교통공단: 같은 영역·같은 배점 세부기준 3개
            "| 기술<br>평가 | 비<br>계<br>량 | 교육<br>과정<br>(30) | - 교육콘텐츠 다양성 | 10 |",
            "| 기술<br>평가 | 비<br>계<br>량 | 교육<br>과정<br>(30) | - AI과정, 자격증 과정 | 10 |",
            "| 기술<br>평가 | 비<br>계<br>량 | 교육<br>과정<br>(30) | - 공단 직무와 연계된 특화 과정 | 10 |",
            "| 기술평가 합계 |  |  |  | 30 |",
            "| 총 점(기술평가+입찰가격평가) |  |  |  | 30 |"]
    items, total, notes = a.find_eval([_doc(rows)])
    assert len(items) == 3 and all(i.kind == "정성" for i in items) and total == 30 and not notes
    assert len({i.name for i in items}) == 3


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
