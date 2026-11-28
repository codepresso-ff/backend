"""STEP 02 오프라인 테스트 (API·다운로드 없이 실행). 실제 나라장터 공고에서 드러난 문제를 고정합니다.

    .\\.venv\\Scripts\\python tests\\test_step02_offline.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import step02_doc_converter as conv  # noqa: E402
import step02_qualification as q  # noqa: E402


def _doc(lines, name="입찰공고문.hwp"):
    return q.Doc(name, f"data/files/T/{name}", f"data/converted/files/T/{name}.md", ["---", "---", *lines])


def test_safe_attachment_name():
    assert conv._safe_name("../../evil/../a.hwp", "x") == "a.hwp"          # 폴더 밖으로 못 나감
    assert conv._safe_name('공고문:"최종"?.hwp', "x") == "공고문__최종__.hwp"
    assert conv._safe_name("", "attachment_1") == "attachment_1"


def test_classify_submission_docs():
    assert q.classify_doc("나. 사업자등록증 사본(원본대조필날인) 1부", [])[0] == "발급"
    assert q.classify_doc("(붙임 4. 실적 증명서 포함 제출)", [])[0] == "발급"       # 실적증명서는 발주처 발급
    assert q.classify_doc("다. 재직증명서, 위임장 [첨부양식]", [])[0] == "서식"
    assert q.classify_doc("⑩ 제안서 7부 [제안서 저장 USB 1개 별도 제출]", [])[0] == "작성"
    # 제안요청서 붙임 양식은 목차가 아니라 문서 뒤쪽 실제 양식을 가리켜야 함
    rfp = _doc(["붙임 1. 제안사 일반현황\t 19", "본문", "제안사 일반현황", "| 회사명 | |"], "제안요청서.hwp")
    kind, how = q.classify_doc("가. 제안사 일반현황 [제안요청서 붙임 1]", [rfp])
    assert kind == "서식" and "L5" in how, how


def test_submission_items_with_korean_letters():
    d = _doc(["8. 입찰등록 구비서류 (나라장터를 통한 온라인 제출)", "가. 입찰참가신청서 1부 [첨부양식]",
              "나. 사업자등록증 사본 1부", "9. 낙찰자 결정"])
    items = q.parse_submission_items([d])
    assert [i[0] for i in items] == ["가. 입찰참가신청서 1부 [첨부양식]", "나. 사업자등록증 사본 1부"]


def test_real_notice_qualification_patterns():
    # 동의대 공고(R26BK01852744) 입찰참가자격 절의 실제 문구
    d = _doc(["6. 입찰참가자격",
              "나. 국가를 당사자로 하는 계약에 관한 법률 시행령 제76조의 규정에 의해 입찰 참가 자격을 제한받는 기간 중에 있지 아니한 업체",
              "사. 「중소기업기본법」제2조에 따른 중소기업자 또는 「소상공인기본법」제2조에 따른 소상공인으로서 중소기업ㆍ소상공인 확인서를 소지한 자",
              "자. 입찰공고일 전일 기준 법인등기부상 본점 소재지(개인사업자는 사업자등록증상 사업장 소재지)가 부산광역시에 있는 업체",
              "7. 유의사항",
              "나. 본 사업은 하도급 및 공동계약이 불가한 사업이며"])
    checks = {c.id: c for c in q._first_stage_docs([d], q.CompanyFacts(None), q.CompanyDocs(), None)}
    assert checks["Q2"].status == q.CHECK                                   # '부정당업자' 단어 없이도 잡음
    assert "부산광역시" in checks["Q5"].reason and "미충족" in checks["Q5"].reason
    assert not any("/인력/" in x or "이력서" in x for x in checks["Q5"].company)  # 강사 자택 주소가 회사 근거로 쓰이지 않음
    assert "중소기업" in checks["Q8"].reason
    assert "허용되지 않습니다" in checks["Q9"].reason


def test_api_evidence():
    d = _doc(["1. 공고 개요"])
    api = {"raw": {"indstrytyLmtYn": "N", "cmmnSpldmdMethdNm": "(없음)공동수급불허", "bidClseDt": "2026-12-02 10:00:00",
                   "bidNtceNm": "테스트 공고", "bidNtceNo": "R1", "bidNtceOrd": "000"}, "licenses": [], "regions": []}
    checks = {c.id: c for c in q.first_stage([d], q.CompanyFacts(None), q.CompanyDocs(), None, api)}
    assert checks["Q3"].notice[0].file == q.API_SRC and checks["Q3"].status == q.NA
    assert checks["Q9"].status == q.INFO and "허용되지 않습니다" in checks["Q9"].reason
    info = q.basic_info([d], api)
    assert info["제출마감"]["date"] == "2026-12-02" and info["공고명"]["value"] == "테스트 공고"
    assert q.Evidence(q.API_SRC, 0, "x").loc() == f"`{q.API_SRC}`"


def test_hwp_pdf_duplicate_skipped(tmp=Path(__file__).resolve().parent / "_tmp_dup"):
    import shutil
    tmp.mkdir(exist_ok=True)
    try:
        for n in ("공고문.hwp", "공고문.pdf"):
            (tmp / n).write_bytes(b"x")
            md = conv._out_path(tmp / n, conv.DEFAULT_OUT)
            md.parent.mkdir(parents=True, exist_ok=True)
            md.write_text("---\nquality: \"ok\"\n---\n본문\n", encoding="utf-8")
        assert [d.name for d in q.load_docs(tmp)] == ["공고문.hwp"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for n in ("공고문.hwp", "공고문.pdf"):
            conv._out_path(tmp / n, conv.DEFAULT_OUT).unlink(missing_ok=True)


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
