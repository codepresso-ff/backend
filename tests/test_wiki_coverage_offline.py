"""LLM Wiki 보유 판정 오프라인 테스트 (실제 위키 없이 예시 페이지로).

    python tests/test_wiki_coverage_offline.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import wiki_coverage as w  # noqa: E402


def _page(path, title, rows, heading="## 핵심 값", head="| 항목 | 값 | 상태 | 근거 |"):
    body = f"# {title}\n\n## 개요\n\n{title} 개요.\n\n{heading}\n\n{head}\n|---|---|---|---|\n" + "\n".join(rows) + "\n\n## 관련 페이지\n"
    return {"path": path, "title": title, "type": "entity", "confidence": "medium", "facts": [], "summary": title, "body": body}


PAGES = (
    _page("entities/company/lm", "회사", ["| 대표 | 권도윤 | 확인 | [^1] |", "| 설립 | 2018-04-02 | 확인 | [^2] |",
                                         "| 임직원 수 `{{fact:company.headcount}}` | 42 / 39 | ⚠ 충돌 — [[conflicts/x]] | [^3] |"]),
    _page("entities/certs/credit-rating", "신용평가등급", ["| 등급 `{{fact:company.credit_rating}}` | B0 | ⚠ 미확인 — [[conflicts/y]] | [^1] |",
                                                       "| 확인서 | 없음 | 최근년도 확인서 필요 | [^2] |"]),
    _page("entities/certs/venture", "벤처기업", ["| 유효기간 | 2025-09-22 ~ 2028-09-21 | 확인(소개서와 일치) | [^1] |"]),
    _page("entities/certs/iso9001", "ISO 9001", ["| 유효기간 `{{fact:cert.iso9001.validity}}` | 2026-05-14까지 | ⚠ 재확인 — 경과 | [^1] |"]),
    _page("entities/projects/telecom-b", "통신 B 과정", ["| 금액 | 65,000,000원 | 확인(모든 문서 일치) | [^1] |", "| 실적증명서 | 없음 | — | |"]),
    _page("syntheses/missing-evidence", "폴더에 없는 증빙", ["| 신용평가등급 확인서 | 정량 10점 | 없음 |", "| 실적증명서 | 실적 인정 | 2건뿐, 발급일 없음 |"],
          heading="## 분석", head="| 필요한 것 | 왜 필요한가 | 폴더 상태 |"),
)


def test_classify():
    assert w.classify("2018-04-02", "확인", None) == "확인"
    assert w.classify("14,500천원", "엑셀·대학C 제안서 일치", None) == "확인"
    assert w.classify("B0", "⚠ 미확인 — [[conflicts/y]]", None) == "확인 필요"
    assert w.classify("없음", "최근년도 확인서 필요", None) == "자료 없음"
    assert w.classify("B0", "⚠ 미확인", "확정") == "확인"          # 정합성 확인 앱 확정이 우선


def test_has_data_without_confirmed_facts():
    """정합성 확인 앱에 확정값이 하나도 없어도, 위키가 원자료로 확인한 값이 있으면 '있음' (이전 버그: 전부 '확인 필요')."""
    r = w.judge({"id": "Q1", "name": "기본 자격"}, PAGES, {})
    assert r["level"] == "있음" and r["counts"]["확인"] == 2                 # 대표·설립만(임직원 수 행은 제외)
    assert w.judge({"id": "Q6", "name": "실적"}, PAGES, {})["level"] == "있음"


def test_conflict_only_is_check_needed():
    r = w.judge({"id": "Q7", "name": "신용평가등급"}, PAGES, {})
    assert r["level"] == "확인 필요" and r["pending_facts"] == ["company.credit_rating"]
    assert w.judge({"id": "Q7", "name": "신용평가등급"}, PAGES, {"company.credit_rating": "확정"})["level"] == "일부 있음"  # 확정 + 확인서 없음


def test_cert_narrowed_to_required():
    r = w.judge({"id": "Q8", "name": "인증", "reason": "ISO 9001 인증 보유 업체"}, PAGES, {})
    assert [p["path"] for p in r["pages"]] == ["entities/certs/iso9001"] and r["level"] == "확인 필요"
    assert w.judge({"id": "Q8", "name": "인증", "reason": "벤처기업 확인서"}, PAGES, {})["level"] == "있음"


def test_missing_and_notice_conditions():
    assert w.judge({"id": "Q5", "name": "지역 제한"}, PAGES, {})["level"] == "없음"
    assert w.judge({"id": "Q9", "name": "공동수급"}, PAGES, {})["level"] == "공고 조건"
    assert w.judge({"id": "D1", "name": "제출서류"}, PAGES, {})["level"] in ("없음", "일부 있음", "확인 필요")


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
