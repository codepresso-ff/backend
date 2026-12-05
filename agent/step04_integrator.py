"""STEP 04-4 · A08 제안서 통합 Agent (담당: 사업운영팀 매니저)

  1. A05~A07을 거쳐 각 담당자가 확정·업로드한 자료(04-1 커리큘럼·강사, 04-2 서류·실적·인력, 04-3 본문)를 하나의 제안서로 합칩니다.
  2. 제출 규격(페이지 수·글자 크기·용량·블라인드)에 맞는지 점검하고, 규격에 맞춘 한글(.hwpx) 파일을 만듭니다(.docx도 함께).
     한글 서식은 발주처 제안서 양식(HWPX) → 지난 최종 제안서 → 기본 서식 순서로 고릅니다(hwpx_writer.pick_template).

통합 조건: 04-1·04-2·04-3이 모두 '확정'이어야 합니다(미확정으로 합치면 숫자 불일치가 쌓임). 시험용으로만 --force.
본문 속 {{db:키}} 태그는 STEP 00 확정값으로 채우고, 채우지 못한 태그는 목록으로 남깁니다(숫자를 지어 넣지 않음).

사용법
    python agent/step04_integrator.py status R26BK01850754-000
    python agent/step04_integrator.py run R26BK01850754-000 --by 서하늘
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step04_common as c  # noqa: E402

PART = "04-4"
CHARS_PER_PAGE = {10: 1900, 11: 1600, 12: 1400, 13: 1200, 14: 1050, 15: 950, 16: 850}   # A4 한 쪽 글자 수(어림)


def readiness(n: c.Notice) -> dict:
    st = n.status()
    return {k: st[k]["status"] for k in ("04-1", "04-2", "04-3")}


def _body_text(n: c.Notice) -> tuple[str, list[str]]:
    """04-3 최종 본문(.md/.txt)을 읽습니다. 다른 형식(hwp 등)은 파일명만 남기고 사람이 합치도록 표시."""
    d = n.part_dir("04-3") / "최종"
    texts, others = [], []
    for p in sorted(d.glob("*")):
        if p.suffix.lower() in (".md", ".txt"):
            texts.append(p.read_text(encoding="utf-8"))
        elif p.is_file():
            others.append(p.name)
    if not texts:   # 확정 본문이 .md가 아니면 A07 목차별 초안을 뼈대로 씀
        dp = n.part_dir("04-3") / "A07_목차별초안.md"
        if dp.exists():
            texts.append(dp.read_text(encoding="utf-8"))
    return "\n\n".join(texts), others


def _section_blocks(n: c.Notice) -> dict:
    """04-1·04-2 확정 자료로 끼울 표."""
    blocks = {}
    a05c = n.part_dir("04-1") / "A05_커리큘럼확정.json"
    a05 = json.loads(a05c.read_text(encoding="utf-8")) if a05c.exists() else None
    if a05:
        rows = ["| 회차 | 주제 | 내용 | 시간 |", "|---|---|---|---|"] + [f"| {r['회차']} | {r['주제']} | {r['내용']} | {r['시간']:g} |" for r in a05["rows"]]
        rows.append(f"| | 합계 | | {sum(r['시간'] for r in a05['rows']):g} |")
        blocks["curriculum"] = f"**교육과정 (커리큘럼 확정 v{a05['version']} · {a05['confirmed_by']})**\n\n" + "\n".join(rows)
        if a05.get("instructors"):
            blocks["instructors"] = "**강사 구성 (커리큘럼 확정)**\n\n| 강사 | 전문 분야 | 강의 경력 | 경력 |\n|---|---|---|---|\n" + "\n".join(
                f"| {p['name']} | {p['field'] or '-'} | {p['lecture'] or '-'} | {{{{db:인력.{p['name']}.경력}}}} |" for p in a05["instructors"])
    a06p = n.part_dir("04-2") / "A06_증빙서류.json"
    a06 = json.loads(a06p.read_text(encoding="utf-8")) if a06p.exists() else None
    if a06:
        recs = [m for q in a06["quant"] for m in q.get("matched", [])]
        uniq = {(m["client"], m["title"]): m for m in recs}
        if uniq:
            blocks["records"] = "**주요 수행 실적 (증빙·서류)**\n\n| 발주처 | 사업명 | 기간 | 금액 |\n|---|---|---|---|\n" + "\n".join(
                f"| {m['client']} | {m['title']} | {m['period']} | {{{{db:실적.{re.sub(r'\\s', '', m['client'])}.금액}}}} |" for m in uniq.values())
        ppl = [p for p in a06["personnel"]["people"] if p["inside"]]
        if ppl:
            blocks["people"] = "**참여 인력 (증빙·서류)**\n\n| 이름 | 소속 | 경력(공고일 기준) |\n|---|---|---|\n" + "\n".join(
                f"| {p['name']} | {p['role']} | {{{{db:인력.{p['name']}.경력}}}} |" for p in ppl)
        blocks["docs"] = "**제출서류 목록 (증빙·서류)**\n\n| 서류 | 판단 | 담당 |\n|---|---|---|\n" + "\n".join(f"| {d['name'][:50]} | {d['decision']} | {d['owner']} |" for d in a06["documents"])
    return blocks


WHERE = [("curriculum", r"교육\s*과정|커리큘럼|교육\s*내용|교과|모듈|교육과정\s*설계"), ("instructors", r"강사|투입\s*인력|수행\s*조직"),
         ("people", r"조직|인력|인원"), ("records", r"실적|수행\s*경험|관련\s*사업")]


def merge(n: c.Notice, body: str, blocks: dict) -> tuple[str, list[str]]:
    """발주처 목차 순서로 본문 절을 맞추고, 표를 알맞은 목차 아래에 넣습니다."""
    placed, notes = set(), []
    lines = body.splitlines()
    out = []
    for i, ln in enumerate(lines):
        out.append(ln)
        if re.match(r"#{2,4}\s", ln):
            title = ln.lstrip("# ").strip()
            for key, rx in WHERE:
                if key in blocks and key not in placed and re.search(rx, title):
                    out += ["", blocks[key], ""]
                    placed.add(key)
    rest = [k for k in blocks if k not in placed and k != "docs"]
    if rest:
        out += ["", "## 부록 — 목차에 맞는 자리를 찾지 못한 확정 자료", ""] + sum(([blocks[k], ""] for k in rest), [])
        notes.append(f"목차에 맞는 자리를 못 찾은 확정 자료 {len(rest)}개를 부록에 붙였습니다: {', '.join(rest)}")
    if "docs" in blocks:
        out += ["", "## 제출서류 목록", "", blocks["docs"], ""]
    toc_titles = [t["title"] for t in n.rfp.get("toc", [])]
    missing = [t for t in toc_titles if t not in body]
    if missing:
        notes.append(f"발주처 목차 중 본문에 없는 항목 {len(missing)}개: {', '.join(missing[:6])}{' 외' if len(missing) > 6 else ''}")
    return "\n".join(out), notes


def fill_tags(text: str, facts: c.Facts) -> tuple[str, list[dict], list[str]]:
    """{{db:키}} → STEP 00 확정값(출처 5종은 각주용 목록으로). 와일드카드·못 찾은 키는 그대로 두고 목록에 남깁니다."""
    filled, missing = [], []

    def sub(m):
        key = m.group(1).strip()
        if key.endswith("*"):
            missing.append(key + " (목록형 — 표로 대체)")
            return m.group(0)
        f = facts.value(key)
        if f:
            filled.append({"key": key, "value": f.get("value"), "source": c.source_line(f)})
            return str(f.get("value"))
        missing.append(key)
        return m.group(0)

    return re.sub(r"\{\{db:([^}]+)\}\}", sub, text), filled, sorted(set(missing))


def spec_checks(n: c.Notice, text: str, files: list[Path]) -> tuple[list[dict], int]:
    """제출 규격: 페이지 수 · 글자 크기 · 용량 · 블라인드."""
    specs = n.rfp.get("specs", {})
    quote = lambda k: " / ".join(x["quote"][:120] for x in specs.get(k, [])[:3])
    out = []
    fs = [int(x) for x in re.findall(r"본문[^\d\n]{0,12}(\d{1,2})\s*(?:p|pt|포인트|point)", quote("글자 크기"), re.I)]
    font = max(fs) if fs else 11
    out.append({"item": "글자 크기", "rule": quote("글자 크기") or "명시 없음", "value": f"본문 {font}pt로 .hwpx 작성",
                "ok": True if fs else None})
    chars = len(re.sub(r"\s+", "", re.sub(r"[|#*`>\-]", "", text)))
    pages = max(1, round(chars / CHARS_PER_PAGE.get(font, 1600)))
    pr = c.page_rule(quote("페이지 수"))
    rule = (quote("페이지 수") or "RFP 명시 없음") + f" · 회사 기준 최소 {c.MIN_PAGES}쪽" + (f" ({pr['note']})" if pr["note"] else "")
    out.append({"item": "페이지 수", "rule": rule, "value": f"약 {pages}쪽 (글자 {chars:,}자, {font}pt 기준 어림) · 기준 {pr['min']}~{pr['max'] or ''}쪽",
                "ok": c.page_ok(pages, pr), "fix": c.page_fix(pages, pr)})
    size = sum(p.stat().st_size for p in files if p.exists())
    mb = re.search(r"(\d{1,4})\s*MB", quote("용량"), re.I)
    out.append({"item": "용량", "rule": quote("용량") or "명시 없음", "value": f"{size / 1048576:.1f}MB (통합본·첨부 합계)",
                "ok": (size <= int(mb.group(1)) * 1048576) if mb else None})
    blind_rule = quote("블라인드")
    leaks = []
    if blind_rule:
        names = [c.COMPANY_NAME] + [p["name"] for p in c.company_people()]
        for nm in names:
            k = text.count(nm)
            if k:
                leaks.append(f"{nm} {k}곳")
    out.append({"item": "블라인드", "rule": blind_rule or "명시 없음",
                "value": ("회사명·인명 노출: " + ", ".join(leaks)) if leaks else ("노출 없음" if blind_rule else "해당 없음"),
                "ok": (not leaks) if blind_rule else None})
    return out, pages


def _runs(par, text: str) -> None:
    """'**굵게**'를 굵은 글씨로, 나머지는 그대로."""
    for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            par.add_run(part).bold = bool(i % 2)


def to_docx(md: str, path: Path, font_pt: int) -> Path:
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    st = doc.styles["Normal"]
    st.font.size = Pt(font_pt)
    lines, i = md.splitlines(), 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("|"):   # 연속된 표 줄 → 실제 표 (구분 줄은 건너뜀)
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                if not re.fullmatch(r"\|[\s:\-|]+\|", lines[i].strip()):
                    rows.append([x.strip() for x in lines[i].strip().strip("|").split("|")])
                i += 1
            if rows:
                n = max(len(r) for r in rows)
                t = doc.add_table(rows=len(rows), cols=n)
                t.style = "Table Grid"
                for r, row in enumerate(rows):
                    for c, val in enumerate(row):
                        par = t.cell(r, c).paragraphs[0]
                        _runs(par, val)
                        if r == 0:
                            for run in par.runs:
                                run.bold = True
                doc.add_paragraph()
            continue
        if ln.startswith("# "):
            doc.add_heading(ln[2:], 0)
        elif ln.startswith("## "):
            doc.add_heading(ln[3:], 1)
        elif ln.startswith("### "):
            doc.add_heading(ln[4:], 2)
        elif ln.startswith(("- ", "  - ", "* ")):
            _runs(doc.add_paragraph(style="List Bullet"), re.sub(r"^\s*[-*]\s+", "", ln))
        elif ln.strip():
            _runs(doc.add_paragraph(), ln.lstrip("> "))
        i += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


def run(target: str, by: str, force: bool = False) -> dict:
    if not by.strip():
        raise SystemExit("실행한 사람(--by)을 적어 주세요")
    n = c.Notice(target)
    ready = readiness(n)
    waiting = [k for k, v in ready.items() if v != "확정"]
    if waiting and not force:
        raise SystemExit("통합 대기: " + ", ".join(f"{k} {c.PARTS[k][1]}({ready[k]})" for k in waiting) +
                         " — 세 단계가 모두 확정돼야 합칩니다(미확정으로 합치면 숫자 불일치가 쌓임)")
    facts = c.Facts()
    body, others = _body_text(n)
    merged, notes = merge(n, body, _section_blocks(n))
    final, filled, missing = fill_tags(merged, facts)
    st = n.status()[PART]
    ver = st.get("version", 0) + 1
    d = n.part_dir(PART)
    head = [f"# {n.name} — 제안서 통합본 v{ver}", "",
            f"> 제안서 통합 · {c.now()} · {by} · 커리큘럼 {ready['04-1']} · 증빙·서류 {ready['04-2']} · 본문 {ready['04-3']}" + (" · ⚠ 미확정 강제 통합(시험용)" if waiting else ""), ""]
    md_path = c.write(d / f"통합제안서_v{ver}.md", "\n".join(head) + final)
    finals = [p for k in ("04-1", "04-2", "04-3") for p in (n.part_dir(k) / "최종").glob("*") if p.is_file()]
    checks, pages = spec_checks(n, final, [md_path] + finals)
    font = int(re.search(r"(\d+)pt", checks[0]["value"]).group(1))
    docx_path = to_docx("\n".join(head) + final, d / f"통합제안서_v{ver}.docx", font)
    import hwpx_writer as hw   # 한글 파일: 담당자가 한글에서 바로 고쳐 제출본으로 다듬음
    tpl = hw.pick_template(n.id)
    hwpx_path = hw.write_md("\n".join(head) + final, d / f"통합제안서_v{ver}.hwpx", tpl["path"], font, title=f"{n.name} 제안서")
    report = {"generated_at": c.now(), "by": by, "version": ver, "forced": bool(waiting), "ready": ready, "spec": checks, "pages": pages,
              "db_filled": filled, "db_missing": missing, "notes": notes, "other_files": others,
              "files": {"md": c.conv._rel(md_path), "hwpx": c.conv._rel(hwpx_path), "docx": c.conv._rel(docx_path)},
              "template": {"kind": tpl["kind"], "file": tpl["path"].name if tpl["path"] else "", "note": tpl["note"]}, "step00_connected": facts.connected}
    c.write_json(d / f"규격점검_v{ver}.json", report)
    c.write(d / f"규격점검_v{ver}.md", render_report(n, report))
    bad = [x["item"] for x in checks if x["ok"] is False]
    n.set_status(PART, "통합 완료" + (" · 규격 확인 필요" if bad or missing else ""), by=by, version=ver,
                 files=[report["files"]["md"], report["files"]["hwpx"], report["files"]["docx"]])
    msg = f"[통합본 v{ver}] {n.name} — 규격 " + (f"확인 필요({', '.join(bad)})" if bad else "이상 없음") + f" · DB 태그 미확정 {len(missing)}건 → 숫자·사실 검증과 최종 수치 검수로"
    c.notify("step04_integrated", "사업운영팀 매니저", msg, dedupe=f"s04:{n.id}:04-4:v{ver}:m")
    c.notify("step04_integrated", "대표", msg, dedupe=f"s04:{n.id}:04-4:v{ver}:c")
    import step05_number_verifier as a09   # 새 통합본마다 숫자·사실 검증을 바로 다시 돌림
    report["verification"] = a09.verify(n.id)["status"]
    import step06_submission_check as a10   # 검증이 끝나면 제출 검수(자동 부분)까지 → 대표 검수 대기
    report["submission_check"] = a10.check(n.id, by="통합 후 자동")["status"]
    return report


def render_report(n: c.Notice, R: dict) -> str:
    mark = {True: "✅ 맞음", False: "❌ 안 맞음", None: "— 규격 없음/확인"}
    L = [f"# 제출 규격 점검 — {n.name} (통합본 v{R['version']})", "", f"> {R['generated_at']} · {R['by']} · 통합본 {R['files'].get('hwpx') or R['files']['docx']} (한글) · {R['files']['md']}", "",
         "| 항목 | 공고 규격 | 통합본 | 판정 |", "|---|---|---|---|"]
    L += [f"| {x['item']} | {x['rule'][:120]} | {x['value']} | {mark[x['ok']]} |" for x in R["spec"]]
    if R.get("template"):
        L += ["", f"> 한글 서식: {R['template']['kind']} — {R['template']['note']}"]
    L += ["", f"## DB 태그 — 채움 {len(R['db_filled'])} · 못 채움 {len(R['db_missing'])}", ""]
    L += [f"- ✅ {f['key']} = {f['value']} ({f['source']})" for f in R["db_filled"]]
    L += [f"- ⬜ {k}" for k in R["db_missing"]]
    if not R["step00_connected"]:
        L.append("- 회사 자료 DB가 연결되지 않아 회사 숫자는 태그로 남아 있습니다. 확정값이 들어오면 다시 통합합니다.")
    if R["notes"] or R["other_files"]:
        L += ["", "## 확인할 것", ""] + [f"- {x}" for x in R["notes"]] + [f"- 본문에 직접 합치지 못한 최종 파일(사람이 합침): {x}" for x in R["other_files"]]
    L += ["", "> 다음: 숫자·사실 검증 → 대표·매니저 최종 수치 검수 → 제출.", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="A08 제안서 통합 Agent (04-4, 사업운영팀 매니저)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("target")
    s = sub.add_parser("run")
    s.add_argument("target")
    s.add_argument("--by", required=True)
    s.add_argument("--force", action="store_true", help="미확정이어도 합침(시험용)")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        n = c.Notice(a.target)
        st = n.status()
        for k, (_, owner, agent) in c.PARTS.items():
            x = st[k]
            print(f"{k} {agent:<14} {owner:<10} {x['status']:<14} v{x.get('version', 0)} {x.get('by', '')}")
    else:
        R = run(a.target, a.by, a.force)
        print(f"통합본 v{R['version']}: {R['files']['hwpx']} · {R['files']['md']} (서식: {R['template']['kind']})")
        for x in R["spec"]:
            print(f"  {x['item']}: {x['value']} ({'맞음' if x['ok'] else '안 맞음' if x['ok'] is False else '규격 없음'})")
        print(f"  DB 태그 못 채움 {len(R['db_missing'])}건")
    return 0


if __name__ == "__main__":
    sys.exit(main())
