"""STEP 06 (A10 제출 검수) 오프라인 테스트 — 임시 폴더에서 실행(실제 결과물·알림함을 건드리지 않음).

    .\\.venv\\Scripts\\python tests\\test_step06_offline.py
"""

import datetime as dt
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_bid_collector as s01  # noqa: E402
import step04_common as c  # noqa: E402
import step06_submission_check as a10  # noqa: E402

NID = "R26BK01850754-000"   # 제출 마감 2026-12-07 12:00, 'PDF 변환본 제출 · 본문 14p'


def make_pdf(path: Path, lines: list[str], size: int = 14, pages: int = 1) -> Path:
    """글꼴 크기를 정한 아주 작은 PDF(영문)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for p in range(pages):
        body = "BT /F1 %d Tf 72 700 Td %s ET" % (size, " ".join(f"({t}) Tj 0 -{size + 6} Td" for t in lines))
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    path.write_bytes(out)
    return path


def test_submission_flow(tmp=ROOT / "tests" / "_tmp_step06"):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    dst.mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    rfp = json.loads((dst / "step03_RFP분석.json").read_text(encoding="utf-8"))   # 블라인드 · 용량 규정을 더해 봄
    rfp["specs"]["블라인드"] = [{"quote": "제안서에 제안사명·로고를 표기하지 말 것(블라인드 평가)", "file": "제안요청서", "line": 1}]
    rfp["specs"]["용량"] = [{"quote": "제안서 파일은 20MB 이내", "file": "제안요청서", "line": 2}]
    (dst / "step03_RFP분석.json").write_text(json.dumps(rfp, ensure_ascii=False), encoding="utf-8")
    a06 = dst / "step04" / "04-2_증빙서류"
    a06.mkdir(parents=True)
    (a06 / "A06_증빙서류.json").write_text(json.dumps({"documents": [
        {"name": "사업자등록증 사본", "type": "증빙", "owner": "경영지원팀장", "decision": "재사용"},
        {"name": "법인 등기부등본", "type": "증빙", "owner": "경영지원팀장", "decision": "발급 필요"},
        {"name": "제안서", "type": "작성", "owner": "사업운영팀 매니저", "decision": "작성 필요"},
        {"name": "제출된 서류는 일절 반환되지 않음", "type": "기타", "owner": "경영지원팀장", "decision": "확인 필요"}]}, ensure_ascii=False), encoding="utf-8")
    s5 = dst / "step05"
    s5.mkdir()
    (s5 / "status.json").write_text(json.dumps({"status": "확인할 항목 1건", "version": 1, "report": "x"}, ensure_ascii=False), encoding="utf-8")
    (s5 / "수치검증_v1.json").write_text(json.dumps({"items": [{"line": 3, "class": "불일치", "what": "임직원수", "value": "45명", "db": "42명", "fix": "42명으로 고치기"},
                                                             {"line": 9, "class": "일치", "what": "x", "value": "1", "db": "1", "fix": ""}]}, ensure_ascii=False), encoding="utf-8")
    orig = (c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX)
    c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX = tmp / "output", tmp / "facts.json", tmp / "outbox.jsonl"
    box = dst / "step06" / "제출본"
    box.mkdir(parents=True)
    try:
        # ① 문제 있는 제출본: DOCX(규정은 PDF) · 머리글에 회사명 · 등기부등본 · 신용평가 확인서 없음
        from docx import Document
        d = Document()
        d.sections[0].header.paragraphs[0].text = "러닝메이트랩 제안서"
        d.add_paragraph("사업 이해 및 추진 전략")
        d.save(box / "제안서.docx")
        (box / "사업자등록증.pdf").write_bytes(make_pdf(tmp / "a.pdf", ["BIZ"]).read_bytes())
        R = a10.check(NID)
        B = " / ".join(R["blocking"])
        assert "파일 형식" in B and "블라인드" in B and "법인 등기부등본" in B and "신용평가" in B, R["blocking"]
        assert "사업자등록증 사본" not in B and any("반환" in x for x in R["notices"])                 # 안내 문장은 서류로 안 셈
        assert any("머리글" in s["value"] for s in R["specs"] if s["item"] == "블라인드")
        assert R["status"].startswith("대표 검수 대기 · 보완 필요") and len(R["numbers"]["items"]) == 1   # 대표에게는 표시 항목만
        try:
            a10.approve(NID, "대표")
            raise AssertionError("보완 필요가 있는데 승인됨")
        except SystemExit as e:
            assert "보완 필요" in str(e)
        # ② 고친 제출본: PDF 14pt · 회사명 없음 · 서류 다 있음
        (box / "제안서.docx").unlink()
        make_pdf(box / "제안서.pdf", ["Proposal for AI MASTER", "Strategy"], size=14, pages=3)
        make_pdf(box / "법인등기부등본.pdf", ["REG"])
        make_pdf(box / "신용평가확인서.pdf", ["CREDIT A0"])
        R = a10.check(NID)
        assert R["blocking"] == ["규격: 페이지 수 — 3쪽 · 기준 20~50쪽"], R["blocking"]       # 제안서는 최소 20쪽(회사 기준)
        make_pdf(box / "제안서.pdf", ["Proposal for AI MASTER", "Strategy"], size=14, pages=22)
        R = a10.check(NID)
        assert R["blocking"] == [], R["blocking"]
        sp = {s["item"]: s for s in R["specs"]}
        assert sp["페이지 수"]["value"] == "22쪽 · 기준 20~50쪽" and sp["글자 크기"]["ok"] is True and sp["파일 형식"]["ok"] is True and sp["블라인드"]["ok"] is True
        assert "전자입찰 투찰 입력 완료(담당자 체크)" in R["manual"]
        md = (dst / "step06" / "제출검수_v3.md").read_text(encoding="utf-8")
        assert "STEP" not in md and "## 4. 대표 숫자 확인" in md
        st = a10.approve(NID, "대표")
        assert st["status"] == "검수 완료" and st["approved"]["flagged_seen"] == 1
        ev = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        req = [e for e in ev if e["type"] == "step06_submit_request"]
        assert req and "2026-12-07 12:00" in req[0]["message"] and "투찰" in req[0]["message"]      # 마감일시 · 남은 일
        # ③ 제출 완료는 투찰 체크 뒤에만 · Agent는 제출하지 않음
        try:
            a10.mark(NID, "submitted", "매니저")
            raise AssertionError("투찰 체크 없이 제출 완료")
        except SystemExit:
            pass
        a10.mark(NID, "bid", "매니저")
        # ④ 승인 뒤 제출 파일이 바뀌면 승인 무효 → 다시 대표 검수 대기
        make_pdf(box / "제안서.pdf", ["Proposal v2"], size=14, pages=22)
        R = a10.check(NID)
        assert R["status"].startswith("대표 검수 대기") and any("승인을 다시" in x for x in R["notes"])
        a10.approve(NID, "대표")
        assert a10.mark(NID, "submitted", "매니저")["status"] == "제출 완료"
        # ⑤ 숫자 검증이 최신 통합본 기준이 아니면 보완 필요
        integ = dst / "step04" / "04-4_통합"
        integ.mkdir(parents=True)
        Document().save(integ / "통합제안서_v2.docx")
        assert any("숫자·사실 검증" in b for b in a10.check(NID)["blocking"])
    finally:
        c.OUTPUT_DIR, c.FACTS_PATH, s01.OUTBOX = orig
        shutil.rmtree(tmp, ignore_errors=True)


def test_deadline_remind(tmp=ROOT / "tests" / "_tmp_step06r"):
    src = ROOT / "data" / "output" / NID
    dst = tmp / "output" / NID
    (dst / "step04").mkdir(parents=True, exist_ok=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        shutil.copy2(src / f, dst / f)
    orig = (c.OUTPUT_DIR, s01.OUTBOX)
    c.OUTPUT_DIR, s01.OUTBOX = tmp / "output", tmp / "outbox.jsonl"
    try:
        assert a10.remind(dt.date(2026, 12, 2)) == []                       # D-5: 알림 없음
        assert a10.remind(dt.date(2026, 12, 4)) == [NID]                    # D-3: 미완료 → 알림
        ev = [json.loads(x) for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        to = {e.get("to") for e in ev if e["type"] == "step06_deadline"}
        assert {"대표", "사업운영팀 매니저", "교육기획팀장", "경영지원팀장"} <= to, to
        assert "대표 검수 승인" in ev[0]["message"] and "D-3" in ev[0]["message"]
    finally:
        c.OUTPUT_DIR, s01.OUTBOX = orig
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
