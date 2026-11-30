"""사이트(front)에서 들어온 입력을 파이프라인에 반영합니다.

사이트는 Firestore에 기록만 하고, 파이프라인(SQLite·검토표·STEP 03 ⑧)은 이 모듈이 바꿉니다.
  1. proposal_decisions — 대표·매니저의 참여/보류/불참(주간 한도 자동 불참 포함)
     → step02_qualification.decide()와 같은 일: 검토표·공고 DB 상태 기록, '참여'면 ⑧ 담당자별 요청·알림
     '대기'(대표가 자동 불참을 취소한 상태)는 결정이 아니므로 기록만 하고 넘어갑니다.
  2. proposal_direct — 공고 직접 추가 요청(링크)
     → step01_direct_add.add(): 공고문·첨부를 받아 자격 검토 → 공고 요약 → 공고 DB '대표 검토 대기'
     요청 문서의 status를 '분석 완료'·'분석 실패'로 바꾸고 공고 id를 남깁니다.

이미 반영한 입력은 SQLite web_inputs 표(문서 경로 → 반영한 값)로 기억해 두 번 반영하지 않습니다.
사이트는 익명 로그인이라 누구나 요청을 넣을 수 있으므로, 직접 추가 링크는 공개 인터넷 주소만 받습니다
(내부망·로컬 주소, 그 주소로 가는 리다이렉트는 막음).

사용법
    python agent/web_inputs.py              # 반영
    python agent/web_inputs.py --dry-run    # 반영할 것만 보여 줌(아무것도 바꾸지 않음)
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import re
import socket
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import firestore_sync as fs  # noqa: E402
import step01_bid_collector as s01  # noqa: E402

DECISIONS = ("참여", "보류", "불참")
MAX_DIRECT_PER_RUN = 5     # 한 번 실행에 처리할 직접 추가 요청 수(요청이 몰려도 서버가 오래 붙잡히지 않게)
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS web_inputs (
    path TEXT PRIMARY KEY,      -- Firestore 문서 경로(접두어 제외), 예: decisions/R26BK01860047-000
    applied TEXT NOT NULL,      -- 반영한 값(결정: 값|시각, 직접 추가: 결과 상태)
    result TEXT,
    at TEXT NOT NULL
);
"""


# ---------------------------------------------------------------------------
# 공개 주소만 (직접 추가 링크)
# ---------------------------------------------------------------------------


def public_host(host: str) -> bool:
    """호스트가 공개 인터넷 주소로만 풀리는지(사설·루프백·링크로컬·예약 주소면 False)."""
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            return False
    return bool(infos)


def public_url(url: str) -> bool:
    p = urllib.parse.urlsplit(url or "")
    return p.scheme in ("http", "https") and public_host(p.hostname or "")


class _PublicOnly(urllib.request.BaseHandler):
    """모든 요청(리다이렉트 포함)이 공개 주소로만 가게 합니다."""
    handler_order = 100

    def _check(self, req):
        if not public_url(req.full_url):
            raise urllib.error.URLError(f"공개 인터넷 주소가 아닙니다: {urllib.parse.urlsplit(req.full_url).hostname}")
        return req

    http_request = https_request = _check


def guard_downloads() -> None:
    """이 프로세스의 urllib 다운로드(직접 추가 Agent · 첨부 다운로드)에 공개 주소 검사를 겁니다."""
    urllib.request.install_opener(urllib.request.build_opener(_PublicOnly()))


# ---------------------------------------------------------------------------
# 반영
# ---------------------------------------------------------------------------


def _target(notice_id: str) -> str:
    """사이트 공고 id → decide() 대상. 나라장터 'R..-000'은 공고번호, 나머지(직접 추가 D…, 예시 공고)는 폴더 이름."""
    head = notice_id.rsplit("-", 1)[0]
    return head if re.fullmatch(r"R\d{2}[A-Z]{2}\d{6,}", head) else notice_id


def _who(d: dict) -> str:
    by = d.get("by")
    if isinstance(by, dict):
        return "자동 규칙(주간 작성 한도)" if by.get("role") == "system" else str(by.get("name") or by.get("role") or "사이트")
    return str(by or "사이트") + " (사이트)"


def _read(db, coll: str) -> list[tuple[str, dict]]:
    return [(d.id, d.to_dict() or {}) for d in db.collection(coll).stream()]


