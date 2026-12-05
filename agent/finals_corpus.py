"""최종 제안서 모음 — AI 초안(A07)이 참고하는 지난 최종본, 한글 서식(hwpx_writer)의 후보.

들어오는 곳
  1. 웹앱 '최종 제출 문서'에서 대표 · 매니저가 올린 파일
     사이트가 Firebase Storage `finals/{프로젝트}/...`에 올리고, Firestore `proposal_final_docs`에 기록합니다.
     두 곳 모두 규칙에서 대표 · 매니저(Google 로그인 + 허용 메일)만 읽고 쓸 수 있습니다(front/rules/ 참고).
     `sync`가 Admin SDK로 아직 받지 않은 파일을 받아 A02(step02_doc_converter)로 텍스트로 바꿉니다.
  2. data/02_지난제안서/ 의 지난 최종 제안서(처음부터 있던 자료)

보관
  data/finals/files/<프로젝트>/<파일>   원본(서식 후보)
  data/finals/text/<id>.md              텍스트(휴대전화 번호는 가림)
  data/finals/index.json                목록(제목 · 출처 · 종류 · 올린 사람 · 시각)
  이 모음은 서버에만 둡니다. firestore_sync · work_export는 읽지 않으므로 사이트(익명 로그인)로 다시 나가지 않습니다.
  Firestore 문서에는 서버가 받았는지(server.status · chars)만 덧붙입니다.

사용법
    python agent/finals_corpus.py sync [--dry-run]     # 웹앱에서 올린 최종본 받기 · 변환
    python agent/finals_corpus.py list                  # 모음 목록
    python agent/finals_corpus.py search "AI 역량강화 교육 운영"
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step02_doc_converter as conv  # noqa: E402

FINALS_DIR = conv.DATA_DIR / "finals"
FILES_DIR = FINALS_DIR / "files"
TEXT_DIR = FINALS_DIR / "text"
INDEX = FINALS_DIR / "index.json"
PAST_DIR = conv.DATA_DIR / "02_지난제안서"
COLL = "final_docs"                                   # Firestore: proposal_final_docs (접두어는 firestore_sync.prefix)
STORAGE_PREFIX = "finals/"
ALLOWED = {".hwpx", ".hwp", ".pdf", ".docx"}          # 텍스트로 바꿀 수 있는 형식(그 밖은 보관만)
MAX_BYTES = 50 * 1024 * 1024
KINDS = {"tech": "기술 제안서", "price": "가격 제안서", "pres": "발표 자료", "etc": "기타"}
MOBILE = re.compile(r"01[016789][-. ]?\d{3,4}[-. ]?\d{4}")


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _safe(s: str, fallback: str = "file") -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(s)).strip(" .")
    return s[:120] or fallback


def load_index() -> dict:
    if INDEX.exists():
        return json.loads(INDEX.read_text(encoding="utf-8"))
    return {"items": {}}


def save_index(ix: dict) -> None:
    FINALS_DIR.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(ix, ensure_ascii=False, indent=1), encoding="utf-8")


def _to_text(src: Path, doc_id: str) -> tuple[Path | None, int, str]:
    if src.suffix.lower() not in ALLOWED:
        return None, 0, "텍스트로 바꾸지 않는 형식(보관만)"
    body, meta = conv.convert_file(src)
    if not body.strip():
        return None, 0, "; ".join(meta.get("warnings") or ["변환 실패"])[:200]
    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    out = TEXT_DIR / f"{doc_id}.md"
    out.write_text(MOBILE.sub("[연락처 가림]", body), encoding="utf-8")
    return out, len(body), meta.get("quality", "")


# ---------------------------------------------------------------------------
# 1) 웹앱에서 올린 최종본 받기
# ---------------------------------------------------------------------------

def sync(db=None, bucket=None, dry_run: bool = False) -> list[str]:
    import firestore_sync as fs
    db = db or fs._client()
    bucket = bucket or fs._bucket()
    ix, out = load_index(), []
    for snap in db.collection(fs.prefix() + COLL).stream():
        d, did = snap.to_dict() or {}, snap.id
        path, name = str(d.get("path") or ""), _safe(d.get("name") or "")
        if did in ix["items"] and ix["items"][did].get("path") == path:
            continue
        if not path.startswith(STORAGE_PREFIX) or ".." in path:
            out.append(f"{did}: 저장 위치가 맞지 않아 건너뜀({path[:60]})")
            continue
        out.append(f"{did}: {d.get('project', '')} {KINDS.get(d.get('kind'), d.get('kind', ''))} {name}")
        if dry_run:
            continue
        try:
            blob = bucket.blob(path)
            blob.reload()
            if (blob.size or 0) > MAX_BYTES:
                raise ValueError(f"파일이 너무 큽니다({(blob.size or 0) // 1048576}MB)")
            dest = FILES_DIR / _safe(d.get("project") or "기타") / f"{did[:8]}_{name}"
            dest.parent.mkdir(parents=True, exist_ok=True)
            blob.download_to_filename(str(dest))
            text, chars, quality = _to_text(dest, did)
            ix["items"][did] = {"id": did, "source": "웹앱", "path": path, "project": d.get("project", ""), "notice": d.get("notice", ""),
                                "kind": d.get("kind", "etc"), "title": d.get("title") or d.get("project_name") or name, "name": name,
                                "ver": d.get("ver", ""), "by": (d.get("by") or {}).get("name", "") if isinstance(d.get("by"), dict) else str(d.get("by", "")),
                                "at": d.get("at", ""), "file": conv._rel(dest), "text": conv._rel(text) if text else "", "chars": chars, "quality": quality,
                                "synced_at": _now()}
            snap.reference.set({"server": {"status": "받음" if text else "보관만", "chars": chars, "at": _now()}}, merge=True)
            out[-1] += f" → 받음({chars:,}자)" if text else f" → 보관만({quality})"
        except Exception as e:  # noqa: BLE001  (한 파일 실패가 나머지를 막지 않게)
            snap.reference.set({"server": {"status": "실패", "error": f"{type(e).__name__}: {e}"[:200], "at": _now()}}, merge=True)
            out[-1] += f" → 실패: {type(e).__name__}: {e}"[:200]
    if not dry_run:
        save_index(ix)
    return out


# ---------------------------------------------------------------------------
# 2) 처음부터 있던 지난 최종본(data/02_지난제안서)
# ---------------------------------------------------------------------------

def local_items() -> list[dict]:
    ix, changed, items = load_index(), False, []
    if not PAST_DIR.is_dir():
        return []
    for p in sorted(PAST_DIR.iterdir()):
        if not p.is_file() or p.suffix.lower() not in ALLOWED:
            continue
        did = "local_" + re.sub(r"\W+", "_", p.stem)[:60]
        it = ix["items"].get(did)
        if not it or it.get("mtime") != int(p.stat().st_mtime) or not (conv.PROJECT / it.get("text", "_")).exists():
            text, chars, quality = _to_text(p, did)
            it = {"id": did, "source": "지난제안서", "path": "", "project": "", "notice": "", "kind": "tech",
                  "title": re.sub(r"_?(최종|수정\d*)", "", p.stem).strip("_ "), "name": p.name, "ver": "", "by": "", "at": "",
                  "file": conv._rel(p), "text": conv._rel(text) if text else "", "chars": chars, "quality": quality,
                  "mtime": int(p.stat().st_mtime), "synced_at": _now()}
            ix["items"][did], changed = it, True
        items.append(it)
    if changed:
        save_index(ix)
    return items


def corpus() -> list[dict]:
    """텍스트가 있는 최종본 전부(웹앱 + 지난제안서). 기술 제안서를 앞에."""
    local_items()
    items = [x for x in load_index()["items"].values() if x.get("text") and (conv.PROJECT / x["text"]).exists()]
    return sorted(items, key=lambda x: (x.get("kind") != "tech", str(x.get("at") or x.get("synced_at"))), reverse=False)


# ---------------------------------------------------------------------------
# 3) 찾기 · 발췌(AI 초안 참고용)
# ---------------------------------------------------------------------------

_STOP = set("및 등 의 를 을 에 는 은 이 가 과 와 로 으로 위한 대한 관련 사업 용역 운영 제안 제안서 과정".split())


def words(text: str) -> set[str]:
    ws = set(re.findall(r"[가-힣A-Za-z0-9]{2,}", text or ""))
    return {w for w in ws if w not in _STOP}


def read_text(item: dict) -> str:
    return (conv.PROJECT / item["text"]).read_text(encoding="utf-8")


def search(query: str, k: int = 2) -> list[dict]:
    """공고 이름 · 목차와 단어가 많이 겹치는 최종본 k개(기술 제안서만)."""
    q = words(query)
    scored = []
    for it in corpus():
        if it.get("kind") not in ("tech", "", None):
            continue
        head = read_text(it)[:6000]
        s = len(q & words(it["title"] + " " + head))
        scored.append((s, it))
    scored.sort(key=lambda x: -x[0])
    return [dict(it, score=s) for s, it in scored[:k]]


def sections(md: str) -> list[tuple[str, str]]:
    """마크다운을 (제목, 내용) 묶음으로. 제목이 없으면 문단 덩어리 하나."""
    out, title, buf = [], "", []
    for ln in md.splitlines():
        m = re.match(r"^#{1,4}\s+(.+)$", ln) or re.match(r"^\s*([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]\.|\d{1,2}\.?\s)\s*(.{2,40})$", ln)
        if m and len(ln) < 60:
            if buf:
                out.append((title, "\n".join(buf).strip()))
            title, buf = ln.strip("# ").strip(), []
        else:
            buf.append(ln)
    if buf:
        out.append((title, "\n".join(buf).strip()))
    return [(t, b) for t, b in out if b]


def excerpt(item: dict, headings: list[str], limit: int = 8000) -> str:
    """목차 제목과 겹치는 부분 위주로 limit자까지(문체 · 구성 참고용)."""
    secs = sections(read_text(item))
    hw = [words(h) for h in headings]
    ranked = sorted(secs, key=lambda s: -max((len(words(s[0] + " " + s[1][:200]) & w) for w in hw), default=0))
    out, n = [], 0
    for t, b in ranked:
        piece = (f"## {t}\n" if t else "") + b[:2000]
        if n + len(piece) > limit:
            break
        out.append(piece)
        n += len(piece)
    return "\n\n".join(out) or read_text(item)[:limit]


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="최종 제안서 모음(AI 초안 참고용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--dry-run", action="store_true")
    sub.add_parser("list")
    s = sub.add_parser("search")
    s.add_argument("query")
    a = ap.parse_args(argv)
    if a.cmd == "sync":
        lines = sync(dry_run=a.dry_run)
        print(f"새 최종본 {len(lines)}건" if lines else "새 최종본 없음")
        for ln in lines:
            print("  - " + ln)
    elif a.cmd == "list":
        for it in corpus():
            print(f"{it['source']:<6} {KINDS.get(it['kind'], it['kind']):<7} {it['chars']:>7,}자  {it['title']}")
    else:
        for it in search(a.query, k=5):
            print(f"{it['score']:>3}  {it['title']} ({it['source']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
