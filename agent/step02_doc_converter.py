"""STEP 02 · A02 문서 변환 Agent

공고 첨부와 회사 자료(HWP, HWPX, PDF, DOCX, XLSX, TXT, ZIP)를 Markdown으로 바꿉니다.
뒤 단계 Agent(자격 검토, RFP 분석, 작성, 검증)는 이 변환본을 입력으로 씁니다.

원칙
- 원본은 고치지 않습니다. 변환본마다 원본 경로, SHA-256, 변환 방식, 품질을 머리말에 남깁니다.
- 병합 셀을 풀어 표의 열 수를 맞춥니다. 세로 병합은 값을 복제하고, 가로 병합은 첫 칸에만 둡니다.
- 변환에 실패해도 멈추지 않고 `failed`로 기록한 뒤 원본 경로를 남깁니다.
- 숨김 시트·숨김 행/열, 스캔 PDF 추정, 빈 문서처럼 사람이 봐야 할 점은 경고로 드러냅니다.

사용법
    python agent/step02_doc_converter.py                 # data/ 전체 (data/converted 제외)
    python agent/step02_doc_converter.py data/01_예시공고  # 폴더나 파일 지정
    python agent/step02_doc_converter.py --force          # 바뀌지 않은 파일도 다시 변환

다른 Agent에서 쓰기
    from step02_doc_converter import convert_file
    markdown, meta = convert_file(Path("data/01_예시공고/제안요청서.hwpx"))
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import struct
import sys
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

PROJECT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT / "data"
DEFAULT_OUT = DATA_DIR / "converted"
MANIFEST_NAME = "_manifest.json"
MAX_ZIP_MEMBER = 200 * 1024 * 1024

# ---------------------------------------------------------------------------
# 공통 블록 모델: 문단(p), 표(table), 원시 줄(raw: 쪽 표시 등)
# ---------------------------------------------------------------------------


@dataclass
class Table:
    rows: list[list[str]]
    gaps: int = 0  # 어느 셀에도 덮이지 않은 칸 수 (표 구조가 깨졌을 가능성)
    caption: str = ""


@dataclass
class Result:
    blocks: list = field(default_factory=list)  # ("p", str) | ("raw", str) | ("table", Table)
    method: str = ""
    warnings: list[str] = field(default_factory=list)

    def p(self, text: str) -> None:
        text = text.strip()
        if text:
            self.blocks.append(("p", text))

    def raw(self, text: str) -> None:
        self.blocks.append(("raw", text))

    def table(self, t: Table) -> None:
        if t.rows:
            self.blocks.append(("table", t))


def build_grid(cells: list[dict], nrows: int, ncols: int) -> Table:
    """cells: {r, c, rs, cs, text}. 병합 범위의 모든 칸에 같은 값을 복제합니다."""
    for cell in cells:
        nrows = max(nrows, cell["r"] + cell["rs"])
        ncols = max(ncols, cell["c"] + cell["cs"])
    grid: list[list[str | None]] = [[None] * ncols for _ in range(nrows)]
    for cell in cells:
        # 세로 병합은 아래 행마다 값을 복제(행 단위로 읽어도 구분·영역이 남도록),
        # 가로 병합은 첫 칸에만 값을 두고 나머지는 비움(서식 표의 반복 노이즈 방지)
        for r in range(cell["r"], cell["r"] + cell["rs"]):
            for c in range(cell["c"], cell["c"] + cell["cs"]):
                if grid[r][c] is None:
                    grid[r][c] = cell["text"] if c == cell["c"] else ""
    gaps = sum(1 for row in grid for v in row if v is None)
    rows = [[v if v is not None else "" for v in row] for row in grid]
    rows = [row for row in rows if any(v.strip() for v in row)]
    return Table(rows=rows, gaps=gaps)


def flatten(blocks: list) -> str:
    """셀 안의 문단·중첩 표를 한 칸에 들어갈 문자열로 만듭니다."""
    parts = []
    for kind, val in blocks:
        if kind == "table":
            parts.append(" / ".join(" | ".join(c for c in row if c) for row in val.rows))
        elif kind == "p":
            parts.append(val)
    return "\n".join(p for p in parts if p.strip())


# ---------------------------------------------------------------------------
# HWPX (OWPML, ZIP + XML)
# ---------------------------------------------------------------------------


def _ln(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _hwpx_t(t: ET.Element) -> str:
    s = t.text or ""
    for ch in t:
        name = _ln(ch)
        if name == "tab":
            s += "\t"
        elif name == "lineBreak":
            s += "\n"
        s += ch.tail or ""
    return s


def _hwpx_para(p: ET.Element, out: list) -> None:
    buf: list[str] = []

    def flush():
        text = "".join(buf).strip()
        if text:
            out.append(("p", text))
        buf.clear()

    def walk(el: ET.Element):
        for ch in el:
            name = _ln(ch)
            if name == "t":
                buf.append(_hwpx_t(ch))
            elif name == "tbl":
                flush()
                out.append(("table", _hwpx_table(ch)))
            elif name == "pic":
                buf.append("[그림]")
            elif name == "p":
                flush()
                _hwpx_para(ch, out)
            elif name in ("linesegarray", "secPr"):
                continue
            else:
                walk(ch)

    walk(p)
    flush()


def _hwpx_table(tbl: ET.Element) -> Table:
    nrows = int(tbl.get("rowCnt", 0) or 0)
    ncols = int(tbl.get("colCnt", 0) or 0)
    cells = []
    caption = ""
    for ch in tbl:
        if _ln(ch) == "caption":
            tmp: list = []
            for p in ch.iter():
                if _ln(p) == "p":
                    _hwpx_para(p, tmp)
                    break
            caption = flatten(tmp)
        if _ln(ch) != "tr":
            continue
        for tc in ch:
            if _ln(tc) != "tc":
                continue
            addr = span = None
            tmp = []
            for part in tc:
                name = _ln(part)
                if name == "cellAddr":
                    addr = part
                elif name == "cellSpan":
                    span = part
                elif name == "subList":
                    for p in part:
                        if _ln(p) == "p":
                            _hwpx_para(p, tmp)
            if addr is None:
                continue
            cells.append({
                "r": int(addr.get("rowAddr", 0)),
                "c": int(addr.get("colAddr", 0)),
                "rs": max(1, int(span.get("rowSpan", 1))) if span is not None else 1,
                "cs": max(1, int(span.get("colSpan", 1))) if span is not None else 1,
                "text": flatten(tmp),
            })
    t = build_grid(cells, nrows, ncols)
    t.caption = caption
    return t


def convert_hwpx(path: Path) -> Result:
    res = Result(method="hwpx-xml")
    with zipfile.ZipFile(path) as z:
        sections = sorted(
            (n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)),
            key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[-1]).group()),
        )
        if not sections:
            raise ValueError("HWPX 안에 본문(section)이 없습니다")
        for i, name in enumerate(sections):
            if len(sections) > 1:
                res.raw(f"<!-- section {i} -->")
            root = ET.fromstring(z.read(name))
            for p in root:
                if _ln(p) == "p":
                    _hwpx_para(p, res.blocks)
    return res


# ---------------------------------------------------------------------------
# HWP 5.x (OLE 복합 문서, 레코드 구조) — 외부 라이브러리 없이 직접 파싱
# ---------------------------------------------------------------------------

TAG_PARA_HEADER = 0x42
TAG_PARA_TEXT = 0x43
TAG_CTRL_HEADER = 0x47
TAG_LIST_HEADER = 0x48
TAG_SHAPE_COMPONENT_PICTURE = 0x55
TAG_TABLE = 0x4D

_EXT_CTRL = {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}  # 8 wchar
_INLINE_CTRL = {4, 5, 6, 7, 8, 9, 19, 20}  # 8 wchar


@dataclass
class _Rec:
    tag: int
    level: int
    data: bytes
    children: list = field(default_factory=list)


def _hwp_records(data: bytes) -> _Rec:
    root = _Rec(-1, -1, b"")
    stack = [root]
    i = 0
    while i + 4 <= len(data):
        (h,) = struct.unpack_from("<I", data, i)
        i += 4
        tag, level, size = h & 0x3FF, (h >> 10) & 0x3FF, (h >> 20) & 0xFFF
        if size == 0xFFF:
            (size,) = struct.unpack_from("<I", data, i)
            i += 4
        rec = _Rec(tag, level, data[i:i + size])
        i += size
        while stack[-1].level >= level:
            stack.pop()
        stack[-1].children.append(rec)
        stack.append(rec)
    return root


def _hwp_para_text(data: bytes) -> str:
    n = len(data) // 2
    units = struct.unpack(f"<{n}H", data[: n * 2])
    out: list[int] = []
    i = 0
    while i < n:
        c = units[i]
        if c < 32:
            if c in _EXT_CTRL or c in _INLINE_CTRL:
                if c == 9:
                    out.append(9)
                i += 8
                continue
            if c == 10:
                out.append(10)
            elif c in (30, 31):
                out.append(32)
            elif c == 24:
                out.append(ord("-"))
            i += 1
            continue
        out.append(c)
        i += 1
    return struct.pack(f"<{len(out)}H", *out).decode("utf-16-le", errors="replace")


def _ctrl_id(rec: _Rec) -> str:
    return rec.data[:4][::-1].decode("latin-1") if len(rec.data) >= 4 else ""


def _find_paras(node: _Rec):
    for ch in node.children:
        if ch.tag == TAG_PARA_HEADER:
            yield ch
        else:
            yield from _find_paras(ch)


def _has_picture(node: _Rec) -> bool:
    return any(ch.tag == TAG_SHAPE_COMPONENT_PICTURE or _has_picture(ch) for ch in node.children)


def _hwp_para(para: _Rec, out: list) -> None:
    text = "".join(_hwp_para_text(ch.data) for ch in para.children if ch.tag == TAG_PARA_TEXT).strip()
    if text:
        out.append(("p", text))
    for ch in para.children:
        if ch.tag != TAG_CTRL_HEADER:
            continue
        if _ctrl_id(ch) == "tbl ":
            out.append(("table", _hwp_table(ch)))
        else:
            if _has_picture(ch):
                out.append(("p", "[그림]"))
            for sub in _find_paras(ch):
                _hwp_para(sub, out)


def _hwp_cell_addr(data: bytes, nrows: int, ncols: int):
    for off in (8, 6):
        if len(data) >= off + 8:
            c, r, cs, rs = struct.unpack_from("<4H", data, off)
            if r < max(nrows, 1) and c < max(ncols, 1) and 1 <= cs <= max(ncols, 1) and 1 <= rs <= max(nrows, 1):
                return r, c, rs, cs
    return None


def _hwp_table(ctrl: _Rec) -> Table:
    nrows = ncols = 0
    seen_table = False
    cells: list[dict] = []
    caption_blocks: list = []
    current = None
    bad = 0
    for ch in ctrl.children:
        if ch.tag == TAG_TABLE:
            if len(ch.data) >= 8:
                nrows, ncols = struct.unpack_from("<2H", ch.data, 4)
            seen_table = True
        elif ch.tag == TAG_LIST_HEADER:
            paras = list(_find_paras(ch))
            if not seen_table:  # 표 레코드 앞의 리스트 헤더는 캡션
                for p in paras:
                    _hwp_para(p, caption_blocks)
                current = None
                continue
            addr = _hwp_cell_addr(ch.data, nrows, ncols)
            if addr is None:
                bad += 1
                current = None
                continue
            r, c, rs, cs = addr
            current = {"r": r, "c": c, "rs": rs, "cs": cs, "paras": paras}
            cells.append(current)
        elif ch.tag == TAG_PARA_HEADER and current is not None:
            current["paras"].append(ch)
    for cell in cells:
        tmp: list = []
        for p in cell.pop("paras"):
            _hwp_para(p, tmp)
        cell["text"] = flatten(tmp)
    t = build_grid(cells, nrows, ncols)
    t.gaps += bad
    t.caption = flatten(caption_blocks)
    return t


def convert_hwp(path: Path) -> Result:
    import olefile

    res = Result(method="hwp5-record")
    ole = olefile.OleFileIO(str(path))
    try:
        header = ole.openstream("FileHeader").read()
        if not header.startswith(b"HWP Document File"):
            raise ValueError("HWP 서명이 없습니다")
        (flags,) = struct.unpack_from("<I", header, 36)
        if flags & 0x2:
            raise ValueError("암호가 걸린 HWP입니다. 암호를 푼 파일이나 PDF로 다시 올려 주세요")
        if flags & 0x4:
            raise ValueError("배포용(읽기 전용) HWP입니다. 한글에서 PDF로 저장해 다시 올려 주세요")
        compressed = bool(flags & 0x1)
        sections = sorted(
            (e for e in ole.listdir() if len(e) == 2 and e[0] == "BodyText" and e[1].startswith("Section")),
            key=lambda e: int(e[1][7:] or 0),
        )
        if not sections:
            raise ValueError("HWP 안에 본문(BodyText)이 없습니다")
        for i, entry in enumerate(sections):
            data = ole.openstream(entry).read()
            if compressed:
                data = zlib.decompress(data, -15)
            if len(sections) > 1:
                res.raw(f"<!-- section {i} -->")
            root = _hwp_records(data)
            for para in root.children:
                if para.tag == TAG_PARA_HEADER:
                    _hwp_para(para, res.blocks)
    finally:
        ole.close()
    return res


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def convert_pdf(path: Path) -> Result:
    import pdfplumber

    res = Result(method="pdfplumber")
    empty_pages = []
    with pdfplumber.open(str(path)) as pdf:
        for no, page in enumerate(pdf.pages, 1):
            res.raw(f"<!-- page {no} -->")
            # 기울어진 글자(대각선 워터마크 등)는 본문이 아니므로 뺌
            page = page.filter(lambda o: o.get("object_type") != "char" or (
                o.get("upright", True) and abs(o.get("matrix", (1, 0, 0, 1))[1]) < 0.01
                and abs(o.get("matrix", (1, 0, 0, 1))[2]) < 0.01))
            if not page.chars:
                empty_pages.append(no)
                continue
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]

            def outside(obj, boxes=boxes):
                if "x0" not in obj:
                    return True
                cx = (obj["x0"] + obj["x1"]) / 2
                cy = (obj["top"] + obj["bottom"]) / 2
                return not any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes)

            items = []
            prev = None  # 줄 간격이 좁고 글꼴이 같은 줄은 한 문단으로 이어 붙임
            for line in page.filter(outside).extract_text_lines():
                font = (line["chars"][0].get("fontname"), round(line["chars"][0].get("size", 0), 1)) if line["chars"] else None
                height = line["bottom"] - line["top"]
                if (prev is not None and font == prev["font"]
                        and line["top"] - prev["bottom"] < height * 0.6
                        and not re.search(r"[.。:]$", prev["text"])):
                    prev["text"] += " " + line["text"]
                    prev["bottom"] = line["bottom"]
                    continue
                prev = {"top": line["top"], "bottom": line["bottom"], "font": font, "text": line["text"]}
                items.append((line["top"], prev))
            items = [(top, ("p", d["text"])) for top, d in items]
            for t in tables:
                rows = [[(c or "").strip() for c in row] for row in t.extract()]
                rows = [r for r in rows if any(r)]
                items.append((t.bbox[1], ("table", Table(rows=rows))))
            for _, block in sorted(items, key=lambda x: x[0]):
                if block[0] == "p":
                    res.p(block[1])
                else:
                    res.table(block[1])
    if empty_pages:
        res.warnings.append(f"글자가 없는 쪽 {empty_pages}: 스캔 이미지로 보입니다. OCR이나 원본 확인이 필요합니다")
    return res


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def convert_docx(path: Path) -> Result:
    import docx
    from docx.table import Table as DocxTable
    from docx.text.paragraph import Paragraph

    res = Result(method="python-docx")
    doc = docx.Document(str(path))
    for el in doc.element.body.iterchildren():
        name = el.tag.rsplit("}", 1)[-1]
        if name == "p":
            para = Paragraph(el, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name or "") if para.style is not None else ""
            m = re.match(r"(?:Heading|제목)\s*(\d)", style)
            if m:
                res.p("#" * min(int(m.group(1)) + 1, 6) + " " + text)
            elif style.lower().startswith("list"):
                res.p("- " + text)
            else:
                res.p(text)
        elif name == "tbl":
            tbl = DocxTable(el, doc)
            nrows, ncols = len(tbl.rows), len(tbl.columns)
            rows = []
            for r in range(nrows):
                row = []
                for c in range(ncols):
                    try:
                        row.append(tbl.cell(r, c).text.strip())
                    except IndexError:
                        row.append("")
                rows.append(row)
            res.table(Table(rows=[r for r in rows if any(r)]))
    return res


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------


def _xl_value(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def convert_xlsx(path: Path) -> Result:
    import openpyxl
    from openpyxl.utils import get_column_letter

    res = Result(method="openpyxl")
    wb = openpyxl.load_workbook(str(path), data_only=True)
    wbf = openpyxl.load_workbook(str(path), data_only=False)
    for ws in wb.worksheets:
        wsf = wbf[ws.title]
        hidden = ws.sheet_state != "visible"
        res.p(f"## 시트: {ws.title}" + (" (숨김 시트)" if hidden else ""))
        if hidden:
            res.warnings.append(f"숨김 시트 '{ws.title}'가 있습니다")
        nrows, ncols = ws.max_row, ws.max_column
        grid = [[_xl_value(ws.cell(r, c).value) for c in range(1, ncols + 1)] for r in range(1, nrows + 1)]
        for rng in ws.merged_cells.ranges:
            v = grid[rng.min_row - 1][rng.min_col - 1]
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    grid[r - 1][c - 1] = v
        no_cache = [
            f"{get_column_letter(c)}{r}"
            for r in range(1, nrows + 1)
            for c in range(1, ncols + 1)
            if wsf.cell(r, c).data_type == "f" and ws.cell(r, c).value is None
        ]
        if no_cache:
            res.warnings.append(f"'{ws.title}' 수식 결과값이 저장되지 않은 셀 {no_cache[:10]}: 엑셀에서 열어 저장 후 다시 변환하세요")
        formulas = sum(1 for row in wsf.iter_rows() for c in row if c.data_type == "f")
        hidden_rows = [r for r in range(1, nrows + 1) if ws.row_dimensions[r].hidden]
        hidden_cols = [get_column_letter(c) for c in range(1, ncols + 1) if ws.column_dimensions[get_column_letter(c)].hidden]
        while grid and not any(grid[-1]):
            grid.pop()
        while grid and grid[0] and not any(row[-1] for row in grid):
            for row in grid:
                row.pop()
        if grid:
            res.table(Table(rows=[row for row in grid if any(row)]))
        notes = []
        if hidden_rows:
            notes.append(f"숨김 행: {hidden_rows}")
            res.warnings.append(f"'{ws.title}' 숨김 행 {hidden_rows}")
        if hidden_cols:
            notes.append(f"숨김 열: {hidden_cols}")
            res.warnings.append(f"'{ws.title}' 숨김 열 {hidden_cols}")
        if formulas:
            notes.append(f"수식 셀 {formulas}개 (저장된 결과값으로 표시)")
        if notes:
            res.raw("> " + " · ".join(notes))
    return res


# ---------------------------------------------------------------------------
# TXT
# ---------------------------------------------------------------------------


def _decode_text(b: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "cp949"):
        try:
            return b.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", errors="replace"), "utf-8(replace)"


def convert_txt(path: Path) -> Result:
    text, enc = _decode_text(path.read_bytes())
    res = Result(method=f"text-{enc}")
    for chunk in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        lines = [ln.rstrip() for ln in chunk.split("\n") if ln.strip()]
        if lines:
            res.blocks.append(("p", "  \n".join(lines)))
    return res


# ---------------------------------------------------------------------------
# 형식 판별 (확장자가 아니라 파일 서명으로)
# ---------------------------------------------------------------------------


def detect_format(path: Path) -> str:
    head = path.read_bytes()[:512]
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        try:
            import olefile

            with olefile.OleFileIO(str(path)) as ole:
                if ole.exists("FileHeader") and ole.openstream("FileHeader").read(17) == b"HWP Document File":
                    return "hwp"
        except Exception:
            pass
        return "ole-unknown"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                if "mimetype" in names and z.read("mimetype").strip() == b"application/hwp+zip":
                    return "hwpx"
                if "word/document.xml" in names:
                    return "docx"
                if "xl/workbook.xml" in names:
                    return "xlsx"
                if any(n.startswith("Contents/section") for n in names):
                    return "hwpx"
        except zipfile.BadZipFile:
            return "unknown"
        return "zip"
    low = head.lstrip().lower()
    if low.startswith(b"<!doctype html") or low.startswith(b"<html"):
        return "html"
    if path.suffix.lower() in (".txt", ".md", ".csv"):
        return "txt"
    return "unknown"


CONVERTERS = {
    "hwpx": convert_hwpx,
    "hwp": convert_hwp,
    "pdf": convert_pdf,
    "docx": convert_docx,
    "xlsx": convert_xlsx,
    "txt": convert_txt,
}


# ---------------------------------------------------------------------------
# Markdown 출력과 품질 점검
# ---------------------------------------------------------------------------


_PUA = re.compile("[\ue000-\uf8ff\U000f0000-\U0010ffff]")  # 한글 문서의 사용자 정의 기호(글머리표 등)


def _clean(s: str) -> str:
    return _PUA.sub("•", s)


def _md_cell(s: str) -> str:
    return _clean(s).replace("|", "\\|").replace("\r", "").replace("\n", "<br>").strip()


def render(res: Result) -> str:
    out = []
    for kind, val in res.blocks:
        if kind == "p":
            out.append(_clean(val))
        elif kind == "raw":
            out.append(val)
        elif kind == "table":
            if val.caption:
                out.append(f"*{_clean(val.caption)}*")
            # 칸이 하나뿐인 줄로만 된 표(제목 상자, 안내 상자)는 문단으로 씀
            if all(sum(1 for c in r if c.strip()) <= 1 for r in val.rows):
                out.extend(_clean(next((c for c in r if c.strip()), "")) for r in val.rows)
                continue
            ncols = max(len(r) for r in val.rows)
            rows = [r + [""] * (ncols - len(r)) for r in val.rows]
            lines = ["| " + " | ".join(_md_cell(c) for c in rows[0]) + " |",
                     "|" + "---|" * ncols]
            lines += ["| " + " | ".join(_md_cell(c) for c in r) + " |" for r in rows[1:]]
            out.append("\n".join(lines))
    return "\n\n".join(out) + "\n"


def quality_check(res: Result, body: str) -> str:
    text_chars = len(re.sub(r"\s|<!--.*?-->|[|\-#>*]", "", body))
    if text_chars == 0:
        res.warnings.append("본문이 비어 있습니다. 스캔 이미지이거나 변환에 실패했을 수 있습니다")
        return "failed"
    if text_chars < 50:
        res.warnings.append(f"본문 글자가 {text_chars}자뿐입니다. 원본과 비교해 확인하세요")
    tables = [v for k, v in res.blocks if k == "table"]
    broken = [i for i, t in enumerate(tables, 1) if t.gaps]
    if broken:
        res.warnings.append(f"표 {broken}에 빈 칸 구조가 있습니다(병합 해석 실패 가능). 원본 표와 비교하세요")
    uneven = [i for i, t in enumerate(tables, 1) if len({len(r) for r in t.rows}) > 1]
    if uneven:
        res.warnings.append(f"표 {uneven}의 행마다 열 수가 다릅니다")
    if "\ufffd" in body:
        res.warnings.append("깨진 글자(�)가 있습니다. 인코딩을 확인하세요")
    return "warning" if res.warnings else "ok"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(PROJECT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def convert_file(path: Path) -> tuple[str, dict]:
    """파일 1개를 Markdown으로 바꿉니다. (markdown 본문, 메타데이터)를 돌려줍니다."""
    path = Path(path)
    fmt = detect_format(path)
    meta = {
        "source": _rel(path),
        "sha256": _sha256(path),
        "format": fmt,
        "method": "",
        "quality": "failed",
        "warnings": [],
        "converted_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    if fmt == "html":
        meta["warnings"].append("파일 대신 HTML 페이지(로그인·오류 화면 등)가 저장되어 있습니다. 다운로드 실패로 보입니다")
        return "", meta
    conv = CONVERTERS.get(fmt)
    if conv is None:
        meta["warnings"].append(f"지원하지 않는 형식입니다({fmt}). PDF로 바꿔 다시 올려 주세요")
        return "", meta
    try:
        res = conv(path)
    except Exception as e:  # 실패해도 다음 파일로 넘어가도록 기록만 함
        meta["warnings"].append(f"변환 실패: {type(e).__name__}: {e}")
        return "", meta
    body = render(res)
    meta["method"] = res.method
    meta["quality"] = quality_check(res, body)
    meta["warnings"] = res.warnings
    return body, meta


def _front_matter(meta: dict) -> str:
    lines = ["---"]
    for k in ("source", "sha256", "format", "method", "quality", "converted_at"):
        lines.append(f"{k}: {json.dumps(meta[k], ensure_ascii=False)}")
    lines.append("warnings:" + ("" if meta["warnings"] else " []"))
    lines += [f"  - {json.dumps(w, ensure_ascii=False)}" for w in meta["warnings"]]
    lines.append("---\n")
    return "\n".join(lines)


def _failed_body(meta: dict) -> str:
    return ("> **변환 실패** — 이 파일은 자동으로 읽지 못했습니다. 원본을 직접 확인하거나 PDF로 바꿔 다시 올려 주세요.\n>\n"
            f"> 원본: `{meta['source']}`\n")


# ---------------------------------------------------------------------------
# ZIP 풀기 (한글 파일명 복원, 경로 성분 제거)
# ---------------------------------------------------------------------------


def _zip_member_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not info.flag_bits & 0x800:  # UTF-8 플래그가 없으면 cp437로 읽힌 것 → cp949로 복원
        try:
            name = name.encode("cp437").decode("cp949")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return Path(name.replace("\\", "/")).name  # 경로 성분 제거: 폴더 밖으로 나가지 않게


def extract_zip(path: Path, dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            if info.is_dir() or info.file_size > MAX_ZIP_MEMBER:
                continue
            name = _zip_member_name(info)
            if not name or name.startswith("."):
                continue
            target = dest / name
            stem, n = target.stem, 1
            while target.exists():
                target = dest / f"{stem}_{n}{target.suffix}"
                n += 1
            target.write_bytes(z.read(info))
            files.append(target)
    return files


# ---------------------------------------------------------------------------
# 나라장터 첨부 다운로드 (STEP 01에서 수집한 공고 → data/files/<공고번호>-<차수>/)
# ---------------------------------------------------------------------------

FILES_DIR = DATA_DIR / "files"
MAX_DOWNLOAD = 100 * 1024 * 1024
ATTACH_SCHEMA = """
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bid_no TEXT, bid_ord TEXT, source TEXT, doc_div TEXT,
    file_name TEXT, url TEXT, local_path TEXT, size INTEGER, sha256 TEXT, status TEXT, error TEXT, fetched_at TEXT,
    UNIQUE(bid_no, bid_ord, url)
);
"""


def _safe_name(name: str, fallback: str) -> str:
    """경로 성분·금지 문자를 없앤 파일명(폴더 밖으로 나가거나 실행되지 않게)."""
    name = Path((name or "").replace("\\", "/")).name
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (name or fallback)[:150]


def attachment_list(client, bid_no: str, bid_ord: str, raw: dict) -> list[dict]:
    """첨부 4개 출처를 모아 URL 기준으로 중복을 없앱니다.
    ① 첨부파일정보조회 ② e발주 첨부(제안요청서·과업지시서가 주로 여기) ③ 혁신장터 최종 RFP ④ 공고 응답의 공고규격서URL1~10·표준공고서URL"""
    import html

    found: list[dict] = []

    def add(source, div, name, url):
        url = html.unescape((url or "").strip()).rstrip("<").strip()
        if url.startswith("http"):
            found.append({"source": source, "doc_div": div or "", "file_name": name or "", "url": url})

    calls = [
        ("첨부파일정보", "getBidPblancListInfoAtchFileInfo02", {"inqryDiv": 2, "bidNtceNo": bid_no, "bidNtceOrd": bid_ord, "bsnsDivCd": 5},
         ("docDivNm", "atchFileNm", "atchFileUrl")),
        ("e발주", "getBidPblancListInfoEorderAtchFileInfo02", {"inqryDiv": 2, "bidNtceNo": bid_no},
         ("eorderDocDivNm", "eorderAtchFileNm", "eorderAtchFileUrl")),
        ("혁신장터 최종RFP", "getBidPblancListPPIFnlRfpIssAtchFileInfo02", {"inqryDiv": 3, "bidNtceNo": bid_no},
         ("atchDocDivNm", "atchFileNm", "atchFileUrl")),
    ]
    errors = []
    for source, op, params, (fdiv, fname, furl) in calls:
        try:
            for it in client.fetch_all(op, params):
                if it.get("bidNtceOrd") and it["bidNtceOrd"] != bid_ord and source != "e발주":
                    continue
                add(source, it.get(fdiv), it.get(fname), it.get(furl))
        except Exception as e:  # 출처 하나가 실패해도 나머지는 계속
            errors.append(f"{source}: {client.redact(str(e))}")
    for i in range(1, 11):
        add("공고규격서", "공고규격서", raw.get(f"ntceSpecFileNm{i}"), raw.get(f"ntceSpecDocUrl{i}"))
    add("표준공고서", "표준공고서", "", raw.get("stdNtceDocUrl"))

    uniq, seen = [], set()
    for f in found:
        if f["url"] not in seen:
            seen.add(f["url"])
            uniq.append(f)
    return uniq, errors


def download(url: str, dest_dir: Path, name_hint: str, idx: int) -> dict:
    import urllib.parse
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (proposal-agent)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(MAX_DOWNLOAD + 1)
        cd = r.headers.get("Content-Disposition", "") or ""
        ctype = r.headers.get("Content-Type", "") or ""
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("100MB를 넘는 파일이라 받지 않았습니다")
    head = data[:512].lstrip().lower()
    if "text/html" in ctype or head.startswith(b"<!doctype html") or head.startswith(b"<html"):
        raise ValueError("파일 대신 HTML 페이지가 왔습니다(로그인·오류 화면 추정)")
    name = name_hint
    if not name:
        m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)', cd)
        if m:
            raw = m.group(1)
            try:
                name = urllib.parse.unquote(raw)
                if "�" in name or re.search(r"[\x80-\xff]", name):
                    name = raw.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                name = raw
    name = _safe_name(name, f"attachment_{idx}")
    target = dest_dir / name
    stem, n = target.stem, 1
    while target.exists() and target.read_bytes() != data:
        target = dest_dir / f"{stem}_{n}{target.suffix}"
        n += 1
    target.write_bytes(data)
    return {"local_path": target, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def fetch_notice_attachments(con, client, bid_no: str, bid_ord: str, raw: dict) -> dict:
    """공고 첨부를 받아 data/files/<공고번호>-<차수>/에 저장하고 attachments 표에 기록합니다."""
    import time

    con.executescript(ATTACH_SCHEMA)
    dest = FILES_DIR / f"{bid_no}-{bid_ord}"
    dest.mkdir(parents=True, exist_ok=True)
    items, errors = attachment_list(client, bid_no, bid_ord, raw)
    ok, failed = [], []
    ts = dt.datetime.now().isoformat(timespec="seconds")
    for i, it in enumerate(items, 1):
        prev = con.execute("SELECT * FROM attachments WHERE bid_no=? AND bid_ord=? AND url=?", (bid_no, bid_ord, it["url"])).fetchone()
        if prev and prev["status"] == "ok" and prev["local_path"] and (PROJECT / prev["local_path"]).exists():
            ok.append(dict(prev))
            continue
        rec = {**it, "bid_no": bid_no, "bid_ord": bid_ord, "fetched_at": ts, "local_path": None, "size": None,
               "sha256": None, "status": "failed", "error": None}
        try:
            got = download(it["url"], dest, it["file_name"], i)
            rec.update(local_path=_rel(got["local_path"]), size=got["size"], sha256=got["sha256"], status="ok")
            ok.append(rec)
        except Exception as e:
            rec["error"] = f"{type(e).__name__}: {e}"
            failed.append(rec)
        cols = list(rec)
        con.execute(f"INSERT OR REPLACE INTO attachments({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    [rec[c] for c in cols])
        time.sleep(0.3)
    con.commit()
    return {"folder": dest, "listed": len(items), "ok": ok, "failed": failed, "errors": errors}


# ---------------------------------------------------------------------------
# 일괄 실행
# ---------------------------------------------------------------------------


def _iter_inputs(paths: list[Path], out_dir: Path):
    for p in paths:
        p = p.resolve()
        if p.is_file():
            yield p
        elif p.is_dir():
            for f in sorted(p.rglob("*")):
                if not f.is_file() or f.name.startswith((".", "~$")):
                    continue
                if out_dir in f.parents:
                    continue
                yield f


def _out_path(src: Path, out_dir: Path) -> Path:
    src = src.resolve()
    for base in (out_dir / "_unzipped", DATA_DIR):
        try:
            rel = src.relative_to(base)
            break
        except ValueError:
            continue
    else:
        rel = Path(src.name)
    return out_dir / rel.parent / (rel.name + ".md")


def run(paths: list[Path], out_dir: Path, force: bool = False) -> list[dict]:
    out_dir = out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / MANIFEST_NAME
    old = {}
    if manifest_path.exists():
        old = {e["source"]: e for e in json.loads(manifest_path.read_text(encoding="utf-8")).get("files", [])}

    entries = []
    queue = list(_iter_inputs(paths, out_dir))
    while queue:
        src = queue.pop(0)
        target = _out_path(src, out_dir)
        rel = _rel(src)
        prev = old.get(rel)
        if not force and prev and target.exists() and prev.get("sha256") == _sha256(src):
            entries.append(prev)
            print(f"  [skip] {rel} (바뀌지 않음)")
            continue
        if detect_format(src) == "zip":
            dest = out_dir / "_unzipped" / src.relative_to(DATA_DIR).with_suffix("") if DATA_DIR in src.parents else out_dir / "_unzipped" / src.stem
            members = extract_zip(src, dest)
            entries.append({"source": rel, "sha256": _sha256(src), "format": "zip", "method": "unzip",
                            "quality": "ok", "warnings": [], "output": None,
                            "members": [_rel(m) for m in members],
                            "converted_at": dt.datetime.now().isoformat(timespec="seconds")})
            print(f"  [zip ] {rel} → {len(members)}개 파일")
            queue[0:0] = members
            continue
        body, meta = convert_file(src)
        if meta["quality"] == "failed" and not body:
            body = _failed_body(meta)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_front_matter(meta) + body, encoding="utf-8")
        meta["output"] = _rel(target)
        entries.append(meta)
        mark = {"ok": "ok  ", "warning": "warn", "failed": "FAIL"}[meta["quality"]]
        print(f"  [{mark}] {rel} ({meta['format']}, {meta['method'] or '-'})")
        for w in meta["warnings"]:
            print(f"         - {w}")

    merged = {**{k: v for k, v in old.items() if (PROJECT / k).exists()}, **{e["source"]: e for e in entries}}
    manifest_path.write_text(
        json.dumps({"updated_at": dt.datetime.now().isoformat(timespec="seconds"),
                    "files": sorted(merged.values(), key=lambda e: e["source"])},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return entries


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="STEP 02 문서 변환: HWP/HWPX/PDF/DOCX/XLSX/TXT/ZIP → Markdown")
    ap.add_argument("paths", nargs="*", type=Path, help="변환할 파일이나 폴더 (기본: data/)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="변환본 저장 폴더 (기본: data/converted)")
    ap.add_argument("--force", action="store_true", help="바뀌지 않은 파일도 다시 변환")
    args = ap.parse_args(argv)

    paths = args.paths or [DATA_DIR]
    print(f"변환 시작 → {_rel(args.out)}")
    entries = run(paths, args.out, args.force)
    counts = {q: sum(1 for e in entries if e["quality"] == q) for q in ("ok", "warning", "failed")}
    print(f"\n완료: {len(entries)}건 (정상 {counts['ok']}, 경고 {counts['warning']}, 실패 {counts['failed']})")
    print(f"목록: {_rel(args.out / MANIFEST_NAME)}")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
