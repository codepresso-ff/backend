"""한글(HWPX) 초안 · AI 본문 초안 · 최종 제안서 모음 · Storage 올리기 — 네트워크 없이(Claude API · Storage · Firestore는 가짜).

    python tests/test_hwpx_ai_offline.py
"""

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

os.environ["PROPOSAL_AI"] = "0"   # 실수로 실제 API를 부르지 않게(가짜 클라이언트를 넘긴 시험만 AI 경로를 탐)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import finals_corpus as fc  # noqa: E402
import firestore_sync as fs  # noqa: E402
import hwpx_writer as hw  # noqa: E402
import step01_bid_collector as s01  # noqa: E402
import step04_ai_draft as ai  # noqa: E402
import step04_common as c  # noqa: E402
import step04_proposal_writer as a07  # noqa: E402

NID = "01_예시공고"
PAST = sorted((ROOT / "data" / "02_지난제안서").glob("*.hwpx"))


def _parts(p: Path) -> dict:
    with zipfile.ZipFile(p) as z:
        info = z.infolist()
        assert info[0].filename == "mimetype" and info[0].compress_type == zipfile.ZIP_STORED, "mimetype은 첫 항목 · 무압축"
        return {n: z.read(n).decode("utf-8") for n in z.namelist() if n.endswith((".xml", ".hpf", ".txt", "mimetype"))}


def _counts_ok(header: str) -> None:
    for tag, group in (("charPr", "charProperties"), ("paraPr", "paraProperties"), ("borderFill", "borderFills")):
        n = len(re.findall(rf"<hh:{tag} id=", header))
        cnt = int(re.search(rf'<hh:{group} itemCnt="(\d+)"', header).group(1))
        assert n == cnt, f"{group} itemCnt {cnt} ≠ 실제 {n}"


MD = """# 시험 제안서
> 안내 문장
## Ⅰ. 제안 개요
- 교육은 {{db:회사.임직원수}}명 규모 조직이 운영함
  - 하위 항목 [확인 필요: 95%]
[작성할 내용: 사업 배경 / 추진 일정]
## Ⅱ. 수행 계획
| 회차 | 주제 |
|---|---|
| 1 | AI 기초 |
"""


def test_hwpx_writer_base_and_template():
    with tempfile.TemporaryDirectory() as t:
        out = hw.write_md(MD, Path(t) / "a.hwpx", None, 11, boxes="auto")
        P = _parts(out)
        _counts_ok(P["Contents/header.xml"])
        sec = P["Contents/section0.xml"]
        assert "<hp:secPr" in sec and sec.count("<hp:tbl ") == 3, "작성할 내용 칸 2개(표시 1 + 자동 1) + 표 1개"
        assert "✎ 작성할 내용" in sec and "사업 배경" in sec and "{{db:회사.임직원수}}" in sec
        assert "○ 교육은" in sec and "- 하위 항목" in sec
        if PAST:
            out2 = hw.write_md(MD, Path(t) / "b.hwpx", PAST[0], 12)
            P2 = _parts(out2)
            _counts_ok(P2["Contents/header.xml"])
            assert "masterPage " not in P2["Contents/section0.xml"]
            assert "BinData" not in P2["Contents/content.hpf"], "서식 문서의 그림은 가져오지 않음"
            body_tpl = zipfile.ZipFile(PAST[0]).read("Contents/section0.xml").decode("utf-8")
            first = re.findall(r"<hp:t>([^<]{8,})</hp:t>", body_tpl)[0]
            assert first not in P2["Contents/section0.xml"], "서식 문서의 본문은 가져오지 않음"
    print("ok hwpx writer")


