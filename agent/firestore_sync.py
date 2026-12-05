"""Firestore 동기화: STEP 01~03 결과를 Firebase Firestore에 올립니다.

파이프라인(STEP 01 수집 → STEP 02 변환·자격 검토 → STEP 03 RFP 추출)은 지금처럼 서버의 SQLite(data/proposal.db)와
data/output/ 파일에서 일합니다. 이 모듈은 실행이 끝난 뒤 그 결과를 읽어 Firestore에 '바뀐 것만' 씁니다.
  - SQLite는 Agent의 작업용 저장소(중복 판정·변경 이력·재공고 그룹 계산)로 그대로 둡니다.
  - Firestore는 프론트(시연 사이트·대시보드)가 읽는 저장소입니다.
  - 문서마다 내용 해시를 SQLite의 firestore_sync 표에 남겨, 바뀌지 않은 문서는 다시 쓰지 않습니다(쓰기 비용 절약).
  - 원칙 7(지우지 않고 상태로 남김)에 따라 Firestore 문서를 지우지 않습니다.

Firestore 구조 (최상위 컬렉션에는 접두어 FIRESTORE_PREFIX, 기본 'proposal_'이 붙습니다)
    정합성 확인 앱과 같은 (default) DB를 쓰므로 그 앱의 facts·logs와 섞이지 않게 이름을 나눕니다.
    아래 이름은 접두어를 뺀 것입니다. 실제로는 proposal_notices, proposal_runs, … 입니다.
    notices/{공고번호}                       공고(notices 표 한 행, raw는 맵으로)
    notices/{공고번호}/history/{id}          변경 이력(notice_history)
    notices/{공고번호}/attachments/{id}      첨부(attachments)
    runs/{id}                                수집 실행 기록
    qualifications/{공고번호-차수}           STEP 02 자격 검토(step02_자격검토.json)
    rfp_analyses/{공고번호-차수}             STEP 03 RFP 분석(step03_RFP분석.json)
    notifications/{해시}                     알림함(notify/outbox.jsonl)
    site/summary                             사이트 목록(site_export의 list·personas)
    site/company                             사이트 '회사 정보' 탭(company_export: 위키 핵심 값·충돌·작업 기록)
    site/retro_kb                            공고를 넘어 쌓이는 회고 DB(work_export: data/step07/회고DB.json)
    work/{공고}                              제안 진행(STEP 04~07) 공고별 작업 상태(work_export)
    site_details/{공고번호-차수}             사이트 공고별 요약·담당자 할 일·질의
    meta/sync                                마지막 동기화 시각·건수

Storage (Firestore와 같은 프로젝트의 기본 버킷, FIREBASE_STORAGE_BUCKET으로 바꿈)
    work/{공고}/A07_목차별초안.hwpx · 통합제안서_v{n}.hwpx   서버가 만든 한글 파일(사이트의 내려받기). 바뀐 파일만 올림
    finals/{프로젝트}/…                      대표·매니저가 사이트에서 올린 최종 제안서(사이트가 씀, finals_corpus.py가 받아 감)

    1MB를 넘는 문서는 본문을 JSON 문자열로 나눠 {문서}/chunks/{0,1,…}에 넣고, 본 문서에는 _chunked(조각 수)만 둡니다.
    Firestore는 '배열 안의 배열'을 못 넣으므로, 안쪽 배열은 {"values": [...]} 맵으로 감쌉니다.

인증
    .env(또는 환경변수)에 FIREBASE_CREDENTIALS=서비스 계정 키 JSON 경로, 필요하면 FIREBASE_PROJECT_ID.
    FIRESTORE_DATABASE(기본 '(default)'), FIRESTORE_PREFIX(기본 'proposal_')로 저장 위치를 바꿀 수 있습니다.
    키 JSON은 저장소 밖(예: /etc/proposal-agent/firebase.json)에 두고 커밋하지 않습니다.

사용법
    python agent/firestore_sync.py              # 바뀐 문서만 올림
    python agent/firestore_sync.py --full       # 해시를 무시하고 전부 다시 올림(Firestore를 비웠거나 프로젝트를 바꿨을 때)
    python agent/firestore_sync.py --dry-run    # Firestore에 쓰지 않고 올릴 문서 수만 확인
    python agent/firestore_sync.py --no-site    # site/·site_details/ 생성 생략
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402

PROJECT = s01.PROJECT
OUTPUT_DIR = s01.OUTPUT_DIR
OUTBOX = s01.OUTBOX

MAX_DOC_BYTES = 900_000     # Firestore 문서 한도 1MiB보다 여유 있게
CHUNK_CHARS = 250_000       # 조각 하나의 JSON 문자 수(한글 3바이트 기준 1MB 미만)
BATCH_SIZE = 400            # Firestore 일괄 쓰기 한도 500

DEFAULT_PREFIX = "proposal_"


def prefix() -> str:
    """최상위 컬렉션 접두어(FIRESTORE_PREFIX). 빈 값으로 두려면 환경변수에 FIRESTORE_PREFIX=- 를 줍니다."""
    v = os.environ.get("FIRESTORE_PREFIX") or s01._read_env_file().get("FIRESTORE_PREFIX") or DEFAULT_PREFIX
    return "" if v == "-" else v


def with_prefix(path: str, pre: str | None = None) -> str:
    """'notices/R1/history/3' → 'proposal_notices/R1/history/3' (하위 컬렉션 이름은 그대로)."""
    return (prefix() if pre is None else pre) + path


STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS firestore_sync (
    path TEXT PRIMARY KEY, hash TEXT, synced_at TEXT
);
"""


