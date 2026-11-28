"""STEP 00 기준 데이터 내보내기: 정합성 확인 앱(Firestore facts)의 값을 자격 검토가 읽는 data/step00_facts.json으로 만듭니다.

기준 데이터(골든 레코드)는 ff/llm-wiki RAG 작업에서 뽑은 후보를 사람이 정합성 확인 앱(factcheck-s05-e871f5, (default) DB)에서
결정한 값입니다. 이 Agent는 그 값을 읽기만 합니다(운영 원칙 1·2).

    Firestore facts/{fact_id}: fact_id, subject, attribute, unit, grade, status(충돌·미확인·재확인·보류·분리필요·확정),
                               value, version, candidates[{value, source, locator, quote}], lastLogId, visibility
    Firestore logs/{id}:       factId, action, version, afterValue, afterStatus, by, at, evidence, reason

→ data/step00_facts.json (계약: docs/step02_qualification.md)
    {"facts": [{key, value, source, as_of, valid_until, version, confirmed_by, status, fact_id, grade}]}

키 규칙: fact_id 앞부분으로 분류(perf→실적, cert·수상·연구소→인증, person→인력, 신용등급→재무.신용평가등급, …) + 대상 + 속성.
상태: '확정'만 '확정'으로 넘기고, 나머지는 '검토 필요'(자격 검토에서 'DB 최신화 필요'로 표시됨).

사용법
    python agent/step00_facts_export.py            # Firestore에서 읽어 data/step00_facts.json 저장
    python agent/step00_facts_export.py --seed ../ff/verify-app/data/facts.seed.json   # Firestore 없이 시드 파일로(모두 확정 전)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402

OUT = s01.DATA_DIR / "step00_facts.json"
FACTS_DB = "(default)"  # 정합성 확인 앱이 쓰는 DB

EXPLICIT = {  # 자격 검토가 찾는 키에 맞춰 직접 정한 것
    "company.credit_rating": "재무.신용평가등급",
}
PREFIX = [  # (fact_id 앞부분, 키 앞부분) — 먼저 맞는 것 사용
    ("perf.", "실적"), ("cert.", "인증"), ("company.award.", "인증"), ("company.rnd_lab.", "인증"),
    ("person.", "인력"), ("curriculum.", "커리큘럼"), ("bid.", "입찰"), ("company.", "회사"),
]
STATUS = {"확정": "확정"}  # 나머지는 '검토 필요'


def _compact(s: str) -> str:
    return re.sub(r"[\s.]+", "", s or "") or "-"


def fact_key(f: dict) -> str:
    fid = f.get("fact_id", "")
    if fid in EXPLICIT:
        return EXPLICIT[fid]
    head = next((k for p, k in PREFIX if fid.startswith(p)), "기타")
    return f"{head}.{_compact(f.get('subject', ''))}.{_compact(f.get('attribute', ''))}"


def _date(s) -> str | None:
    m = re.search(r"(\d{4})[-.년\s]+(\d{1,2})[-.월\s]+(\d{1,2})", str(s or ""))
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else None


def _iso(v) -> str | None:
    if v is None:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def to_contract(f: dict, log: dict | None) -> dict:
    """facts 문서 하나(+결정 기록) → step00_facts.json 항목."""
    value = f.get("value")
    confirmed = f.get("status") == "확정"
    src = None
    if log and log.get("evidence"):
        src = log["evidence"]
    if not src:  # 확정값과 같은 후보의 출처, 없으면 첫 후보
        cands = f.get("candidates") or []
        hit = next((c for c in cands if value is not None and str(c.get("value")) == str(value)), None) or (cands[0] if cands else {})
        src = " ".join(x for x in (hit.get("source"), hit.get("locator")) if x) or None
    valid_until = _date(value) if "validity" in f.get("fact_id", "") or "유효" in f.get("attribute", "") else None
    return {
        "key": fact_key(f),
        "value": value if value is not None else None,
        "unit": f.get("unit") or "",
        "source": src,
        "as_of": (_iso(log.get("at")) or "")[:10] or None if log else None,
        "valid_until": valid_until,
        "version": str(f.get("version") or 0),
        "confirmed_by": (log or {}).get("by") if confirmed else None,
        "status": STATUS.get(f.get("status", ""), "검토 필요"),
        "fact_id": f.get("fact_id"),
        "fact_status": f.get("status"),
        "grade": f.get("grade"),
        "label": f"{f.get('subject', '')} · {f.get('attribute', '')}",
    }


def load_firestore() -> tuple[list[dict], dict]:
    import firestore_sync as fs  # 같은 agent/ 폴더(인증 설정 공유)
    db = fs._client(FACTS_DB)
    facts = [d.to_dict() for d in db.collection("facts").stream()]
    logs = {}
    for f in facts:
        lid = f.get("lastLogId")
        if lid:
            snap = db.collection("logs").document(lid).get()
            if snap.exists:
                logs[f["fact_id"]] = snap.to_dict()
    return facts, logs


def export(seed: Path | None = None, out: Path = OUT) -> dict:
    if seed:
        facts, logs, origin = json.loads(seed.read_text(encoding="utf-8"))["facts"], {}, f"seed:{seed.name}"
    else:
        facts, logs = load_firestore()
        origin = f"firestore:{s01._read_env_file().get('FIREBASE_PROJECT_ID') or os.environ.get('FIREBASE_PROJECT_ID', '')}/{FACTS_DB}/facts"
    items = [to_contract(f, logs.get(f.get("fact_id"))) for f in sorted(facts, key=lambda x: x.get("fact_id", ""))]
    data = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "origin": origin, "facts": items}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="정합성 확인 앱 facts → data/step00_facts.json")
    ap.add_argument("--seed", type=Path, help="Firestore 대신 facts.seed.json에서 읽기")
    args = ap.parse_args(argv)
    data = export(args.seed)
    n_ok = sum(1 for f in data["facts"] if f["status"] == "확정")
    print(f"내보냄: {OUT.relative_to(s01.PROJECT).as_posix()} · {len(data['facts'])}건 (확정 {n_ok}, 확정 전 {len(data['facts']) - n_ok}) · {data['origin']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
