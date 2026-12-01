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


def test_history_by_nature():
    body = ("## 핵심 값\n\n| 항목 | 값 | 상태 | 근거 |\n|---|---|---|---|\n| 임직원 수 `{{fact:company.headcount}}` | 39명 | 확정 | [^1] |\n\n"
            "## 시점별 기록\n\n| 항목 | 값 | 기준 시점 | 근거 |\n|---|---|---|---|\n| 임직원 수 | 42명 | 2025-11 | [^2] |\n| 임직원 수 | 39명 | 2026-10 | [^3] |\n")
    h = ce._history(body, "고정")
    assert [r["at"] for r in h["임직원 수"]] == ["2026-10", "2025-11"]  # 최신순(아래 행이 나중)
    assert ce._history(body, "누적") == {}  # 누적은 이력 표를 쓰지 않음
    assert ce._label("임직원 수 `{{fact:company.headcount}}`") == "임직원 수"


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
    # 화면이 읽는 모양은 그대로, 성격별 정보는 필드를 더하기만 함(CLAUDE.md 9장)
    pages = [p for g in d["groups"] for p in g["pages"]]
    assert all({"path", "title", "created", "updated", "items"} <= set(p) for p in pages)
    assert all({"label", "value", "status", "cls"} <= set(i) for i in items)
    assert set(d["natures"]) <= {"고정", "누적", "갱신"} and all(p["nature"] for p in pages)
    assert all(p.get("record_key") for p in pages if p["nature"] == "누적")
    head = next(i for i in items if i.get("fact") == "company.headcount")
    assert head["history"] and "시점별 기록" in head["status"]
    assert any(i.get("derived") for i in d["groups"][0]["pages"][0]["items"])  # 누적 기록에서 센 값


if __name__ == "__main__":
    test_parse_log()
    test_history_by_nature()
    test_build_from_wiki()
    print("company_export offline tests ok")