def test_pick_template_prefers_notice_form():
    if not PAST:
        print("skip pick_template (지난 제안서 HWPX 없음)")
        return
    with tempfile.TemporaryDirectory() as t:
        orig = (hw.conv.FILES_DIR, hw.FINALS_FILES, hw.PAST_DIR)
        try:
            hw.conv.FILES_DIR, hw.FINALS_FILES, hw.PAST_DIR = Path(t) / "files", Path(t) / "finals", Path(t) / "past"
            (Path(t) / "past").mkdir()
            shutil.copy2(PAST[0], Path(t) / "past" / "지난_최종.hwpx")
            assert hw.pick_template("R26TEST000001-000")["kind"] == "지난 최종본"
            d = Path(t) / "files" / "R26TEST000001-000"
            d.mkdir(parents=True)
            (d / "제안서 작성 서식.hwp").write_bytes(b"HWP")
            r = hw.pick_template("R26TEST000001-000")
            assert r["kind"] == "지난 최종본" and "HWP(옛 형식)" in r["note"]
            shutil.copy2(PAST[0], d / "제안서 작성 양식.hwpx")
            assert hw.pick_template("R26TEST000001-000")["kind"] == "발주처 양식"
            shutil.rmtree(Path(t) / "past")
            (d / "제안서 작성 양식.hwpx").unlink()
            assert hw.pick_template("R26TEST000001-000")["kind"] == "기본 서식"
        finally:
            hw.conv.FILES_DIR, hw.FINALS_FILES, hw.PAST_DIR = orig
    print("ok pick_template")


def test_page_rule_min_20():
    assert c.MIN_PAGES == 20
    assert c.page_rule("") == {"min": 20, "max": None, "note": ""}
    assert c.page_rule("A4 기준 50쪽 이내 권장") == {"min": 20, "max": 50, "note": ""}
    assert c.page_rule("30페이지 이상")["min"] == 30
    r = c.page_rule("15쪽 이내")
    assert r["min"] == 15 and r["note"], "RFP 최대가 더 작으면 발주처 규격 우선"
    assert c.page_rule("교육 인원 20명 이상")["min"] == 20 and c.page_rule("교육 인원 40명 이상")["min"] == 20, "쪽 단위만 셈"
    assert c.page_ok(12, c.page_rule("")) is False and c.page_ok(24, c.page_rule("50쪽 이내")) is True and c.page_ok(55, c.page_rule("50쪽 이내")) is False
    assert "8쪽" in c.page_fix(12, c.page_rule(""))
    print("ok page rule (최소 20쪽)")


def test_guard_numbers():
    body = "1. 과정 구성\n- 총 40시간 운영, 만족도 95% 달성 목표\n- 실적 {{db:실적.유사사업수}}건 · 강사 12명\n[작성할 내용: 2026년 일정]"
    out, fl = ai.guard_numbers(body, {"40", "2026"})
    assert out.startswith("1. 과정 구성"), "목록 번호는 그대로"
    assert "40시간" in out and "[확인 필요: 95%]" in out and "[확인 필요: 12명]" in out
    assert "{{db:실적.유사사업수}}" in out and "[작성할 내용: 2026년 일정]" in out
    assert fl == ["95%", "12명"], fl
    print("ok guard numbers")


class _Msg:
    def __init__(self, text):
        self.stop_reason, self.model = "end_turn", "claude-opus-5-5"
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.usage = type("U", (), {"input_tokens": 100, "output_tokens": 50})()


class _Stream:
    def __init__(self, text):
        self.text = text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return _Msg(self.text)


class FakeClient:
    def __init__(self, ids):
        self.calls, self.ids = [], ids
        self.beta = type("Beta", (), {"messages": self})()

    def stream(self, **kw):
        self.calls.append(kw)
        secs = [{"id": i, "body": f"- 목차 {i} 운영 방안을 제시함\n- 수료율 98% 보장\n- 회사 인원 {{{{db:회사.임직원수}}}}명\n- [작성할 내용: {i} 사례]",
                 "todo": ["사례 확인"]} for i in self.ids]
        return _Stream(json.dumps({"sections": secs}, ensure_ascii=False))


