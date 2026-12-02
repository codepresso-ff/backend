"""위키 자동 반영(wiki_ingest) 오프라인 테스트 — Claude API 대신 정해진 도구 호출을 돌려주는 가짜 클라이언트로
run → (검토) → apply(커밋 · 올리기) 전체 흐름을 위키 복사본과 임시 git 원격에서 확인합니다. 네트워크·API 키·비용 없음.

    python tests/test_wiki_ingest_offline.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import wiki_coverage as wc  # noqa: E402

REAL_WIKI = wc.wiki_dir()
DOC = "신규_실적증명서_테스트.txt"
DOC_TEXT = "실적증명서\n\n발주기관: 시험 공공기관 Z\n사업명: 시험용 AI 교육 운영\n계약 금액 15,000,000원(부가세 별도)\n수행 기간 2026-03-02 ~ 2026-04-30\n"


def make_ff(tmp: Path) -> Path:
    ff = tmp / "ff"
    for rel in ("llm-wiki/CLAUDE.md", "llm-wiki/.gitignore", "llm-wiki/scripts", "llm-wiki/wiki", "llm-wiki/chunks", "_cache",
                "verify-app/data/facts.seed.json"):
        s, d = REAL_WIKI.parent / rel, ff / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(s, d) if s.is_dir() else shutil.copy2(s, d)
    (ff / "llm-wiki/inbox").mkdir()
    (ff / "llm-wiki/inbox" / DOC).write_text(DOC_TEXT, encoding="utf-8")
    # 위키를 git 저장소로(실제처럼), 원격은 임시 bare 저장소
    remote = tmp / "remote.git"
    git = lambda *a, cwd=ff / "llm-wiki": subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)  # noqa: E731
    git("init", "-q", "--bare", str(remote), cwd=tmp)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "test"); git("config", "user.email", "test@example.invalid")
    git("remote", "add", "origin", str(remote))
    r = subprocess.run([sys.executable, "scripts/commit.py", "-m", "init", "--push"], cwd=ff / "llm-wiki", capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return ff


SOURCE = """---
title: 시험 공공기관 Z 실적증명서
type: source
sources: [cert-perf-test-z]
facts: []
confidence: high
visibility: 내부
created: {d}
updated: {d}
---

# 시험 공공기관 Z 실적증명서

## 문서 정보

| 항목 | 값 |
|---|---|
| slug | `cert-perf-test-z` |
| 원본 경로 | `자료_추가/{doc}` |

## 요약

- 계약 금액은 15,000,000원(부가세 별도)이다.[^1]

## 이 문서가 근거가 되는 페이지

- [[entities/projects/other-performance]]

## 주의

- 없음

## 참고 문서

<!-- refs:start -->
<!-- refs:end -->

