"""사이트(front)에서 들어온 입력을 파이프라인에 반영합니다.

사이트는 Firestore에 기록만 하고, 파이프라인(SQLite·검토표·STEP 03 ⑧)은 이 모듈이 바꿉니다.
  1. proposal_decisions — 대표·매니저의 참여/보류/불참(주간 한도 자동 불참 포함)
     → step02_qualification.decide()와 같은 일: 검토표·공고 DB 상태 기록, '참여'면 ⑧ 담당자별 요청·알림
     '대기'(대표가 자동 불참을 취소한 상태)는 결정이 아니므로 기록만 하고 넘어갑니다.
  2. proposal_direct — 공고 직접 추가 요청(링크)
     → step01_direct_add.add(): 공고문·첨부를 받아 자격 검토 → 공고 요약 → 공고 DB '대표 검토 대기'
     요청 문서의 status를 '분석 완료'·'분석 실패'로 바꾸고 공고 id를 남깁니다.
  3. proposal_work_inputs — 제안 진행 화면에서 누른 것(STEP 04~07)
     → A05~A07 초안·작업 완료(confirm)·다시 작업, 전화 질의 답변, 차별화 선택, A08 통합(→ A09 검증 → A10 자동 검수),
       A10 검수 승인·투찰 입력·제출 완료, A11 결과·회고 입력·회고 확인.
     요청 문서의 status를 '반영됨'·'실패'(사유)로 바꿉니다. 참여 결정이 반영되면 A05·A06·A07 초안을 바로 만듭니다.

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
            if value == "참여":   # 참여 확정 → 담당자별 초안(A05 커리큘럼 · A06 증빙·서류 · A07 본문·질의)을 동시에
                out[-1] += " · 초안: " + ", ".join(draft_parts(notice))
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


# ---------------------------------------------------------------------------
# 제안 진행(STEP 04~07)
# ---------------------------------------------------------------------------

WORK_ACTIONS = ("draft", "reopen", "complete", "choose", "answer", "integrate", "recheck", "approve", "mark", "result", "retro", "retro_confirm")
DECIDERS = ("ceo", "biz", "all")          # IA 권한: 통합 실행 · 검수 승인은 대표 · 사업운영팀 매니저
PART_ROLE = {"04-1": ("edu", "all"), "04-2": ("admin", "all"), "04-3": ("biz", "all")}   # 담당자 작업 완료 표시는 그 담당자만
RESULT_MAP = {"수주": "낙찰", "협상 결렬": "탈락", "수주 실패": "탈락", "유찰": "유찰", "낙찰": "낙찰", "탈락": "탈락"}   # 공고 취소는 기록만


def _work_target(notice: str) -> str:
    import step04_common as c
    return c.Notice(_target(notice)).id


def draft_parts(notice: str, parts=("04-1", "04-2", "04-3")) -> list[str]:
    """A05 · A06 · A07 초안. 실패한 Agent가 있어도 나머지는 만듭니다."""
    import step04_curriculum as a05
    import step04_evidence_docs as a06
    import step04_proposal_writer as a07
    fn = {"04-1": a05.draft, "04-2": a06.draft, "04-3": a07.draft}
    out = []
    for p in parts:
        try:
            fn[p](_target(notice))
            out.append(f"{p} 초안")
        except (SystemExit, Exception) as e:  # noqa: BLE001
            out.append(f"{p} 실패({str(e)[:60]})")
    return out


def _md_file(name: str, text: str) -> Path:
    import tempfile
    d = Path(tempfile.mkdtemp(prefix="work_input_"))
    p = d / name
    p.write_text(text, encoding="utf-8")
    return p


def work_action(notice: str, action: str, by: str, role: str, payload: dict) -> str:
    """요청 하나를 Agent 명령으로. 반영 결과 한 줄을 돌려주고, 못 하면 SystemExit."""
    import step04_common as c
    nid = _work_target(notice)
    part = str(payload.get("part") or "")
    if action == "draft":
        return ", ".join(draft_parts(notice, [part] if part in PART_ROLE else ("04-1", "04-2", "04-3")))
    if action in ("reopen", "complete"):
        if part not in PART_ROLE:
            raise SystemExit(f"part 는 {', '.join(PART_ROLE)} 중 하나")
        if role not in PART_ROLE[part]:
            raise SystemExit(f"{part} 작업은 그 담당자만 바꿀 수 있습니다")
        if action == "reopen":
            c.Notice(nid).set_status(part, "작성 중", by=by, reopened=True)
            return f"{part} 다시 작업"
        if part == "04-1":
            import step04_curriculum as a05
            files = []
            rows = payload.get("rows") or []
            if rows:   # 화면에서 고친 차시표를 확정 파일로 남김
                L = ["# 커리큘럼(사이트에서 편집)", "", "| 회차 | 주제 | 내용 | 시간 |", "|---|---|---|---|"]
                L += [f"| {r.get('n', '')} | {str(r.get('topic', ''))[:80]} | {str(r.get('content', ''))[:200]} | {r.get('hours', '')} |" for r in rows[:60]]
                files.append(_md_file("커리큘럼_사이트편집.md", "\n".join(L) + "\n"))
            names = [str(x)[:20] for x in (payload.get("instructors") or [])][:10]
            a05.confirm(nid, by, names or None, files)
        elif part == "04-2":
            import step04_evidence_docs as a06
            a06.confirm(nid, by)
        else:
            import step04_proposal_writer as a07
            secs = payload.get("sections") or []
            files = []
            if secs:   # 목차별 본문 → 본문 파일(통합 Agent가 발주처 목차 순서로 합침)
                body = "\n\n".join(f"{'#' * (2 if int(s.get('level') or 1) <= 1 else 3)} {str(s.get('title', ''))[:80]}\n\n{str(s.get('body', ''))[:6000]}"
                                     for s in secs[:60] if str(s.get("body", "")).strip())
                if body:
                    files.append(_md_file("제안서본문_사이트.md", body + "\n"))
            a07.confirm(nid, by, files)
        return f"{part} 작업 완료"
    if action == "choose":
        import step04_proposal_writer as a07
        a07.choose(nid, str(payload.get("did") or ""), by)
        return f"차별화 {payload.get('did')} 선택"
    if action == "answer":
        import step04_proposal_writer as a07
        r = a07.answer(nid, str(payload.get("qid") or ""), str(payload.get("text") or "")[:2000], by,
                       who=str(payload.get("who") or "")[:40], call_at=str(payload.get("call_at") or "")[:20])
        return f"{payload.get('qid')} 답변 기록 → {', '.join(r.get('routed') or []) or '추가 업무 없음'}"
    if action in ("integrate", "approve") and role not in DECIDERS:
        raise SystemExit("통합 실행 · 검수 승인은 대표 · 사업운영팀 매니저만")
    if action == "integrate":
        import step04_integrator as a08
        R = a08.run(nid, by)
        return f"통합 v{R.get('version')} (못 채운 DB 태그 {len(R.get('db_missing') or [])}개) → 숫자 검증 · 제출 검수"
    if action == "recheck":
        import step06_submission_check as a10
        R = a10.check(nid)
        return f"제출 검수 v{R.get('check_version', '')}"
    if action == "approve":
        import step06_submission_check as a10
        st = a10.approve(nid, by, str(payload.get("accept_risk") or "")[:300])
        return st.get("status", "검수 완료")
    if action == "mark":
        import step06_submission_check as a10
        what = payload.get("what")
        if what == "submitted" and role not in DECIDERS:
            raise SystemExit("제출 완료는 사업운영팀 매니저 · 대표만")
        st = a10.mark(nid, str(what or ""), by)
        return st.get("status", "") or f"{what} 체크"
    if action == "result":
        import step07_retrospective as a11
        res = RESULT_MAP.get(str(payload.get("result") or ""))
        if not res:
            return f"{payload.get('result')} — 기록만(회고 Agent 결과 아님)"
        amt = payload.get("amount")
        a11.set_result(nid, res, by, winner=str(payload.get("winner") or "")[:60], amount=int(amt) if str(amt or "").isdigit() else None)
        return f"결과 {res}"
    if action == "retro":
        import step07_retrospective as a11
        form = str(payload.get("form") or "")[:20000]
        R = a11.submit_input(nid, _md_file("회고입력.md", form), by)
        return f"회고 입력 v{R.get('input_version')}"
    if action == "retro_confirm":
        import step07_retrospective as a11
        a11.confirm(nid, by)
        return "회고 완료"
    raise SystemExit(f"알 수 없는 요청: {action}")


def apply_work(db, con: sqlite3.Connection, dry_run: bool) -> list[str]:
    pre, out = fs.prefix(), []
    done = {r[0] for r in con.execute("SELECT path FROM web_inputs WHERE path LIKE 'work_inputs/%'")}
    todo = [(i, d) for i, d in _read(db, pre + "work_inputs") if f"work_inputs/{i}" not in done and d.get("status") == "요청"]
    todo.sort(key=lambda x: str(x[1].get("at", "")))   # 누른 순서대로(초안 → 완료 → 통합 …)
    for doc, d in todo:
        path, action, notice = f"work_inputs/{doc}", str(d.get("action") or ""), str(d.get("notice") or "")
        by = d.get("by") if isinstance(d.get("by"), dict) else {}
        name, role = str(by.get("name") or "사이트")[:40], str(by.get("role") or "")
        out.append(f"제안 진행: {notice} {action} ({name})")
        if dry_run:
            continue
        try:
            if action not in WORK_ACTIONS or not notice:
                raise SystemExit("요청 형식이 맞지 않습니다")
            msg, res = work_action(notice, action, name, role, d.get("payload") or {}), "반영됨"
        except SystemExit as e:
            msg, res = str(e)[:300], "실패"
        except Exception as e:  # noqa: BLE001  (한 요청 실패가 다른 요청을 막지 않게)
            msg, res = f"{type(e).__name__}: {e}"[:300], "실패"
        out[-1] += f" → {res}: {msg}"
        _set(db, pre + "work_inputs", doc, {"status": res, "result": msg})
        _mark(con, path, res, msg)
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
        return apply_decisions(db, con, dry_run) + apply_direct(db, con, dry_run) + apply_work(db, con, dry_run)
    finally:
        con.close()


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="사이트 입력(참여 결정·공고 직접 추가·제안 진행)을 파이프라인에 반영")
    ap.add_argument("--dry-run", action="store_true", help="반영할 것만 보여 줌")
    a = ap.parse_args(argv)
    lines = run(a.dry_run)
    print(("[미리 보기] " if a.dry_run else "") + (f"사이트 입력 {len(lines)}건" if lines else "새 사이트 입력 없음"))
    for ln in lines:
        print("  - " + ln)
    return 0


if __name__ == "__main__":
    sys.exit(main())