def _sandbox(tmp: Path):
    shutil.rmtree(tmp, ignore_errors=True)
    dst = tmp / "output" / NID
    dst.mkdir(parents=True)
    for f in ("step02_자격검토.json", "step03_RFP분석.json", "공고요약.json"):
        if (ROOT / "data" / "output" / NID / f).exists():
            shutil.copy2(ROOT / "data" / "output" / NID / f, dst / f)
    orig = (c.OUTPUT_DIR, s01.OUTBOX)
    c.OUTPUT_DIR, s01.OUTBOX = tmp / "output", tmp / "outbox.jsonl"
    return orig


def test_ai_draft_into_a07():
    if not (ROOT / "data" / "output" / NID / "step03_RFP분석.json").exists():
        print("skip ai draft (예시 공고 STEP 03 결과 없음)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="hwpx_ai_"))
    orig = _sandbox(tmp)
    real_write = ai.write
    try:
        R0 = a07.draft(NID)                      # AI 꺼짐 → 규칙 기반 뼈대 + 한글 파일
        assert R0.get("ai") is None and R0["hwpx"]["file"].endswith(".hwpx")
        ids = [s["id"] for s in R0["sections"]]
        fake = FakeClient(ids)
        n = c.Notice(NID)
        res = ai.write(n, R0, client=fake)
        kw = fake.calls[0]
        assert kw["model"] == "claude-opus-5-5" and kw["fallbacks"] == "default" and kw["output_config"]["format"]["type"] == "json_schema"
        assert "references" in kw["messages"][0]["content"]
        sent = json.loads(kw["messages"][0]["content"].split("\n\n", 1)[1])
        tgt = sum(s["target_chars"] for s in sent["sections"])
        assert sent["length"]["min_pages"] >= 20 and tgt >= 20 * c.CHARS_PER_PAGE_11PT, f"목표 글자 수 합계 {tgt}가 20쪽에 못 미침"
        assert res["length"]["pages_estimate"] >= 1 and "chars" in res["length"]
        assert res["sections"][ids[0]]["body"].count("[확인 필요: 98%]") == 1, "RFP에 없는 약속 수치는 표시"
        assert "{{db:회사.임직원수}}" in res["sections"][ids[0]]["body"]
        again = ai.write(n, R0, client=FakeClient(ids))
        assert again["input_hash"] == res["input_hash"], "같은 입력이면 다시 부르지 않음(캐시)"
        ai.write = lambda n_, R_: json.loads((n_.part_dir("04-3") / "A07_AI초안.json").read_text(encoding="utf-8"))
        R = a07.draft(NID)
        assert R["ai"]["model"] == "claude-opus-5-5" and R["sections"][0]["ai_body"]
        assert R["pages"]["min"] >= 20 and R["pages"]["body_estimate"] < R["pages"]["min"]
        toc = (n.part_dir("04-3") / "A07_목차별초안.md").read_text(encoding="utf-8")
        assert "분량 기준: 최소" in toc and "모자람" in toc, "가짜 초안은 짧으므로 모자란 쪽수를 알려야 함"
        assert "AI 본문 초안" in toc and "요구사항 반영 확인" in toc or not R["sections"][0]["requirements"]
        sec = _parts(ROOT / R["hwpx"]["file"] if (ROOT / R["hwpx"]["file"]).exists() else Path(R["hwpx"]["file"]))["Contents/section0.xml"]
        assert "✎ 작성할 내용" in sec and "사례" in sec and "[확인 필요: 98%]" in sec
        import work_export as we
        w3 = we._w3(R)
        assert w3["sections"][0]["ai"] and w3["ai"]["model"] and w3["hwpx"] == f"work/{NID}/A07_목차별초안.hwpx"
        assert str(tmp) not in json.dumps(w3, ensure_ascii=False)
    finally:
        ai.write = real_write
        c.OUTPUT_DIR, s01.OUTBOX = orig
        shutil.rmtree(tmp, ignore_errors=True)
    print("ok ai draft → A07 → hwpx · work doc")


class _Snap:
    def __init__(self, i, d):
        self.id, self._d, self.sets = i, d, []
        self.reference = self

    def to_dict(self):
        return self._d

    def set(self, data, merge=False):
        self.sets.append(data)


class _DB:
    def __init__(self, snaps):
        self.snaps, self.coll = snaps, None

    def collection(self, name):
        self.coll = name
        return self

    def stream(self):
        return iter(self.snaps)


class _Blob:
    def __init__(self, src):
        self.src, self.size = src, src.stat().st_size if src else 0

    def reload(self):
        pass

    def download_to_filename(self, dest):
        shutil.copy2(self.src, dest)

    def upload_from_filename(self, p, content_type=None):
        self.uploaded = (p, content_type)


class _Bucket:
    def __init__(self, src=None):
        self.src, self.blobs = src, {}

    def blob(self, path):
        self.blobs[path] = _Blob(self.src)
        return self.blobs[path]


def test_finals_sync_and_storage_upload():
    if not PAST:
        print("skip finals sync (지난 제안서 HWPX 없음)")
        return
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        orig = (fc.FINALS_DIR, fc.FILES_DIR, fc.TEXT_DIR, fc.INDEX, fc.PAST_DIR)
        fc.FINALS_DIR, fc.FILES_DIR, fc.TEXT_DIR, fc.INDEX, fc.PAST_DIR = t, t / "files", t / "text", t / "index.json", t / "none"
        try:
            ok = _Snap("doc1", {"project": "R26X-000", "kind": "tech", "name": "최종.hwpx", "path": "finals/R26X-000/tech/1_최종.hwpx",
                                "by": {"name": "서하늘", "role": "biz"}, "at": "2026-12-05T10:00"})
            bad = _Snap("doc2", {"project": "x", "name": "a.hwpx", "path": "../etc/passwd"})
            lines = fc.sync(db=_DB([ok, bad]), bucket=_Bucket(PAST[0]))
            assert any("받음" in x for x in lines) and any("건너뜀" in x for x in lines), lines
            assert ok.sets[-1]["server"]["status"] == "받음" and not bad.sets
            ix = fc.load_index()["items"]["doc1"]
            assert ix["by"] == "서하늘" and ix["chars"] > 1000 and (fc.TEXT_DIR / "doc1.md").exists()
            assert fc.sync(db=_DB([ok]), bucket=_Bucket(PAST[0])) == [], "이미 받은 것은 다시 받지 않음"
            hits = fc.search("역량강화 교육", k=1)
            assert hits and hits[0]["id"] == "doc1" and fc.excerpt(hits[0], ["사업 이해"], 3000)
        finally:
            fc.FINALS_DIR, fc.FILES_DIR, fc.TEXT_DIR, fc.INDEX, fc.PAST_DIR = orig
        # 서버가 만든 한글 파일 → Storage work/{공고}/ (바뀐 것만)
        f = t / "A07_목차별초안.hwpx"
        hw.write_md(MD, f)
        real = fs.work_files
        fs.work_files = lambda: iter([("work/R26X-000/A07_목차별초안.hwpx", f)])
        try:
            con = sqlite3.connect(":memory:")
            b = _Bucket()
            st = fs.sync_files(con, bucket=b)
            assert st["files_written"] == 1 and b.blobs["work/R26X-000/A07_목차별초안.hwpx"].uploaded[1] == "application/hwp+zip"
            assert fs.sync_files(con, bucket=_Bucket())["files_changed"] == 0
        finally:
            fs.work_files = real
    print("ok finals sync · storage upload")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    test_hwpx_writer_base_and_template()
    test_pick_template_prefers_notice_form()
    test_page_rule_min_20()
    test_guard_numbers()
    test_ai_draft_into_a07()
    test_finals_sync_and_storage_upload()
    print("all ok")