# ---------------------------------------------------------------------------
# Firestore에 넣을 수 있는 값으로 바꾸기
# ---------------------------------------------------------------------------


def to_fs(v, _in_list: bool = False):
    """JSON 값을 Firestore 규칙에 맞춥니다: 배열 안 배열 → {"values": [...]}, 빈 키·예약 키 정리, NaN → None."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            k = str(k)
            if not k:
                k = "_"
            elif re.fullmatch(r"__.*__", k):  # Firestore 예약 필드 이름
                k = k.strip("_") or "_"
            out[k] = to_fs(x)
        return out
    if isinstance(v, (list, tuple)):
        items = [to_fs(x, _in_list=True) for x in v]
        return {"values": items} if _in_list else items
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, int) and not isinstance(v, bool) and not -(2**63) <= v < 2**63:
        return str(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, bytes):
        return None
    return str(v)  # Path, date 등


def doc_id(s: str) -> str:
    """Firestore 문서 ID: '/' 금지, '.'·'..'·__x__ 금지, 1500바이트 이하."""
    s = str(s).replace("/", "_").strip() or "_"
    if s in (".", "..") or re.fullmatch(r"__.*__", s):
        s = f"_{s}_"
    return s.encode("utf-8")[:1500].decode("utf-8", "ignore")


VOLATILE = ("generated_at",)   # 실행할 때마다 바뀌는 '만든 시각' — 내용이 같으면 다시 올리지 않게 비교에서 뺌
_VOLATILE_RE = re.compile(r'"(?:' + "|".join(VOLATILE) + r')": "[^"]*"')


def _stable(v):
    if isinstance(v, dict):
        return {k: _stable(x) for k, x in v.items() if k not in VOLATILE}
    if isinstance(v, list):
        return [_stable(x) for x in v]
    if isinstance(v, str) and '"generated_at"' in v:   # 1MB를 넘어 JSON 문자열로 나눈 조각(chunks/n.json)
        return _VOLATILE_RE.sub("", v)
    return v


def content_hash(data) -> str:
    """바뀐 문서만 올리기 위한 지문. 만든 시각(generated_at)은 빼고 셈 → Firestore의 generated_at 은 '마지막으로 내용이 바뀐 시각'."""
    return hashlib.sha256(json.dumps(_stable(data), ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def split_big(path: str, data: dict) -> list[tuple[str, dict]]:
    """1MB를 넘는 문서는 JSON 문자열 조각으로 나눕니다. 결과: [(경로, 문서), …] — 첫 항목이 본 문서."""
    body = json.dumps(data, ensure_ascii=False, default=str)
    if len(body.encode("utf-8")) <= MAX_DOC_BYTES:
        return [(path, data)]
    parts = [body[i:i + CHUNK_CHARS] for i in range(0, len(body), CHUNK_CHARS)]
    head = {k: data[k] for k in ("id", "name", "generated_at", "recommendation", "notice_folder") if k in data}
    head["_chunked"] = len(parts)
    head["_note"] = "문서가 1MB를 넘어 chunks/ 하위 문서에 JSON 문자열로 나눠 저장했습니다. 0번부터 이어 붙여 JSON.parse 하세요."
    return [(path, head)] + [(f"{path}/chunks/{i}", {"i": i, "json": p}) for i, p in enumerate(parts)]


# ---------------------------------------------------------------------------
# SQLite·파일 → Firestore 문서
# ---------------------------------------------------------------------------


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def notice_doc(row: dict) -> dict:
    d = dict(row)
    try:
        d["raw"] = json.loads(d.get("raw") or "{}")
    except json.JSONDecodeError:
        pass
    d["manual_excluded"] = bool(d.get("manual_excluded"))
    d["nid"] = f"{d.get('bid_no')}-{d.get('bid_ord')}"
    return d


def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"  ⚠ 읽기 실패 {p.relative_to(PROJECT).as_posix()}: {e}")
        return None


def iter_db_docs(con: sqlite3.Connection) -> Iterator[tuple[str, dict]]:
    con.row_factory = sqlite3.Row
    for r in con.execute("SELECT * FROM notices"):
        yield f"notices/{doc_id(r['bid_no'])}", notice_doc(dict(r))
    for r in con.execute("SELECT * FROM notice_history"):
        yield f"notices/{doc_id(r['bid_no'])}/history/{r['id']}", dict(r)
    if _table_exists(con, "attachments"):
        for r in con.execute("SELECT * FROM attachments"):
            yield f"notices/{doc_id(r['bid_no'])}/attachments/{r['id']}", dict(r)
    for r in con.execute("SELECT * FROM runs"):
        yield f"runs/{r['id']}", dict(r)


def iter_output_docs(output_dir: Path = OUTPUT_DIR) -> Iterator[tuple[str, dict]]:
    if not output_dir.exists():
        return
    for folder in sorted(p for p in output_dir.iterdir() if p.is_dir()):
        for fname, coll in (("step02_자격검토.json", "qualifications"), ("step03_RFP분석.json", "rfp_analyses")):
            f = folder / fname
            if f.exists():
                data = _read_json(f)
                if isinstance(data, dict):
                    yield f"{coll}/{doc_id(folder.name)}", data | {"id": folder.name}


def iter_outbox_docs(outbox: Path = OUTBOX) -> Iterator[tuple[str, dict]]:
    if not outbox.exists():
        return
    for line in outbox.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = ev.get("dedupe") or f"{ev.get('at')}|{ev.get('type')}|{ev.get('to')}|{ev.get('message')}"
        yield f"notifications/{hashlib.sha1(key.encode('utf-8')).hexdigest()[:20]}", ev | {"read": False}


def iter_site_docs() -> Iterator[tuple[str, dict]]:
    """site_export로 사이트 데이터를 만들고 목록·공고별 요약으로 나눠 올립니다."""
    import site_export  # 같은 agent/ 폴더
    try:
        p = site_export.export()
    except Exception as e:  # 사이트 데이터 실패가 공고 동기화를 막지 않게
        print(f"  ⚠ 사이트 데이터 생성 실패: {e}")
        return
    data = json.loads(p.read_text(encoding="utf-8"))
    notices = json.loads(site_export.NOTICES.read_text(encoding="utf-8"))   # 공고 표(불러온 공고 전부)
    yield "site/summary", {"generated_at": data["generated_at"], "personas": data["personas"], "list": notices["list"]}
    for nid, d in data["details"].items():
        yield f"site_details/{doc_id(nid)}", d
    import wiki_export  # 자료 DB의 위키 계층 보기(트리 + 페이지 본문)
    try:
        yield from wiki_export.iter_docs()
    except (Exception, SystemExit) as e:  # 위키가 없어도 공고 동기화는 계속
        print(f"  ⚠ 위키 계층 생성 실패: {e}")
    import work_export  # 제안 진행(STEP 04~07) 공고별 작업 상태
    try:
        yield from work_export.iter_docs()
    except (Exception, SystemExit) as e:  # 작업 문서가 실패해도 공고 동기화는 계속
        print(f"  ⚠ 제안 진행 작업 문서 생성 실패: {e}")
    import company_export  # 회사 정보 탭(위키 핵심 값)
    try:
        yield "site/company", company_export.build()
    except (Exception, SystemExit) as e:  # 위키가 없어도 공고 동기화는 계속
        print(f"  ⚠ 회사 정보 생성 실패: {e}")


# ---------------------------------------------------------------------------
# 동기화
# ---------------------------------------------------------------------------


def database_id() -> str:
    """올릴 Firestore DB 이름(FIRESTORE_DATABASE, 기본 '(default)')."""
    return os.environ.get("FIRESTORE_DATABASE") or s01._read_env_file().get("FIRESTORE_DATABASE") or "(default)"


def _client(database: str | None = None):
    """firebase-admin으로 Firestore 클라이언트를 만듭니다(서버에만 설치하면 되도록 여기서 불러옴).
    인증: FIREBASE_CREDENTIALS(서비스 계정 키) 또는 ADC(gcloud auth application-default login)."""
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore
    except ImportError:
        raise SystemExit("firebase-admin이 없습니다: pip install -r requirements.txt")
    env = s01._read_env_file()
    cred_path = os.environ.get("FIREBASE_CREDENTIALS") or env.get("FIREBASE_CREDENTIALS", "")
    project = os.environ.get("FIREBASE_PROJECT_ID") or env.get("FIREBASE_PROJECT_ID") or None
    if not firebase_admin._apps:
        if cred_path:
            if not Path(cred_path).exists():
                raise SystemExit(f"FIREBASE_CREDENTIALS 파일이 없습니다: {cred_path}")
            cred = credentials.Certificate(cred_path)
        else:  # GOOGLE_APPLICATION_CREDENTIALS 또는 GCP 서버의 기본 계정
            cred = credentials.ApplicationDefault()
        firebase_admin.initialize_app(cred, {"projectId": project} if project else None)
    return firestore.client(database_id=database or database_id())


def collect_docs(con: sqlite3.Connection, site: bool = True) -> list[tuple[str, dict]]:
    docs = [*iter_db_docs(con), *iter_output_docs(), *iter_outbox_docs()]
    if site:
        docs += list(iter_site_docs())
    pre = prefix()
    out = []
    for path, data in docs:
        out += split_big(with_prefix(path, pre), to_fs(data))
    return out


def work_files(output_dir: Path = OUTPUT_DIR) -> Iterator[tuple[str, Path]]:
    """사이트에서 내려받을 한글 파일: 공고별 A07 목차별 초안 · 가장 최근 통합본 → Storage work/{공고}/{파일}."""
    ver = lambda p: int(re.search(r"_v(\d+)", p.stem).group(1)) if re.search(r"_v(\d+)", p.stem) else 0  # noqa: E731
    for ws in sorted(output_dir.glob("*/step04")):
        nid = ws.parent.name
        cand = [ws / "04-3_제안서본문" / "A07_목차별초안.hwpx"] + sorted((ws / "04-4_통합").glob("통합제안서_v*.hwpx"), key=ver)[-1:]
        for p in cand:
            if p.exists():
                yield f"work/{nid}/{p.name}", p


def _bucket():
    import firebase_admin
    from firebase_admin import storage
    _client()   # 앱 초기화
    name = os.environ.get("FIREBASE_STORAGE_BUCKET") or f"{firebase_admin.get_app().project_id}.firebasestorage.app"
    return storage.bucket(name)


def sync_files(con: sqlite3.Connection, full: bool = False, dry_run: bool = False, bucket=None) -> dict:
    """work_files 중 바뀐 것만 Storage에 올림. 해시는 firestore_sync 표에 'storage:경로'로 남김."""
    con.executescript(STATE_SCHEMA)
    known = {} if full else {r[0]: r[1] for r in con.execute("SELECT path, hash FROM firestore_sync WHERE path LIKE 'storage:%'")}
    todo = []
    for path, p in work_files():
        h = hashlib.sha256(p.read_bytes()).hexdigest()[:32]
        if known.get("storage:" + path) != h:
            todo.append((path, p, h))
    st = {"files_changed": len(todo), "files_written": 0}
    if dry_run or not todo:
        return st
    try:
        bucket = bucket or _bucket()
        for path, p, h in todo:
            bucket.blob(path).upload_from_filename(str(p), content_type="application/hwp+zip")
            now = dt.datetime.now().isoformat(timespec="seconds")
            con.execute("INSERT INTO firestore_sync(path, hash, synced_at) VALUES (?,?,?) "
                        "ON CONFLICT(path) DO UPDATE SET hash=excluded.hash, synced_at=excluded.synced_at", ("storage:" + path, h, now))
            con.commit()
            st["files_written"] += 1
    except Exception as e:  # noqa: BLE001  (Storage를 아직 켜지 않았어도 문서 동기화는 끝냄)
        st["files_error"] = f"{type(e).__name__}: {e}"[:200]
    return st


def plan(con: sqlite3.Connection, docs: list[tuple[str, dict]], full: bool = False) -> list[tuple[str, dict, str]]:
    """바뀐 문서만 고릅니다. 결과: [(경로, 문서, 해시), …]"""
    con.executescript(STATE_SCHEMA)
    known = {} if full else {r[0]: r[1] for r in con.execute("SELECT path, hash FROM firestore_sync")}
    todo = []
    for path, data in docs:
        h = content_hash(data)
        if known.get(path) != h:
            todo.append((path, data, h))
    return todo


def sync(full: bool = False, dry_run: bool = False, site: bool = True, con: sqlite3.Connection | None = None) -> dict:
    own = con is None
    con = con or s01.connect()
    started = dt.datetime.now().isoformat(timespec="seconds")
    docs = collect_docs(con, site=site)
    todo = plan(con, docs, full=full)
    by_coll: dict[str, int] = {}
    for path, _, _ in todo:
        by_coll[path.split("/")[0]] = by_coll.get(path.split("/")[0], 0) + 1
    stats = {"started_at": started, "total": len(docs), "changed": len(todo), "by_collection": by_coll, "written": 0}
    stats |= sync_files(con, full=full, dry_run=dry_run) if site else {}
    if dry_run or not todo:
        if own:
            con.close()
        return stats

    db = _client()
    for i in range(0, len(todo), BATCH_SIZE):
        chunk = todo[i:i + BATCH_SIZE]
        batch = db.batch()
        now = dt.datetime.now().isoformat(timespec="seconds")
        for path, data, _ in chunk:
            batch.set(db.document(path), data | {"_synced_at": now})
        batch.commit()  # 실패하면 예외 → 해시를 남기지 않으므로 다음 실행에서 다시 올림
        con.executemany("INSERT INTO firestore_sync(path, hash, synced_at) VALUES (?,?,?) "
                        "ON CONFLICT(path) DO UPDATE SET hash=excluded.hash, synced_at=excluded.synced_at",
                        [(p, h, now) for p, _, h in chunk])
        con.commit()
        stats["written"] += len(chunk)
    stats["finished_at"] = dt.datetime.now().isoformat(timespec="seconds")
    db.document(with_prefix("meta/sync")).set(to_fs(stats))
    if own:
        con.close()
    return stats


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="STEP 01~03 결과를 Firestore에 올립니다(바뀐 문서만)")
    ap.add_argument("--full", action="store_true", help="해시를 무시하고 전부 다시 올림")
    ap.add_argument("--dry-run", action="store_true", help="쓰지 않고 올릴 문서 수만 확인")
    ap.add_argument("--no-site", action="store_true", help="site/·site_details/ 생성 생략")
    args = ap.parse_args(argv)
    st = sync(full=args.full, dry_run=args.dry_run, site=not args.no_site)
    detail = ", ".join(f"{k} {v}" for k, v in sorted(st["by_collection"].items())) or "없음"
    verb = "올릴 예정" if args.dry_run else "올림"
    print(f"Firestore 동기화: 전체 {st['total']}건 중 바뀐 {st['changed']}건 {verb} ({detail})")
    if st.get("files_changed"):
        print(f"Storage 한글 파일: 바뀐 {st['files_changed']}개 " + (verb if args.dry_run else f"중 {st['files_written']}개 올림")
              + (f" — 실패: {st['files_error']}" if st.get("files_error") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