def apply_decisions(db, con: sqlite3.Connection, dry_run: bool) -> list[str]:
    import step02_qualification as q2
    pre, done, out = fs.prefix(), {r[0]: r[1] for r in con.execute("SELECT path, applied FROM web_inputs")}, []
    for doc, d in _read(db, pre + "decisions"):
        path, value, notice = f"decisions/{doc}", d.get("value"), d.get("notice")
        stamp = f"{value}|{d.get('at', '')}"
        if not notice or done.get(path) == stamp:
            continue
        if value not in DECISIONS:   # '대기' 등: 파이프라인에 되돌릴 결정이 없음
            out.append(f"기록만: {notice} → {value}")
            if not dry_run:
                _mark(con, path, stamp, "결정 아님")
            continue
        out.append(f"결정 반영: {notice} → {value} ({_who(d)})")
        if dry_run:
            continue
        try:
            r = q2.decide(_target(notice), value, _who(d), str(d.get("reason") or ""))
            _mark(con, path, stamp, json.dumps({"rfp": bool(r.get("rfp"))}, ensure_ascii=False))
        except SystemExit as e:   # 검토표가 없는 공고 등: 다시 시도하지 않게 기록하고 사유를 남김
            out[-1] += f" — 반영 못 함: {e}"
            _mark(con, path, stamp, f"실패: {e}"[:300])
    return out


def apply_direct(db, con: sqlite3.Connection, dry_run: bool) -> list[str]:
    import step01_direct_add as dadd
    pre, out = fs.prefix(), []
    done = {r[0] for r in con.execute("SELECT path FROM web_inputs WHERE path LIKE 'direct/%'")}
    todo = [(i, d) for i, d in _read(db, pre + "direct") if f"direct/{i}" not in done and d.get("status") == "자동 분석 중"]
    todo.sort(key=lambda x: str(x[1].get("at", "")))
    if todo and not dry_run:
        guard_downloads()
    for doc, d in todo[:MAX_DIRECT_PER_RUN]:
        url, path = str(d.get("url") or "").strip(), f"direct/{doc}"
        if not public_url(url):
            out.append(f"직접 추가 거부: {url[:80]} (공개 인터넷 주소가 아님)")
            if not dry_run:
                _set(db, pre + "direct", doc, {"status": "분석 실패", "error": "공개 인터넷 주소가 아닙니다"})
                _mark(con, path, "분석 실패", "주소 거부")
            continue
        out.append(f"직접 추가: {url[:80]}")
        if dry_run:
            continue
        try:
            r = dadd.add(url)
            res = {"status": "분석 완료" if r["status"] == dadd.READY else "분석 실패", "noticeId": r["id"]}
        except SystemExit as e:   # 이미 추가한 링크 등
            res = {"status": "분석 실패", "error": str(e)[:200]}
        except Exception as e:  # noqa: BLE001  (한 요청 실패가 다른 요청을 막지 않게)
            res = {"status": "분석 실패", "error": f"{type(e).__name__}: {e}"[:200]}
        out[-1] += f" → {res['status']}" + (f" ({res.get('noticeId') or res.get('error')})")
        _set(db, pre + "direct", doc, res)
        _mark(con, path, res["status"], json.dumps(res, ensure_ascii=False))
    if len(todo) > MAX_DIRECT_PER_RUN:
        out.append(f"직접 추가 {len(todo) - MAX_DIRECT_PER_RUN}건은 다음 실행에서 처리")
    return out


def _set(db, coll: str, doc: str, data: dict) -> None:
    db.collection(coll).document(doc).set({**data, "doneAt": dt.datetime.now().isoformat(timespec="seconds")}, merge=True)


def _mark(con: sqlite3.Connection, path: str, applied: str, result: str) -> None:
    con.execute("INSERT OR REPLACE INTO web_inputs(path, applied, result, at) VALUES (?,?,?,?)",
                (path, applied, result, dt.datetime.now().isoformat(timespec="seconds")))
    con.commit()


def run(dry_run: bool = False) -> list[str]:
    db = fs._client()
    con = s01.connect()
    con.executescript(STATE_SCHEMA)
    try:
        return apply_decisions(db, con, dry_run) + apply_direct(db, con, dry_run)
    finally:
        con.close()


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="사이트 입력(참여 결정·공고 직접 추가)을 파이프라인에 반영")
    ap.add_argument("--dry-run", action="store_true", help="반영할 것만 보여 줌")
    a = ap.parse_args(argv)
    lines = run(a.dry_run)
    print(("[미리 보기] " if a.dry_run else "") + (f"사이트 입력 {len(lines)}건" if lines else "새 사이트 입력 없음"))
    for ln in lines:
        print("  - " + ln)
    return 0


if __name__ == "__main__":
    sys.exit(main())
