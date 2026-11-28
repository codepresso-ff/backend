"""회사 정보 내보내기 오프라인 테스트 (Firebase 접속 없이 실행).

    python tests/test_company_export_offline.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import company_export as ce  # noqa: E402
import wiki_coverage as wc  # noqa: E402


def test_parse_log():
    text = "# 작업 기록\n\n## [2026-11-27] ingest | 첫 구축\n- 원본 38개\n- [[conflicts/a]] 추가\n\n## [2026-11-28] resolve | 결정 반영\n- 1건\n"
    log = ce.parse_log(text)
    assert [x["date"] for x in log] == ["2026-11-28", "2026-11-27"]  # 최신순
    assert log[1]["op"] == "ingest" and log[1]["lines"] == ["원본 38개", "a 추가"]


def test_build_from_wiki():
    if not (wc.wiki_dir() / "wiki").exists():
        print("  (위키 없음: build 테스트 건너뜀)")
        return
    d = ce.build()
    assert d["groups"] and d["groups"][0]["key"] == "company"
    items = [i for g in d["groups"] for p in g["pages"] for i in p["items"]]
    assert items and all(i["cls"] in ("확인", "확인 필요", "자료 없음") for i in items)
    assert any(i.get("fact") == "company.headcount" for i in items)
    s = json.dumps(d, ensure_ascii=False)
    assert not any(x in s for x in ("30억", "180억", "상환전환"))  # 대외비 투자 조건이 섞이면 안 됨
    assert len(s.encode()) < 900_000  # Firestore 문서 하나(1MiB) 안


if __name__ == "__main__":
    test_parse_log()
    test_build_from_wiki()
    print("company_export offline tests ok")
