"""STEP 01 · 공고 직접 추가 (나라장터 밖 공고)

대학·기관 자체 입찰처럼 나라장터에 없는 공고를 링크로 넣으면, 공고문과 첨부를 받아
STEP 02 변환·자격 검토 → STEP 03 RFP 추출(①~⑦) → 공고 요약까지 만들고 공고 DB에 '직접 추가'로 올립니다.

  - 링크가 파일(hwp·hwpx·pdf·docx·xlsx·zip)이면 그 파일을 받습니다.
  - 링크가 공고 페이지(HTML)면 본문을 텍스트로 저장하고, 페이지 안의 첨부 링크를 같은 사이트에서만 최대 15개 받습니다.
  - 링크에서 파일을 받을 수 없으면(로그인·스크립트 다운로드 등) --file로 공고 파일을 함께 넣습니다.

상태: 자동 분석 중 → 대표 검토 대기(분석 완료) / 분석 실패(받은 공고문이 없음)
나라장터 공고와 같은 흐름(대표 결정 → 담당자 요청)을 탑니다. 결정 명령은 공고 폴더로:
  python agent/step02_qualification.py decide data/files/direct/D20261129-01 참여 --by 대표

사용법
    python agent/step01_direct_add.py https://univ.ac.kr/notice/123
    python agent/step01_direct_add.py https://univ.ac.kr/notice/123 --file 제안요청서.hwpx 입찰공고문.pdf
    python agent/step01_direct_add.py --file 공고문.hwp --name "○○대학교 AI 교육 운영 용역"     # 링크 없이 파일만
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402
import step02_doc_converter as conv  # noqa: E402

DIRECT_DIR = conv.FILES_DIR / "direct"
FILE_EXT = (".hwp", ".hwpx", ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".zip", ".txt")
LINK_HINT = re.compile(r"download|filedown|file_down|atchfile|attach|fileno|fileid|dl\.do|down\.do", re.I)
MAX_LINKS = 15
ANALYZING, FAILED, READY = "자동 분석 중", "분석 실패", "대표 검토 대기"
KIND = "직접 추가"


def new_id(con, today: dt.date | None = None) -> str:
    today = today or dt.date.today()
    base = f"D{today:%Y%m%d}-"
    n = 1 + sum(1 for _ in con.execute("SELECT bid_no FROM notices WHERE bid_no LIKE ?", (base + "%",)))
    return f"{base}{n:02d}"


def _fetch(url: str) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (proposal-agent)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(conv.MAX_DOWNLOAD + 1)
        return data, r.headers.get("Content-Type", "") or "", r.geturl()


def _is_html(data: bytes, ctype: str) -> bool:
    head = data[:512].lstrip().lower()
    return "text/html" in ctype or head.startswith(b"<!doctype html") or head.startswith(b"<html")


def _decode(data: bytes, ctype: str) -> str:
    m = re.search(r"charset=([\w-]+)", ctype) or re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', data[:4000], re.I)
    enc = (m.group(1).decode() if isinstance(m.group(1), bytes) else m.group(1)) if m else "utf-8"
    for e in (enc, "utf-8", "cp949"):
        try:
            return data.decode(e)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def page_text(doc: str) -> tuple[str, str]:
    """HTML → (제목, 본문 텍스트). 스크립트·스타일은 버리고 줄 구조는 남깁니다."""
    title = html.unescape(re.sub(r"\s+", " ", (re.search(r"<title[^>]*>(.*?)</title>", doc, re.I | re.S) or [None, ""])[1])).strip()
    body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", doc, flags=re.I | re.S)
    body = re.sub(r"<br\s*/?>|</(p|div|li|tr|h\d|table)>", "\n", body, flags=re.I)
    body = re.sub(r"</t[dh]>", " | ", body, flags=re.I)
    body = html.unescape(re.sub(r"<[^>]+>", " ", body))
    lines = [re.sub(r"[ \t\xa0]+", " ", ln).strip(" |") for ln in body.splitlines()]
    return title, "\n".join(ln for ln in lines if ln)


def page_links(doc: str, base: str) -> list[tuple[str, str]]:
    """페이지 안 첨부 후보: 파일 확장자로 끝나거나 다운로드 주소처럼 생긴 링크. 같은 사이트(하위 도메인 포함)만."""
    host = urllib.parse.urlparse(base).hostname or ""
    root = ".".join(host.split(".")[-3:]) if host.endswith(".kr") else ".".join(host.split(".")[-2:])
    out, seen = [], set()
    doc = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>|<!--.*?-->", " ", doc, flags=re.I | re.S)   # 스크립트 속 가짜 링크는 무시
    for m in re.finditer(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", doc, re.I | re.S):
        href, label = html.unescape(m.group(1)).strip(), html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        url = urllib.parse.urljoin(base, href)
        u = urllib.parse.urlparse(url)
        if u.scheme not in ("http", "https") or not (u.hostname or "").endswith(root):
            continue
        name_like = label.lower()
        if not (u.path.lower().endswith(FILE_EXT) or LINK_HINT.search(url) or name_like.endswith(FILE_EXT)):
            continue
        if url not in seen:
            seen.add(url)
            out.append((url, label if label.lower().endswith(FILE_EXT) else ""))
    return out[:MAX_LINKS]


def collect_files(url: str | None, files: list[Path], folder: Path) -> dict:
    """링크·파일을 공고 폴더에 모읍니다. 반환: {ok:[...], failed:[...], title, page}"""
    folder.mkdir(parents=True, exist_ok=True)
    got = {"ok": [], "failed": [], "title": "", "page": ""}
    for f in files:
        f = Path(f)
        if not f.is_file():
            got["failed"].append({"name": str(f), "error": "파일이 없습니다"})
            continue
        dest = folder / conv._safe_name(f.name, "공고파일")
        shutil.copy2(f, dest)
        got["ok"].append({"name": dest.name, "source": "올린 파일"})
    if not url:
        return got
    try:
        data, ctype, final = _fetch(url)
    except Exception as e:
        got["failed"].append({"name": url, "error": f"링크를 열지 못했습니다: {e}"})
        return got
    if len(data) > conv.MAX_DOWNLOAD:
        got["failed"].append({"name": url, "error": "100MB를 넘어 받지 않았습니다"})
        return got
    if not _is_html(data, ctype):   # 링크 자체가 파일
        try:
            r = conv.download(url, folder, "", 1)
            got["ok"].append({"name": r["local_path"].name, "source": "링크 파일"})
        except Exception as e:
            got["failed"].append({"name": url, "error": str(e)})
        return got
    doc = _decode(data, ctype)
    title, text = page_text(doc)
    got["title"] = title
    if len(text) > 200:   # 공고 본문이 페이지에 있으면 텍스트로 남겨 자격 검토에 씀
        page = folder / "공고_페이지본문.txt"
        page.write_text(f"# {title}\n원문: {final}\n\n{text}\n", encoding="utf-8")
        got["page"] = page.name
        got["ok"].append({"name": page.name, "source": "공고 페이지"})
    for i, (link, label) in enumerate(page_links(doc, final), start=1):
        try:
            r = conv.download(link, folder, conv._safe_name(label, "") if label else "", i)
            got["ok"].append({"name": r["local_path"].name, "source": "페이지 첨부", "url": link})
        except Exception as e:
            got["failed"].append({"name": label or link, "url": link, "error": str(e)})
    return got


def _upsert(con, row: dict) -> None:
    cols = list(row)
    con.execute(f"INSERT INTO notices ({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) "
                f"ON CONFLICT(bid_no) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols if c != 'bid_no')}",
                [row[c] for c in cols])


def add(url: str | None, files: list[Path] | None = None, name: str = "", today: dt.date | None = None) -> dict:
    """공고 직접 추가: 파일 모으기 → STEP 02 자격 검토 → STEP 03 추출·공고 요약 → DB 등록·알림."""
    import step02_qualification as q2

    if not url and not files:
        raise SystemExit("공고 링크나 --file 중 하나는 있어야 합니다")
    if url and not re.match(r"^https?://\S+\.\S+", url):
        raise SystemExit(f"링크 형식이 아닙니다: {url}")
    con = s01.connect()
    if url:
        dup = con.execute("SELECT bid_no, status FROM notices WHERE url=? AND ntce_kind=?", (url, KIND)).fetchone()
        if dup and dup["status"] != FAILED:
            con.close()
            raise SystemExit(f"이미 추가한 링크입니다: {dup['bid_no']} ({dup['status']})")
    nid = new_id(con, today)
    now = dt.datetime.now().isoformat(timespec="seconds")
    folder = DIRECT_DIR / nid
    _upsert(con, {"bid_no": nid, "bid_ord": "000", "name": name or (url or "직접 추가 공고"), "url": url or "", "ntce_kind": KIND,
                  "status": ANALYZING, "first_seen": now, "last_seen": now})
    con.commit()

    got = collect_files(url, files or [], folder)
    docs = [f for f in got["ok"]]
    if not docs:
        con.execute("UPDATE notices SET status=?, exclude_reason=? WHERE bid_no=?",
                    (FAILED, "링크에서 공고문을 받지 못함 — --file로 공고 파일을 함께 올려 주세요", nid))
        con.commit()
        con.close()
        s01.notify("direct_failed", "사업운영팀 매니저", f"[직접 추가 실패] {url} — 공고문을 받지 못했습니다. 공고 파일을 함께 올려 주세요",
                   dedupe=f"direct:{nid}:fail")
        return {"id": nid, "status": FAILED, "files": got}

    try:
        result, md, _ = q2.review(folder, q2.DEFAULT_FACTS)
    except SystemExit as e:   # 받은 파일을 하나도 읽지 못함(변환 실패·HTML 오류 화면 등)
        con.execute("UPDATE notices SET status=?, exclude_reason=? WHERE bid_no=?", (FAILED, f"공고문을 읽지 못함: {e}"[:200], nid))
        con.commit()
        con.close()
        s01.notify("direct_failed", "사업운영팀 매니저", f"[직접 추가 실패] {url or nid} — 받은 파일을 읽지 못했습니다. 공고 파일을 PDF로 올려 주세요",
                   dedupe=f"direct:{nid}:fail")
        return {"id": nid, "status": FAILED, "files": got}
    rfp, rfp_md, brief = q2.preview_rfp(folder, None, result)
    info = (rfp or {}).get("info") or result.get("info", {})
    val = lambda k: (info.get(k) or {}).get("value", "")
    title = name or val("공고명") or got["title"] or nid
    summary = json.loads((brief.parent / "공고요약.json").read_text(encoding="utf-8")) if brief and (brief.parent / "공고요약.json").exists() else {}
    m = re.search(r"([\d,]{5,})\s*원", val("사업금액"))
    budget = int(m.group(1).replace(",", "")) if m else None
    close = val("제출마감")
    close = close + ":00" if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", close) else (close if re.fullmatch(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2}:\d{2})?", close) else None)
    st, kw = s01.load_settings(), s01.load_keywords()
    cls = s01.classify(title, "", kw, st["grades"])
    row = {"bid_no": nid, "name": title, "dminstt": summary.get("org") or "", "ntce_instt": summary.get("org") or "", "budget": budget,
           "bid_clse_dt": close, "bid_ntce_dt": now.replace("T", " "), "grade": cls["grade"], "fit": cls["fit"], "lines": cls["lines"],
           "matched": cls["evidence"], "caution": cls["caution"], "status": READY, "review_path": conv._rel(md),
           "review_rec": result.get("recommendation", ""), "rfp_path": conv._rel(rfp_md) if rfp_md else None, "last_seen": now,
           "raw": json.dumps({"direct": True, "url": url, "files": got}, ensure_ascii=False)}
    pr, detail = s01.priority_score(row, cls["fit"], st["priority"], dt.datetime.now())
    row.update(priority=pr, priority_detail=detail)
    _upsert(con, row)
    con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)", (nid, now, "상태", ANALYZING, READY))
    con.commit()
    con.close()
    s01.notify("direct_ready", "사업운영팀 매니저",
               f"[직접 추가 분석 완료] {title} — 적합도 {cls['fit']} · 우선순위 {pr} · 자격 {result.get('recommendation', '-')} · 공고 요약 {conv._rel(brief)}",
               dedupe=f"direct:{nid}:ready")
    return {"id": nid, "status": READY, "name": title, "fit": cls["fit"], "priority": pr, "grade": cls["grade"],
            "recommendation": result.get("recommendation", ""), "summary": brief, "folder": folder, "files": got}


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="나라장터 밖 공고를 링크(또는 파일)로 추가하고 자격 검토·공고 요약까지 만듭니다")
    ap.add_argument("url", nargs="?", help="공고 링크 (공고 페이지 또는 공고 파일 주소)")
    ap.add_argument("--file", nargs="+", type=Path, default=[], help="링크에서 받을 수 없을 때 함께 넣을 공고 파일")
    ap.add_argument("--name", default="", help="공고명 (공고문에서 못 찾을 때)")
    a = ap.parse_args(argv)
    r = add(a.url, a.file, a.name)
    print(f"{r['id']}: {r['status']}")
    for f in r["files"]["ok"]:
        print(f"  받음  {f['name']} ({f['source']})")
    for f in r["files"]["failed"]:
        print(f"  실패  {f['name']}: {f['error']}")
    if r["status"] == READY:
        print(f"공고명: {r['name']} · {r['grade']}등급 · 적합도 {r['fit']} · 우선순위 {r['priority']} · 자격 {r['recommendation']}")
        print(f"공고 요약: {conv._rel(r['summary'])}")
        print(f"대표 결정: python agent/step02_qualification.py decide {conv._rel(r['folder'])} 참여|불참|보류 --by 이름")
    return 0


if __name__ == "__main__":
    sys.exit(main())