[^1]: @cert-perf-test-z "계약 금액 15,000,000원(부가세 별도)"
"""


class FakeClient:
    """정해진 순서로 도구를 부르는 가짜 Claude. 각 단계는 (도구 이름, 입력을 만드는 함수)."""

    def __init__(self, agent_ref):
        self.agent_ref = agent_ref
        self.i = 0
        self.beta = NS(messages=NS(create=self.create))
        self.calls = []

    def steps(self):
        ws = self.agent_ref["agent"].ws
        today = __import__("datetime").date.today().isoformat()
        other = ws.wiki / "wiki/entities/projects/other-performance.md"
        return [
            ("list_inbox", lambda: {}),
            ("register_document", lambda: {"file": DOC, "slug": "cert-perf-test-z", "group": "증빙", "authority": 1, "visibility": "내부"}),
            ("read_chunks", lambda: {"slug": "cert-perf-test-z", "start": 1, "limit": 10}),
            ("finish", lambda: {"summary": "너무 이른 finish", "new_conflicts": [], "notes": ""}),   # 검사 전이라 거부돼야 함
            ("write_page", lambda: {"path": "sources/cert-perf-test-z", "content": SOURCE.format(d=today, doc=DOC)}),
            ("write_page", lambda: {"path": "entities/projects/other-performance",
                                    "content": other.read_text(encoding="utf-8").replace("## 관련 페이지\n", "## 관련 페이지\n\n- [[sources/cert-perf-test-z]] — 새 실적증명서(시험)\n", 1)}),
            ("write_page", lambda: {"path": "../../etc/x", "content": "---\n"}),                       # 경로 밖이라 거부돼야 함
            ("run_checks", lambda: {}),
            ("finish", lambda: {"summary": "시험 실적증명서를 source 로 등록하고 기타 실적에 링크함", "new_conflicts": [], "notes": "시험 데이터"}),
        ]

    def create(self, **kw):
        self.calls.append(kw)
        name, make = self.steps()[self.i]
        self.i += 1
        block = NS(type="tool_use", id=f"t{self.i}", name=name, input=make())
        return NS(stop_reason="tool_use", content=[block], usage=NS(input_tokens=100, output_tokens=10, cache_read_input_tokens=50, cache_creation_input_tokens=0))


def main():
    tmp = Path(tempfile.mkdtemp(prefix="wiki-ingest-test-"))
    try:
        ff = make_ff(tmp)
        cwd = os.getcwd()
        os.chdir(tmp)
        os.environ["LLM_WIKI_DIR"] = "ff/llm-wiki"   # 상대 경로(.env 기본값처럼)에서도 스크립트 경로가 맞아야 함
        import wiki_ingest as wi

        ref = {}
        orig_agent = wi.Agent

        class SpyAgent(orig_agent):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                ref["agent"] = self
        wi.Agent = SpyAgent
        fake = FakeClient(ref)
        rep = wi.run(max_turns=20, client=fake)
        assert rep["status"] == "review", rep.get("error")

        # 도구 결과: 이른 finish·경로 밖 쓰기는 오류로 돌려줌, 나머지는 정상
        errs = [r for kw in fake.calls for m in kw["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                for r in m["content"] if r.get("is_error")]
        assert len({r["tool_use_id"] for r in errs}) == 2, errs
        req = fake.calls[0]
        assert req["model"] == "claude-opus-5-5" and req["fallbacks"] == "default" and req["output_config"]["effort"] == "high"
        assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in req["tools"])

        # 실제(복사본) 위키는 그대로, 제안에만 바뀜
        paths = {c["path"] for c in rep["changes"]}
        assert "llm-wiki/wiki/sources/cert-perf-test-z.md" in paths and "llm-wiki/wiki/log.md" in paths
        assert f"자료_추가/{DOC}" in paths and "llm-wiki/chunks/extra_docs.json" in paths
        assert not (ff / "llm-wiki/wiki/sources/cert-perf-test-z.md").exists()
        run_dir = ff / ".wiki-runs" / rep["id"]
        diff = (run_dir / "changes.diff").read_text(encoding="utf-8")
        assert "cert-perf-test-z#001" in diff  # cite.py 가 각주를 청크 ID 로 바꿈
        assert rep["usage"]["requests"] == 9

        assert rep["base_commit"] and rep["log_head"].startswith("[") and "ingest | " in rep["log_head"]

        # 적용 전 실제 위키가 바뀌면(커밋 안 된 변경) 거부
        page = ff / "llm-wiki/wiki/entities/projects/other-performance.md"
        orig = page.read_text(encoding="utf-8")
        page.write_text(orig + "\n", encoding="utf-8")
        try:
            wi.apply(rep["id"])
            raise AssertionError("바뀐 위키에 적용하면 안 됨")
        except wi.IngestError as e:
            assert "커밋하지 않은 변경" in str(e), e
        page.write_text(orig, encoding="utf-8")

        # 적용
        wi.apply(rep["id"])
        assert (ff / "llm-wiki/wiki/sources/cert-perf-test-z.md").exists()
        assert (ff / "자료_추가" / DOC).exists() and not (ff / "llm-wiki/inbox" / DOC).exists()
        man = json.loads((ff / "llm-wiki/chunks/manifest.json").read_text(encoding="utf-8"))
        assert any(m["doc"] == "cert-perf-test-z" and m["path"] == f"자료_추가/{DOC}" for m in man)
        assert "자동 · 실행" in (ff / "llm-wiki/wiki/log.md").read_text(encoding="utf-8")
        final = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert final["status"] == "applied"
        # 커밋(메시지 = 로그 머리글) · 원격에 올림 · 작업 트리 깨끗
        g = final["git"]
        assert g["commit"] and g["pushed"] and not g["push_error"], g
        msg = subprocess.run(["git", "log", "-1", "--format=%s"], cwd=ff / "llm-wiki", capture_output=True, text=True).stdout.strip()
        assert msg == rep["log_head"], msg
        remote_head = subprocess.run(["git", "--git-dir", str(tmp / "remote.git"), "rev-parse", "main"], capture_output=True, text=True).stdout.strip()
        assert remote_head == g["commit"], (remote_head, g)
        assert wi.wiki_dirty() == [], wi.wiki_dirty()
        tracked = subprocess.run(["git", "ls-files"], cwd=ff / "llm-wiki", capture_output=True, text=True).stdout
        assert "inbox/processed" not in tracked and DOC not in tracked   # 원본은 올리지 않음
        assert "받음" in wi.wiki_pull()
        print("wiki_ingest offline tests ok")
    finally:
        os.chdir(cwd) if 'cwd' in locals() else None
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
