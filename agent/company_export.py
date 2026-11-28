"""회사 정보 내보내기: LLM Wiki(ff/llm-wiki)의 엔티티 페이지 '핵심 값' 표를 사이트의 '회사 정보' 탭용 문서 하나로 만듭니다.

결과(Firestore `site/company`, 접두어 붙으면 `proposal_site/company`):
    generated_at   만든 시각
    wiki_updated   위키 페이지 updated 중 가장 늦은 날짜
    groups         [{key, label, pages: [{path, title, entity_type, created, updated, confidence, summary,
                                          items: [{label, value, status, cls, fact?}], sources: [{doc, path, authority}]}]}]
    conflicts      [{path, title, fact_id, status, grade, decider, updated}]   위키 충돌 페이지(정합성 앱과 대조용)
    log            [{date, op, title, lines}]                                   위키 작업 기록(log.md, 최신순)

정합성 확인 앱의 결정(facts·logs)은 화면이 Firestore 에서 직접 읽어 이 값 위에 덮어 보여 줍니다(여기서는 위키 상태만 담음).

    python agent/company_export.py            # data/site/company.json 만들기
    python agent/company_export.py --upload   # 만들고 Firestore site/company 에 올리기(FIREBASE_CREDENTIALS 필요)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402
import wiki_coverage as wc  # noqa: E402

OUT = s01.DATA_DIR / "site" / "company.json"
GROUPS = [
    ("company", "회사 기본정보"), ("cert", "인증·수상·등급"), ("project", "수행 실적"),
    ("person", "인력"), ("curriculum", "커리큘럼"), ("bid", "지난 입찰·제안"),
]
LOG_HEAD = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\]\s*(\w+)\s*\|\s*(.+)$")


def _manifest() -> dict:
    p = wc.wiki_dir() / "chunks" / "manifest.json"
    if not p.exists():
        return {}
    return {m["doc"]: m for m in json.loads(p.read_text(encoding="utf-8"))}


def _meta(path: str) -> dict:
    meta, _ = wc._front((wc.wiki_dir() / "wiki" / f"{path}.md").read_text(encoding="utf-8"))
    return meta


def parse_log(text: str, limit: int = 30) -> list[dict]:
    out, cur = [], None
    for line in text.splitlines():
        m = LOG_HEAD.match(line.strip())
        if m:
            cur = {"date": m.group(1), "op": m.group(2), "title": m.group(3).strip(), "lines": []}
            out.append(cur)
        elif cur is not None and line.startswith("- "):
            cur["lines"].append(wc._clean(line[2:])[:200])
    return list(reversed(out))[:limit]


DOC_GROUPS = ("증빙", "회사자료", "인력", "커리큘럼", "지난제안서", "결과", "작성참고")  # 회사 자료만(과제·공고 문서 제외)
DATE = re.compile(r"(\d{4})[-.](\d{1,2})[-.](\d{1,2})")


def documents(groups: list[dict], mf: dict) -> list[dict]:
    """사이트 '자료 DB' 목록: 위키 원본 문서(대외비 제외) + 인증 페이지의 유효기간·원본 유무.
    valid_until: 인증 페이지 '유효기간' 값의 마지막 날짜. missing: 위키가 '확인서 없음'으로 적은 증빙."""
    titles = {}
    for pg in wc.load_pages():
        if pg["type"] == "source":
            titles[pg["path"].split("/")[-1]] = pg["title"]
    certs = [pg for g in groups if g["key"] == "cert" for pg in g["pages"]]
    out = []
    for slug, m in mf.items():
        if m.get("visibility") == "대외비" or m.get("group") not in DOC_GROUPS:
            continue
        out.append({"doc": slug, "title": titles.get(slug, slug), "path": m["path"].replace("교육생배포/", ""), "group": m["group"],
                     "format": m.get("format", ""), "authority": m.get("authority"), "visibility": m.get("visibility"), "chunks": m.get("chunks")})
    by = {d["doc"]: d for d in out}
    for pg in certs:
        own = [s["doc"] for s in pg["sources"] if s["doc"].startswith(("cert-", "award-"))]
        for it in pg["items"]:
            if "유효기간" in it["label"]:
                dates = DATE.findall(it["value"])
                if dates:
                    y, mo, d = dates[-1]
                    for slug in own:
                        if slug in by:
                            by[slug] |= {"valid_until": f"{y}-{int(mo):02d}-{int(d):02d}", "valid_text": it["value"], "cert": pg["title"]}
            if it["value"].startswith("없음") and re.search(r"확인서|증명서|원본", it["label"] + it["status"]):
                out.append({"doc": pg["path"].split("/")[-1], "title": pg["title"] + " 확인서", "path": "", "group": "증빙", "format": "",
                            "authority": None, "visibility": "내부", "chunks": 0, "missing": True, "valid_text": it["status"], "cert": pg["title"]})
    return out


def build() -> dict:
    pages = wc.load_pages()
    if not pages:
        raise SystemExit(f"위키를 찾지 못했습니다: {wc.wiki_dir()}")
    mf = _manifest()
    groups, latest = [], ""
    for key, label in GROUPS:
        sel = []
        for pg in pages:
            if pg["type"] != "entity":
                continue
            meta = _meta(pg["path"])
            if meta.get("entity_type") != key:
                continue
            items = []
            for cells in wc._table(pg["body"]):
                if len(cells) < 2:
                    continue
                fid = (re.search(r"\{\{fact:([\w.]+)\}\}", cells[0]) or [None, None])[1]
                status = cells[2] if len(cells) > 2 else ""
                items.append({"label": wc._clean(re.sub(r"`?\{\{fact:[\w.]+\}\}`?", "", cells[0]))[:60],
                              "value": wc._clean(cells[1])[:160], "status": wc._clean(status)[:80],
                              "cls": wc.classify(cells[1], status, None), **({"fact": fid} if fid else {})})
            srcs = meta.get("sources") or []
            srcs = srcs if isinstance(srcs, list) else [srcs]
            updated = meta.get("updated", "")
            latest = max(latest, updated)
            sel.append({"path": pg["path"], "title": pg["title"], "entity_type": key, "created": meta.get("created", ""),
                        "updated": updated, "confidence": pg["confidence"], "summary": pg["summary"], "items": items,
                        "sources": [{"doc": s, "path": mf.get(s, {}).get("path", "").replace("교육생배포/", ""),
                                     "authority": mf.get(s, {}).get("authority")} for s in srcs]})
        if sel:
            groups.append({"key": key, "label": label, "pages": sel})
    conflicts = []
    for pg in pages:
        if pg["type"] == "conflict":
            meta = _meta(pg["path"])
            conflicts.append({"path": pg["path"], "title": pg["title"], "fact_id": meta.get("fact_id", ""),
                              "status": meta.get("status", ""), "grade": meta.get("grade", ""),
                              "decider": meta.get("decider", ""), "updated": meta.get("updated", "")})
    log_p = wc.wiki_dir() / "wiki" / "log.md"
    return {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "wiki_updated": latest,
            "groups": groups, "conflicts": conflicts, "documents": documents(groups, mf),
            "log": parse_log(log_p.read_text(encoding="utf-8")) if log_p.exists() else []}


def export() -> Path:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(build(), ensure_ascii=False, indent=1), encoding="utf-8")
    return OUT


def upload(data: dict) -> str:
    import firestore_sync as fs  # firebase-admin 이 필요한 곳에서만 불러옴
    db = fs._client()
    path = fs.with_prefix("site/company")
    parts = fs.split_big(path, fs.to_fs(data))
    if len(parts) != 1:
        raise SystemExit(f"문서가 너무 커서 나뉘었습니다({len(parts)}개). 화면은 한 문서만 읽습니다.")
    db.document(path).set(parts[0][1] | {"_synced_at": dt.datetime.now().isoformat(timespec="seconds")})
    return path


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="위키 핵심 값 → 사이트 '회사 정보' 데이터")
    ap.add_argument("--upload", action="store_true", help="Firestore site/company 에 올림")
    args = ap.parse_args(argv)
    p = export()
    data = json.loads(p.read_text(encoding="utf-8"))
    n = sum(len(pg["items"]) for g in data["groups"] for pg in g["pages"])
    print(f"회사 정보: {sum(len(g['pages']) for g in data['groups'])}쪽 · 값 {n}개 · 위키 기록 {len(data['log'])}건 → {p} "
          f"({p.stat().st_size // 1024}KB)")
    if args.upload:
        print("올림:", upload(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
