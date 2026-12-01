"""Firestore 동기화 오프라인 테스트 (Firebase 접속·firebase-admin 없이 실행).

    python tests/test_firestore_sync_offline.py
"""

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import firestore_sync as fs  # noqa: E402
import step01_bid_collector as s01  # noqa: E402


def _con() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript(s01.SCHEMA)
    for table, cols in s01.MIGRATIONS.items():
        for col, typ in cols.items():
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.execute("INSERT INTO notices(bid_no, bid_ord, name, grade, status, manual_excluded, raw) VALUES (?,?,?,?,?,?,?)",
                ("R26BK00000001", "000", "AI 교육 용역", "A", "수집됨", 0, json.dumps({"bidNtceNo": "R26BK00000001"})))
    con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES ('R26BK00000001','2026-11-28','상태','수집됨','대표 검토 대기')")
    con.execute("INSERT INTO runs(started_at, status) VALUES ('2026-11-28 08:00:00', 'ok')")
    return con


def test_to_fs_rules():
    v = fs.to_fs({"": 1, "__name__": 2, "rows": [[1, 2], [3]], "t": (1, (2, 3)), "nan": float("nan"),
                  "big": 2**70, "p": Path("a/b")})
    assert v["_"] == 1 and v["name"] == 2
    assert v["rows"] == [{"values": [1, 2]}, {"values": [3]}]   # 배열 안 배열 금지
    assert v["t"] == [1, {"values": [2, 3]}]
    assert v["nan"] is None and v["big"] == str(2**70) and v["p"] == "a/b"


def test_doc_id():
    assert fs.doc_id("a/b") == "a_b"
    assert fs.doc_id("..") == "_.._"
    assert fs.doc_id("__x__") == "___x___"
    assert fs.doc_id("01_예시공고") == "01_예시공고"


def test_split_big():
    small = fs.split_big("rfp_analyses/X", {"id": "X", "a": "b"})
    assert small == [("rfp_analyses/X", {"id": "X", "a": "b"})]
    data = {"id": "X", "name": "큰 문서", "body": "가" * 700_000}
    parts = fs.split_big("rfp_analyses/X", data)
    assert parts[0][0] == "rfp_analyses/X" and parts[0][1]["_chunked"] == len(parts) - 1 >= 2
    assert all(p.startswith("rfp_analyses/X/chunks/") for p, _ in parts[1:])
    assert all(len(d["json"].encode("utf-8")) < 1_000_000 for _, d in parts[1:])
    assert json.loads("".join(d["json"] for _, d in parts[1:])) == data


def test_db_docs():
    docs = dict(fs.iter_db_docs(_con()))
    n = docs["notices/R26BK00000001"]
    assert n["raw"] == {"bidNtceNo": "R26BK00000001"} and n["manual_excluded"] is False and n["nid"] == "R26BK00000001-000"
    assert "notices/R26BK00000001/history/1" in docs and "runs/1" in docs


def test_output_and_outbox_docs():
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        f = root / "out" / "R26BK00000001-000"
        f.mkdir(parents=True)
        (f / "step02_자격검토.json").write_text(json.dumps({"recommendation": "확인 후 참여 가능"}), encoding="utf-8")
        (f / "step03_RFP분석.json").write_text(json.dumps({"name": "AI 교육"}), encoding="utf-8")
        docs = dict(fs.iter_output_docs(root / "out"))
        assert docs["qualifications/R26BK00000001-000"]["recommendation"] == "확인 후 참여 가능"
        assert docs["rfp_analyses/R26BK00000001-000"]["id"] == "R26BK00000001-000"
        ob = root / "outbox.jsonl"
        ob.write_text(json.dumps({"type": "review_ready", "dedupe": "review:1"}) + "\n깨진 줄\n", encoding="utf-8")
        ev = list(fs.iter_outbox_docs(ob))
        assert len(ev) == 1 and ev[0][1]["read"] is False


def test_prefix_separates_collections():
    assert fs.with_prefix("notices/R1/history/3", "proposal_") == "proposal_notices/R1/history/3"
    assert fs.with_prefix("meta/sync", "") == "meta/sync"
    assert fs.DEFAULT_PREFIX == "proposal_"
    docs = fs.collect_docs(_con(), site=False)
    pre = fs.prefix()
    assert docs and all(p.startswith(pre) for p, _ in docs)
    assert not any(p.split("/")[0] in ("facts", "logs") for p, _ in docs)  # 정합성 확인 앱 컬렉션과 안 겹침


def test_plan_only_changed():
    con = _con()
    docs = [(p, fs.to_fs(d)) for p, d in fs.iter_db_docs(con)]
    todo = fs.plan(con, docs)
    assert len(todo) == len(docs)
    con.executemany("INSERT INTO firestore_sync(path, hash, synced_at) VALUES (?,?,'t')", [(p, h) for p, _, h in todo])
    assert fs.plan(con, docs) == []                                   # 바뀐 것 없으면 안 씀
    changed = [(p, d | {"status": "대표 검토 대기"}) if p.startswith("notices/R") and p.count("/") == 1 else (p, d) for p, d in docs]
    assert [p for p, _, _ in fs.plan(con, changed)] == ["notices/R26BK00000001"]
    assert len(fs.plan(con, docs, full=True)) == len(docs)



def test_hash_ignores_generated_at():
    a = {"x": 1, "generated_at": "2026-12-01T23:03:46", "summary": {"generated_at": "a", "d_day": 3}}
    b = {"x": 1, "generated_at": "2026-12-01T23:05:47", "summary": {"generated_at": "b", "d_day": 3}}
    assert fs.content_hash(a) == fs.content_hash(b)                                  # 시각만 다르면 같은 문서
    assert fs.content_hash(a) != fs.content_hash({**a, "summary": {"generated_at": "a", "d_day": 2}})   # D-day 는 진짜 변경
    c1 = {"i": 0, "json": '{"generated_at": "2026-12-01T23:03:46", "v": 1}'}
    c2 = {"i": 0, "json": '{"generated_at": "2026-12-01T23:05:47", "v": 1}'}
    assert fs.content_hash(c1) == fs.content_hash(c2)                                # 나눠 올린 조각도 같음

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
