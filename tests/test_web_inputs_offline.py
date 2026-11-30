"""사이트 입력 반영 오프라인 테스트 (Firestore 없이 가짜 DB로).

    python tests/test_web_inputs_offline.py
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import web_inputs as w  # noqa: E402


def test_target_mapping():
    assert w._target("R26BK01860047-000") == "R26BK01860047"     # 나라장터: 공고번호
    assert w._target("D20261129-01") == "D20261129-01"           # 직접 추가: 폴더 이름
    assert w._target("01_예시공고") == "01_예시공고"


def test_public_only():
    for bad in ("http://127.0.0.1/x", "http://localhost/a", "http://10.0.0.5/f.hwp", "http://169.254.169.254/latest",
                "http://[::1]/", "file:///etc/passwd", "ftp://example.com/a", "javascript:alert(1)", ""):
        assert not w.public_url(bad), bad


class _Doc:
    def __init__(self, i, d): self.id, self._d = i, d
    def to_dict(self): return self._d


class _Coll:
    def __init__(self, docs, sink): self.docs, self.sink = docs, sink
    def stream(self): return [_Doc(i, d) for i, d in self.docs.items()]
    def document(self, i): return _Ref(self.sink, i)


class _Ref:
    def __init__(self, sink, i): self.sink, self.i = sink, i
    def set(self, data, merge=False): self.sink[self.i] = data


class _DB:
    def __init__(self, cols): self.cols, self.sink = cols, {}
    def collection(self, name): return _Coll(self.cols.get(name, {}), self.sink)


def test_decisions_applied_once(monkey=None):
    import step02_qualification as q2
    calls = []
    orig = q2.decide
    q2.decide = lambda t, v, by, reason="": calls.append((t, v, by)) or {"rfp": None}
    try:
        db = _DB({"proposal_decisions": {
            "a": {"notice": "R26BK01860047-000", "value": "참여", "by": "대표", "at": "2026-11-30T10:00:00"},
            "b": {"notice": "R26BK01860048-000", "value": "불참", "auto": True, "by": {"role": "system"}, "at": "2026-11-30T10:01:00"},
            "c": {"notice": "R26BK01860049-000", "value": "대기", "by": "대표", "at": "2026-11-30T10:02:00"}}})
        con = sqlite3.connect(":memory:")
        con.executescript(w.STATE_SCHEMA)
        w.fs.prefix = lambda: "proposal_"
        assert len(w.apply_decisions(db, con, dry_run=True)) == 3 and not calls          # 미리 보기는 아무것도 안 바꿈
        w.apply_decisions(db, con, dry_run=False)
        assert calls == [("R26BK01860047", "참여", "대표 (사이트)"), ("R26BK01860048", "불참", "자동 규칙(주간 작성 한도)")]
        assert w.apply_decisions(db, con, dry_run=False) == []                            # 같은 결정은 다시 반영하지 않음
        db.cols["proposal_decisions"]["a"] = {**db.cols["proposal_decisions"]["a"], "value": "보류", "at": "2026-11-30T11:00:00"}
        w.apply_decisions(db, con, dry_run=False)
        assert calls[-1] == ("R26BK01860047", "보류", "대표 (사이트)")                    # 결정을 바꾸면 다시 반영
    finally:
        q2.decide = orig


def test_direct_rejects_private_link():
    db = _DB({"proposal_direct": {"r1": {"url": "http://192.168.0.10/notice", "status": "자동 분석 중", "at": "1"}}})
    con = sqlite3.connect(":memory:")
    con.executescript(w.STATE_SCHEMA)
    w.fs.prefix = lambda: "proposal_"
    out = w.apply_direct(db, con, dry_run=False)
    assert "거부" in out[0] and db.sink["r1"]["status"] == "분석 실패"
    assert w.apply_direct(db, con, dry_run=False) == []


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except Exception as e:  # noqa: BLE001
                fails += 1
                print(f"FAIL {name}: {e!r}")
    sys.exit(1 if fails else 0)
