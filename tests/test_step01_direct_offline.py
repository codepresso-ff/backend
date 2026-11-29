"""STEP 01 공고 직접 추가 테스트 (인터넷 없이: 이 PC에 띄운 가짜 공고 페이지로 실행).

    .\\.venv\\Scripts\\python tests\\test_step01_direct_offline.py
"""

import functools
import http.server
import json
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
import step01_bid_collector as s01  # noqa: E402
import step01_direct_add as d  # noqa: E402
import step02_qualification as q2  # noqa: E402
import step03_rfp_analyzer as a  # noqa: E402

PAGE = """<html><head><meta charset="utf-8"><title>2026 교직원 AI 활용 교육 운영 용역 입찰공고</title>
<script>var x = "<a href='/nope.pdf'>";</script></head><body>
<h1>2026 교직원 AI 활용 교육 운영 용역 입찰공고</h1>
<p>본 공고는 교직원 대상 생성형 AI 활용 교육 운영 용역입니다. 제안서 제출 마감은 공고문을 참고하세요.</p>
<table><tr><td>첨부</td><td><a href="/files/rfp.hwpx">제안요청서.hwpx</a></td></tr>
<tr><td>첨부</td><td><a href="down.do?fileNo=2">입찰공고문(유의서 포함).hwp</a></td></tr></table>
<a href="https://evil.example.com/x.pdf">다른 사이트 파일</a> <a href="javascript:void(0)">팝업</a> <a href="/board/list">목록</a>
""" + "<p>안내 문구 " * 40 + "</p></body></html>"


def test_page_text_and_links():
    title, text = d.page_text(PAGE)
    assert title.startswith("2026 교직원 AI") and "생성형 AI 활용 교육" in text and "var x" not in text   # 스크립트는 버림
    links = d.page_links(PAGE, "https://www.univ.ac.kr/notice/view?id=1")
    urls = [u for u, _ in links]
    assert urls == ["https://www.univ.ac.kr/files/rfp.hwpx", "https://www.univ.ac.kr/notice/down.do?fileNo=2"], urls   # 다른 사이트·스크립트·목록 링크 제외
    assert links[0][1] == "제안요청서.hwpx" and links[1][1] == "입찰공고문(유의서 포함).hwp"


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):  # 테스트 출력 조용히
        pass

    def do_GET(self):  # down.do?fileNo=2 → 입찰공고문 파일, 나머지는 폴더에서
        if self.path.startswith("/notice/down.do"):
            data = (Path(self.directory) / "bid.hwp").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''%EC%9E%85%EC%B0%B0%EA%B3%B5%EA%B3%A0%EB%AC%B8.hwp")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        return super().do_GET()


def test_add_from_link_end_to_end():
    """링크 하나로: 페이지 본문 + 첨부 2개 받기 → 자격 검토 → RFP 추출 → 공고 요약 → DB '대표 검토 대기' → 중복 차단 → 대표 결정이 DB에 반영."""
    tmp = ROOT / "tests" / "_tmp_direct"
    site = tmp / "site"
    (site / "notice").mkdir(parents=True, exist_ok=True)
    (site / "files").mkdir(exist_ok=True)
    ex = ROOT / "data" / "01_예시공고"
    shutil.copy2(ex / "제안요청서.hwpx", site / "files" / "rfp.hwpx")
    shutil.copy2(ex / "입찰공고문(유의서 포함).hwp", site / "bid.hwp")
    (site / "notice" / "view.html").write_text(PAGE.replace('href="down.do', 'href="/notice/down.do'), encoding="utf-8")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(site)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/notice/view.html"
    orig = (s01.DB_PATH, s01.OUTBOX, d.DIRECT_DIR, q2.OUTPUT_DIR, a.OUTPUT_DIR)
    s01.DB_PATH, s01.OUTBOX = tmp / "test.db", tmp / "outbox.jsonl"
    d.DIRECT_DIR = ROOT / "data" / "files" / "direct_test"
    q2.OUTPUT_DIR = a.OUTPUT_DIR = tmp / "output"
    try:
        r = d.add(url)
        assert r["status"] == d.READY, r
        names = {f["name"] for f in r["files"]["ok"]}
        assert {"공고_페이지본문.txt", "제안요청서.hwpx", "입찰공고문(유의서 포함).hwp"} <= names, names   # 파일명은 페이지의 링크 글자 우선
        assert (tmp / "output" / r["id"] / "공고요약.md").exists() and (tmp / "output" / r["id"] / "공고요약.json").exists()
        con = s01.connect()
        row = dict(con.execute("SELECT * FROM notices WHERE bid_no=?", (r["id"],)).fetchone())
        con.close()
        assert row["status"] == "대표 검토 대기" and row["ntce_kind"] == "직접 추가" and row["url"] == url
        assert row["name"] and row["fit"] is not None and row["priority"] is not None and row["review_rec"]
        events = [json.loads(x)["type"] for x in s01.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert "direct_ready" in events
        try:
            d.add(url)
            raise AssertionError("같은 링크가 두 번 추가됨")
        except SystemExit as e:
            assert "이미 추가한 링크" in str(e)
        q2.decide(str(d.DIRECT_DIR / r["id"]), "불참", "테스트 대표", "시험")
        con = s01.connect()
        assert con.execute("SELECT status FROM notices WHERE bid_no=?", (r["id"],)).fetchone()[0] == "불참"
        con.close()
        bad = d.add("http://127.0.0.1:%d/없는페이지" % srv.server_address[1])    # 열리지 않는 링크 → 분석 실패
        assert bad["status"] == d.FAILED
    finally:
        srv.shutdown()
        s01.DB_PATH, s01.OUTBOX, d.DIRECT_DIR, q2.OUTPUT_DIR, a.OUTPUT_DIR = orig
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(ROOT / "data" / "files" / "direct_test", ignore_errors=True)
        shutil.rmtree(ROOT / "data" / "converted" / "files" / "direct_test", ignore_errors=True)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
