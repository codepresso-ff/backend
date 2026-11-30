"""LLM Wiki 계층 보기 내보내기: ff/llm-wiki/wiki 의 페이지를 폴더 계층(트리)과 페이지 본문으로 나눠 사이트에 올립니다.

결과(접두어가 붙으면 proposal_…)
    site/wiki              트리 하나: 폴더 → 페이지(제목·유형·요약·신뢰도·갱신일·연결 fact·원본 문서·링크)
    site/wikipage__{페이지 id}  페이지 본문(markdown, 머리말 제외) — 화면이 페이지를 열 때만 읽음
                           (site 컬렉션은 화면이 이미 읽을 수 있어 Firestore 규칙을 따로 바꾸지 않음)

원본 문서는 청크 manifest(ff/llm-wiki/chunks/manifest.json)의 파일 경로·형식·공개 범위를 붙입니다.
화면은 파일 이름으로 PDF 원본(배포 때 복사한 site/docs)을 찾아 함께 보여 줍니다.
대외비 페이지는 본문을 넣지 않습니다(제목·요약만).

    python agent/wiki_export.py            # data/site/wiki.json 만들기(확인용)
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step01_bid_collector as s01  # noqa: E402
import wiki_coverage as wc  # noqa: E402

OUT = s01.DATA_DIR / "site" / "wiki.json"
LINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")
# 폴더 순서·이름(위키 CLAUDE.md의 층 구조: 원본 → 엔티티·개념 → 종합·충돌)
FOLDERS = [
    ("", "개요"), ("entities", "엔티티"), ("entities/company", "회사"), ("entities/people", "사람"), ("entities/projects", "실적(사업)"),
    ("entities/certs", "인증·수상·등급"), ("entities/curriculum", "커리큘럼"), ("entities/bids", "지난 입찰·제안"),
    ("concepts", "개념·규칙"), ("syntheses", "종합 분석"), ("conflicts", "충돌·미확인"), ("sources", "원본 문서"),
]
SKIP = {"index", "log"}   # 색인·작업 기록은 트리에서 뺌(사이트의 변경 기록 화면이 따로 보여 줌)


def _front(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    meta = {}
    for line in (m.group(1).splitlines() if m else []):
        if ":" in line:
            k, v = line.split(":", 1)
            v = v.strip()
            meta[k.strip()] = [x.strip() for x in v[1:-1].split(",") if x.strip()] if v.startswith("[") else v
    return meta, text[m.end():] if m else text


def _list(v) -> list[str]:
    return v if isinstance(v, list) else ([v] if v else [])


def page_id(path: str) -> str:
    return path.replace("/", "__")


def build() -> tuple[dict, dict[str, dict]]:
    root = wc.wiki_dir() / "wiki"
    if not root.exists():
        raise SystemExit(f"위키 폴더가 없습니다: {root}")
    mf_path = wc.wiki_dir() / "chunks" / "manifest.json"
    mf = {m["doc"]: m for m in json.loads(mf_path.read_text(encoding="utf-8"))} if mf_path.exists() else {}
    pages, bodies = [], {}
    for p in sorted(root.rglob("*.md")):
        rel = p.relative_to(root).with_suffix("").as_posix()
        if rel in SKIP:
            continue
        meta, body = _front(p.read_text(encoding="utf-8"))
        if str(meta.get("deprecated", "")).lower() == "true":
            continue
        vis = meta.get("visibility", "내부")
        srcs = []
        for s in _list(meta.get("sources")) + ([rel.split("/", 1)[1]] if rel.startswith("sources/") else []):
            m = mf.get(s, {})
            if s in {x["doc"] for x in srcs}:
                continue
            path = m.get("path", "")
            srcs.append({"doc": s, "file": path.rsplit("/", 1)[-1], "format": m.get("format", ""), "visibility": m.get("visibility", ""),
                         "authority": m.get("authority")})
        folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
        links = sorted({x.strip() for x in LINK.findall(body)} - {rel})
        pages.append({"path": rel, "id": page_id(rel), "folder": folder, "title": meta.get("title") or p.stem,
                      "type": meta.get("type", ""), "status": meta.get("status", ""), "confidence": meta.get("confidence", ""),
                      "visibility": vis, "updated": meta.get("updated", ""), "summary": wc._summary(body)[:200],
                      "facts": _list(meta.get("facts")) + ([meta["fact_id"]] if meta.get("fact_id") else []),
                      "sources": srcs, "links": links})
        bodies[page_id(rel)] = {"path": rel, "title": meta.get("title") or p.stem,
                                "body": "[대외비 문서라 사이트에서는 본문을 보여 주지 않아요. 서버의 위키 원본을 보세요.]" if vis == "대외비" else body.strip()}
    known = {f for f, _ in FOLDERS}
    extra = sorted({pg["folder"] for pg in pages} - known)
    folders = [{"key": k, "label": label, "count": sum(1 for pg in pages if pg["folder"] == k)} for k, label in FOLDERS + [(e, e) for e in extra]]
    backlinks: dict[str, int] = {}
    for pg in pages:
        for t in pg["links"]:
            backlinks[t] = backlinks.get(t, 0) + 1
    for pg in pages:
        pg["backlinks"] = backlinks.get(pg["path"], 0)
    tree = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "wiki_updated": max((pg["updated"] for pg in pages), default=""),
            "folders": folders, "pages": pages}
    return tree, bodies


def iter_docs():
    """firestore_sync 용: (경로, 문서)."""
    tree, bodies = build()
    yield "site/wiki", tree
    for pid, b in bodies.items():
        yield f"site/wikipage__{pid}", b


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    tree, bodies = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"tree": tree, "bodies": bodies}, ensure_ascii=False), encoding="utf-8")
    size = len(json.dumps(tree, ensure_ascii=False).encode())
    print(f"위키 페이지 {len(tree['pages'])}개 · 폴더 {len(tree['folders'])}개 · 트리 {size // 1024}KB → {OUT.relative_to(s01.PROJECT).as_posix()}")
