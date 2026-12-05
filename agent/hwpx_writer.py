"""제안서 초안·통합본을 한글(HWPX) 파일로 만듭니다 — 담당자가 한글에서 바로 세부 내용을 쓸 수 있게.

서식(글꼴 · 쪽 크기 · 여백)은 이 순서로 고릅니다(발주처 양식 우선):
  1. 공고 첨부 중 '제안서 서식/양식' HWPX (data/files/<공고>/, 예시 공고는 data/01_예시공고/)
  2. 지난 최종 제안서 HWPX — 웹앱에서 올린 최종본(data/finals/files/) → data/02_지난제안서/ (가장 최근 것)
  3. 둘 다 없으면 이 모듈의 기본 서식(함초롬바탕, A4)
서식 파일의 본문 · 그림 · 머리말/꼬리말 · 작성자 정보는 가져오지 않습니다(글자 모양 · 문단 모양 · 쪽 설정만).
발주처 서식이 HWP(옛 형식)뿐이면 그 파일 이름을 알려 주고 2번 서식을 씁니다.

마크다운 → 한글:
  # 제목 · ## 큰 목차 · ### 작은 목차 · > 안내(회색) · - 항목(○) · '  - ' 하위 항목(-) · | 표 |
  [작성할 내용: 안내] 줄 → 테두리 있는 '작성할 내용' 칸(안내 + 빈 줄). boxes="auto"면 칸이 없는 목차 끝에 칸을 하나 붙임
  {{db:키}}(못 채운 회사 숫자) · [작성] · [확인 필요: …] → 빨간 굵은 글씨(놓치지 않게)

사용법(시험용)
    python agent/hwpx_writer.py <입력.md> <출력.hwpx> [--template 서식.hwpx] [--font 11] [--auto-boxes]
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import step02_doc_converter as conv  # noqa: E402

FINALS_FILES = conv.DATA_DIR / "finals" / "files"        # 웹앱에서 올린 최종 제안서(서버가 Storage에서 받아 둠)
PAST_DIR = conv.DATA_DIR / "02_지난제안서"
FORM_RX = re.compile(r"제안서?.{0,12}(서식|양식)|(서식|양식).{0,12}제안서?")
MARK_RX = re.compile(r"(\{\{db:[^}]+\}\}|\[작성\]|\[확인 필요[^\]]*\]|\[작성할 내용[^\]]*\])")
BOX_RX = re.compile(r"^\s*(?:[-*]\s+)?\[작성할 내용(?::\s*(.*?))?\]\s*$")
NS_HC = 'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core"'


# ---------------------------------------------------------------------------
# 서식 고르기
# ---------------------------------------------------------------------------

def notice_dirs(notice_id: str) -> list[Path]:
    ds = [conv.FILES_DIR / notice_id]
    if notice_id == "01_예시공고":
        ds.append(conv.DATA_DIR / "01_예시공고")
    return [d for d in ds if d.is_dir()]


def pick_template(notice_id: str) -> dict:
    """{'path': Path|None, 'kind': '발주처 양식'|'지난 최종본'|'기본 서식', 'note': str}"""
    forms = [p for d in notice_dirs(notice_id) for p in sorted(d.iterdir()) if p.is_file() and FORM_RX.search(p.stem)]
    hwpx = [p for p in forms if p.suffix.lower() == ".hwpx" and _usable(p)]
    if hwpx:
        return {"path": hwpx[0], "kind": "발주처 양식", "note": f"공고 첨부 '{hwpx[0].name}'의 글꼴·쪽 설정을 썼습니다. 서식 속 표(표지·요약표 등)는 한글에서 옮겨 붙이세요."}
    note = ""
    old = [p for p in forms if p.suffix.lower() == ".hwp"]
    if old:
        note = f"발주처 서식 '{old[0].name}'은 HWP(옛 형식)라 서식으로 쓰지 못했습니다. 한글에서 열어 표지·요약표를 옮겨 붙이세요. "
    past = sorted([p for d in (FINALS_FILES, PAST_DIR) if d.is_dir() for p in d.rglob("*.hwpx") if _usable(p)],
                  key=lambda p: p.stat().st_mtime, reverse=True)
    if past:
        return {"path": past[0], "kind": "지난 최종본", "note": note + f"지난 최종본 '{past[0].name}'의 글꼴·쪽 설정을 썼습니다(본문은 가져오지 않음)."}
    return {"path": None, "kind": "기본 서식", "note": note + "서식으로 쓸 HWPX가 없어 기본 서식(함초롬바탕, A4)을 썼습니다."}


def _usable(p: Path) -> bool:
    try:
        with zipfile.ZipFile(p) as z:
            names = set(z.namelist())
            return "Contents/header.xml" in names and "Contents/section0.xml" in names
    except (zipfile.BadZipFile, OSError):
        return False


# ---------------------------------------------------------------------------
# 기본 서식(서식 HWPX가 없을 때)
# ---------------------------------------------------------------------------

_LANGS = ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER")
_ALL7 = lambda v: " ".join(f'{k}="{v}"' for k in ("hangul", "latin", "hanja", "japanese", "other", "symbol", "user"))  # noqa: E731
BASE_HEADER = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
    '<hh:head xmlns:hh="http://www.hancom.co.kr/hwpml/2011/head" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
    'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" version="1.4" secCnt="1">'
    '<hh:beginNum page="1" footnote="1" endnote="1" pic="1" tbl="1" equation="1"/><hh:refList>'
    '<hh:fontfaces itemCnt="7">' + "".join(
        f'<hh:fontface lang="{lang}" fontCnt="1"><hh:font id="0" face="함초롬바탕" type="TTF" isEmbedded="0"/></hh:fontface>' for lang in _LANGS) +
    '</hh:fontfaces>'
    '<hh:borderFills itemCnt="1"><hh:borderFill id="1" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
    '<hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
    '<hh:leftBorder type="NONE" width="0.1 mm" color="#000000"/><hh:rightBorder type="NONE" width="0.1 mm" color="#000000"/>'
    '<hh:topBorder type="NONE" width="0.1 mm" color="#000000"/><hh:bottomBorder type="NONE" width="0.1 mm" color="#000000"/>'
    '</hh:borderFill></hh:borderFills>'
    '<hh:charProperties itemCnt="1"><hh:charPr id="0" height="1100" textColor="#000000" shadeColor="none" useFontSpace="0" useKerning="0" symMark="NONE" borderFillIDRef="1">'
    f'<hh:fontRef {_ALL7(0)}/><hh:ratio {_ALL7(100)}/><hh:spacing {_ALL7(0)}/><hh:relSz {_ALL7(100)}/><hh:offset {_ALL7(0)}/>'
    '</hh:charPr></hh:charProperties>'
    '<hh:tabProperties itemCnt="1"><hh:tabPr id="0" autoTabLeft="0" autoTabRight="0"/></hh:tabProperties>'
    '<hh:paraProperties itemCnt="1"><hh:paraPr id="0" tabPrIDRef="0" condense="0" fontLineHeight="0" snapToGrid="0" suppressLineNumbers="0" checked="0" textDir="AUTO">'
    '<hh:align horizontal="JUSTIFY" vertical="BASELINE"/><hh:heading type="NONE" idRef="0" level="0"/>'
    '<hh:breakSetting breakLatinWord="KEEP_WORD" breakNonLatinWord="KEEP_WORD" widowOrphan="0" keepWithNext="0" keepLines="0" pageBreakBefore="0" lineWrap="BREAK"/>'
    '<hh:autoSpacing eAsianEng="0" eAsianNum="0"/>'
    '<hh:margin><hc:intent value="0" unit="HWPUNIT"/><hc:left value="0" unit="HWPUNIT"/><hc:right value="0" unit="HWPUNIT"/>'
    '<hc:prev value="0" unit="HWPUNIT"/><hc:next value="0" unit="HWPUNIT"/></hh:margin>'
    '<hh:lineSpacing type="PERCENT" value="160"/>'
    '<hh:border borderFillIDRef="1" offsetLeft="0" offsetRight="0" offsetTop="0" offsetBottom="0" connect="0" ignoreMargin="0"/>'
    '</hh:paraPr></hh:paraProperties>'
    '<hh:styles itemCnt="1"><hh:style id="0" type="PARA" name="바탕글" engName="Normal" paraPrIDRef="0" charPrIDRef="0" nextStyleIDRef="0" langID="1042" lockForm="0"/></hh:styles>'
    '</hh:refList><hh:compatibleDocument targetProgram="HWP201X"><hh:layoutCompatibility/></hh:compatibleDocument></hh:head>'
)
BASE_SECTION_ROOT = ('<hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" '
                     'xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core">')
BASE_SECPR = (
    '<hp:secPr id="" textDirection="HORIZONTAL" spaceColumns="1134" tabStop="8000" outlineShapeIDRef="0" memoShapeIDRef="0" textVerticalWidthHead="0" masterPageCnt="0">'
    '<hp:grid lineGrid="0" charGrid="0" wonggojiFormat="0"/><hp:startNum pageStartsOn="BOTH" page="0" pic="0" tbl="0" equation="0"/>'
    '<hp:visibility hideFirstHeader="0" hideFirstFooter="0" hideFirstMasterPage="0" border="SHOW_ALL" fill="SHOW_ALL" hideFirstPageNum="0" hideFirstEmptyLine="0" showLineNumber="0"/>'
    '<hp:pagePr landscape="WIDELY" width="59528" height="84188" gutterType="LEFT_ONLY">'
    '<hp:margin header="4252" footer="4252" gutter="0" left="5669" right="5669" top="4252" bottom="4252"/></hp:pagePr>'
    '</hp:secPr>'
)
PAGE_NUM = '<hp:ctrl><hp:pageNum pos="BOTTOM_CENTER" formatType="DIGIT" sideChar="-"/></hp:ctrl>'
COL_PR = '<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" sameSz="1" sameGap="0"/></hp:ctrl>'


# ---------------------------------------------------------------------------
# 작성기
# ---------------------------------------------------------------------------

class HwpxDoc:
    """서식 HWPX의 header(글자·문단 모양)와 쪽 설정 위에 새 본문을 씁니다."""

    def __init__(self, template: Path | None = None, font_pt: int = 11):
        self.font_pt = font_pt
        if template:
            with zipfile.ZipFile(template) as z:
                header = z.read("Contents/header.xml").decode("utf-8")
                section = z.read("Contents/section0.xml").decode("utf-8")
                self.version_xml = z.read("version.xml") if "version.xml" in z.namelist() else None
            self.header = self._clean_header(header)
            root = re.search(r"<hs:sec\b[^>]*>", section)
            self.section_root = root.group(0) if root else BASE_SECTION_ROOT
            sec = re.search(r"<hp:secPr\b.*?</hp:secPr>", section, re.S)
            self.secpr = self._clean_secpr(sec.group(0)) if sec else BASE_SECPR
            first = section[sec.end():sec.end() + 4000] if sec else ""
            col = re.search(r"<hp:ctrl><hp:colPr\b[^>]*/></hp:ctrl>", first)
            self.ctrls = (col.group(0) if col else COL_PR) + PAGE_NUM
        else:
            self.header, self.section_root, self.secpr, self.ctrls, self.version_xml = BASE_HEADER, BASE_SECTION_ROOT, BASE_SECPR, COL_PR + PAGE_NUM, None
        pp = re.search(r'<hp:pagePr\b[^>]*\bwidth="(\d+)"', self.secpr)
        mg = re.search(r'<hp:margin\b[^>]*\bleft="(\d+)"[^>]*\bright="(\d+)"', self.secpr)
        self.text_width = (int(pp.group(1)) if pp else 59528) - (int(mg.group(1)) + int(mg.group(2)) if mg else 11338)
        self.body: list[str] = []
        self.plain: list[str] = []
        self._tbl = 1000
        self._styles()

    # 서식 정리 ------------------------------------------------------------
    @staticmethod
    def _clean_header(h: str) -> str:
        h = re.sub(r"<hh:trackChangeAuthors\b.*?</hh:trackChangeAuthors>|<hh:trackChangeAuthors\b[^>]*/>", "", h, flags=re.S)   # 고친 사람 이름
        h = re.sub(r"<hh:trackChanges\b.*?</hh:trackChanges>|<hh:trackChanges\b[^>]*/>", "", h, flags=re.S)
        h = re.sub(r"<hh:memoProperties\b.*?</hh:memoProperties>", "", h, flags=re.S)
        h = re.sub(r'(<hh:head\b[^>]*\bsecCnt=")\d+', r"\g<1>1", h)
        if NS_HC not in h[:2000]:
            h = h.replace("<hh:head ", f"<hh:head {NS_HC} ", 1)
        return h

    @staticmethod
    def _clean_secpr(s: str) -> str:
        s = re.sub(r"<hp:masterPage\b[^>]*/>", "", s)            # 바탕쪽(서식 문서의 그림 · 글)은 가져오지 않음
        return re.sub(r'masterPageCnt="\d+"', 'masterPageCnt="0"', s)

    # header에 이 문서용 글자·문단·테두리 모양 추가 ---------------------------
    def _next_id(self, tag: str) -> int:
        ids = [int(x) for x in re.findall(rf'<hh:{tag} id="(\d+)"', self.header)]
        return max(ids, default=-1) + 1

    def _append(self, tag: str, group: str, xml: str) -> None:
        self.header = self.header.replace(f"</hh:{group}>", xml + f"</hh:{group}>", 1)
        self.header = re.sub(rf'(<hh:{group} itemCnt=")(\d+)', lambda m: m.group(1) + str(int(m.group(2)) + 1), self.header, count=1)

    def _char(self, base_id: int, pt: float, bold=False, color="#000000") -> int:
        src = re.search(rf'<hh:charPr id="{base_id}".*?</hh:charPr>', self.header, re.S) or re.search(r"<hh:charPr\b.*?</hh:charPr>", self.header, re.S)
        x = src.group(0)
        nid = self._next_id("charPr")
        x = re.sub(r'<hh:charPr id="\d+"', f'<hh:charPr id="{nid}"', x, count=1)
        x = re.sub(r'(<hh:charPr\b[^>]*\bheight=")\d+', rf"\g<1>{int(pt * 100)}", x, count=1)
        x = re.sub(r'(<hh:charPr\b[^>]*\btextColor=")[^"]*', rf"\g<1>{color}", x, count=1)
        x = re.sub(r"<hh:(bold|italic)\s*/>", "", x)
        if bold:
            x = re.sub(r"(<hh:offset\b[^>]*/>)", r"\1<hh:bold/>", x, count=1) if "<hh:offset" in x else x.replace("</hh:charPr>", "<hh:bold/></hh:charPr>")
        self._append("charPr", "charProperties", x)
        return nid

    def _para(self, align="JUSTIFY", left=0, prev=0, nxt=0, keep=False) -> int:
        src = re.search(r'<hh:paraPr id="0".*?</hh:paraPr>', self.header, re.S) or re.search(r"<hh:paraPr\b.*?</hh:paraPr>", self.header, re.S)
        x = src.group(0)
        nid = self._next_id("paraPr")
        x = re.sub(r'<hh:paraPr id="\d+"', f'<hh:paraPr id="{nid}"', x, count=1)
        x = re.sub(r'(<hh:align\b[^>]*\bhorizontal=")[A-Z_]+', rf"\g<1>{align}", x)
        x = re.sub(r"<hh:heading\b[^>]*/>", '<hh:heading type="NONE" idRef="0" level="0"/>', x)
        x = re.sub(r'(keepWithNext=")\d', rf"\g<1>{int(keep)}", x)
        x = re.sub(r'(pageBreakBefore=")\d', r"\g<1>0", x)
        for k, v in (("intent", 0), ("left", left), ("right", 0), ("prev", prev), ("next", nxt)):
            x = re.sub(rf'(<hc:{k} value=")-?\d+', rf"\g<1>{v}", x)
        self._append("paraPr", "paraProperties", x)
        return nid

    def _border(self, fill: str | None) -> int:
        nid = self._next_id("borderFill")
        side = lambda s: f'<hh:{s}Border type="SOLID" width="0.12 mm" color="#7F7F7F"/>'  # noqa: E731
        x = (f'<hh:borderFill id="{nid}" threeD="0" shadow="0" centerLine="NONE" breakCellSeparateLine="0">'
             '<hh:slash type="NONE" Crooked="0" isCounter="0"/><hh:backSlash type="NONE" Crooked="0" isCounter="0"/>'
             + "".join(side(s) for s in ("left", "right", "top", "bottom")) +
             '<hh:diagonal type="SOLID" width="0.1 mm" color="#000000"/>'
             + (f'<hc:fillBrush><hc:winBrush faceColor="{fill}" hatchColor="#000000" alpha="0"/></hc:fillBrush>' if fill else "") +
             "</hh:borderFill>")
        self._append("borderFill", "borderFills", x)
        return nid

    def _styles(self) -> None:
        f = self.font_pt
        head = re.search(r'<hh:style id="\d+" type="PARA" name="개요 1"[^>]*charPrIDRef="(\d+)"', self.header)
        hb = int(head.group(1)) if head else 0          # 큰 목차는 서식의 '개요 1' 글꼴을 따름
        self.C = {"title": self._char(hb, f + 9, True), "h1": self._char(hb, f + 5, True), "h2": self._char(hb, f + 2, True),
                  "body": self._char(0, f), "bold": self._char(0, f, True), "note": self._char(0, max(f - 1, 8), color="#595959"),
                  "mark": self._char(0, f, True, "#C00000"), "box": self._char(0, f, True, "#1F4E79"), "guide": self._char(0, max(f - 1, 8), color="#7F7F7F"),
                  "th": self._char(0, max(f - 1, 8), True), "td": self._char(0, max(f - 1, 8))}
        self.P = {"title": self._para("CENTER", nxt=1400), "h1": self._para(prev=1400, nxt=400, keep=True), "h2": self._para(prev=900, nxt=300, keep=True),
                  "body": self._para(nxt=200), "b1": self._para(left=1200, nxt=150), "b2": self._para(left=2400, nxt=100),
                  "note": self._para(left=600, nxt=150), "cell": self._para("LEFT"), "cellc": self._para("CENTER")}
        self.B = {"grid": self._border(None), "head": self._border("#E7EEF7"), "box": self._border("#F7F7F7")}

    # 본문 쓰기 -----------------------------------------------------------
    def _runs(self, text: str, base: str) -> str:
        out = []
        for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
            for j, seg in enumerate(MARK_RX.split(part)):
                if not seg:
                    continue
                cp = self.C["mark"] if j % 2 else (self.C["bold"] if i % 2 and base == "body" else self.C[base])
                out.append(f'<hp:run charPrIDRef="{cp}"><hp:t>{escape(seg)}</hp:t></hp:run>')
        return "".join(out) or f'<hp:run charPrIDRef="{self.C[base]}"><hp:t/></hp:run>'

    def _p(self, text: str, para: str, char: str) -> str:
        return f'<hp:p id="0" paraPrIDRef="{self.P[para]}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">{self._runs(text, char)}</hp:p>'

    def para(self, text: str, para="body", char="body") -> None:
        self.body.append(self._p(text, para, char))
        self.plain.append(re.sub(r"\*\*", "", text))

    def _table(self, rows: list[list[str]], widths: list[int], head: bool, fill_all: str | None = None) -> str:
        self._tbl += 1
        nr, nc = len(rows), len(widths)
        trs = []
        for r, row in enumerate(rows):
            tcs = []
            for c_, w in enumerate(widths):
                val = row[c_] if c_ < len(row) else ""
                is_head = head and r == 0
                bf = self.B[fill_all] if fill_all else (self.B["head"] if is_head else self.B["grid"])
                lines = val if isinstance(val, list) else [(val, "cellc" if is_head else "cell", "th" if is_head else "td")]
                ps = "".join(self._p(t, p, ch) for t, p, ch in lines)
                tcs.append(f'<hp:tc name="" header="{int(is_head)}" hasMargin="0" protect="0" editable="0" dirty="0" borderFillIDRef="{bf}">'
                           '<hp:subList id="" textDirection="HORIZONTAL" lineWrap="BREAK" vertAlign="CENTER" linkListIDRef="0" linkListNextIDRef="0" textWidth="0" textHeight="0" hasTextRef="0" hasNumRef="0">'
                           f'{ps}</hp:subList><hp:cellAddr colAddr="{c_}" rowAddr="{r}"/><hp:cellSpan colSpan="1" rowSpan="1"/>'
                           f'<hp:cellSz width="{w}" height="{1000 * len(lines)}"/><hp:cellMargin left="510" right="510" top="283" bottom="283"/></hp:tc>')
            trs.append("<hp:tr>" + "".join(tcs) + "</hp:tr>")
        tbl = (f'<hp:tbl id="{self._tbl}" zOrder="0" numberingType="TABLE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" '
               f'pageBreak="CELL" repeatHeader="{int(head)}" rowCnt="{nr}" colCnt="{nc}" cellSpacing="0" borderFillIDRef="{self.B["grid"]}" noAdjust="0">'
               f'<hp:sz width="{sum(widths)}" widthRelTo="ABSOLUTE" height="{1000 * nr}" heightRelTo="ABSOLUTE" protect="0"/>'
               '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
               '<hp:outMargin left="0" right="0" top="283" bottom="283"/><hp:inMargin left="510" right="510" top="141" bottom="141"/>'
               + "".join(trs) + "</hp:tbl>")
        return f'<hp:p id="0" paraPrIDRef="{self.P["body"]}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0"><hp:run charPrIDRef="{self.C["body"]}">{tbl}<hp:t/></hp:run></hp:p>'

    def table(self, rows: list[list[str]]) -> None:
        nc = max(len(r) for r in rows)
        lens = [max(4, max(len(r[i]) if i < len(r) else 0 for r in rows)) for i in range(nc)]
        lens = [min(x, 40) for x in lens]
        ws = [int(self.text_width * x / sum(lens)) for x in lens]
        self.body.append(self._table(rows, ws, head=True))
        self.plain += [" | ".join(r) for r in rows]

    def box(self, guide: str = "") -> None:
        """'작성할 내용' 칸: 안내 + 담당자가 쓸 빈 줄."""
        lines = [("✎ 작성할 내용", "cell", "box")]
        for g in [x.strip() for x in re.split(r"\s*/\s*|\n", guide or "") if x.strip()][:8]:
            lines.append(("· " + g, "cell", "guide"))
        lines += [("", "cell", "td")] * 3
        self.body.append(self._table([[lines]], [self.text_width], head=False, fill_all="box"))
        self.plain.append("[작성할 내용] " + (guide or ""))

    # 마크다운 → 본문 -------------------------------------------------------
    def from_markdown(self, md: str, boxes: str = "marked") -> None:
        lines, i = md.splitlines(), 0
        section_open, section_has_box = False, False

        def close_section():
            if boxes == "auto" and section_open and not section_has_box:
                self.box("이 목차의 세부 내용(근거 · 사례 · 일정)을 작성하세요")

        while i < len(lines):
            ln = lines[i].rstrip()
            if ln.startswith("|"):
                rows = []
                while i < len(lines) and lines[i].startswith("|"):
                    if not re.fullmatch(r"\|[\s:\-|]+\|", lines[i].strip()):
                        rows.append([x.strip() for x in lines[i].strip().strip("|").split("|")])
                    i += 1
                if rows:
                    self.table(rows)
                continue
            m = BOX_RX.match(ln)
            if m:
                self.box(m.group(1) or "")
                section_has_box = True
            elif ln.startswith("# "):
                self.para(ln[2:], "title", "title")
            elif ln.startswith("## "):
                close_section()
                self.para(ln[3:], "h1", "h1")
                section_open, section_has_box = True, False
            elif re.match(r"#{3,6} ", ln):
                close_section()
                self.para(re.sub(r"^#+\s+", "", ln), "h2", "h2")
                section_open, section_has_box = True, False
            elif ln.startswith(">"):
                self.para(ln.lstrip("> ").strip(), "note", "note")
            elif re.match(r"^\s{2,}[-*]\s+", ln):
                self.para("- " + re.sub(r"^\s*[-*]\s+", "", ln), "b2", "body")
            elif re.match(r"^[-*]\s+", ln):
                self.para("○ " + re.sub(r"^[-*]\s+", "", ln), "b1", "body")
            elif ln.strip():
                self.para(ln.strip(), "body", "body")
            i += 1
        close_section()

    # 저장 ----------------------------------------------------------------
    def save(self, path: Path, title: str = "") -> Path:
        first = (f'<hp:p id="0" paraPrIDRef="{self.P["body"]}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                 f'<hp:run charPrIDRef="{self.C["body"]}">{self.secpr}{self.ctrls}<hp:t/></hp:run></hp:p>')
        section = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>' + self.section_root + first + "".join(self.body) + "</hs:sec>"
        hpf = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
               '<opf:package xmlns:opf="http://www.idpf.org/2007/opf/" xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf" version="" unique-identifier="" id="">'
               f'<opf:metadata><opf:title>{escape(title)}</opf:title><opf:language>ko</opf:language>'
               '<opf:meta name="generator" content="proposal-agent hwpx_writer"/></opf:metadata>'
               '<opf:manifest><opf:item id="header" href="Contents/header.xml" media-type="application/xml"/>'
               '<opf:item id="section0" href="Contents/section0.xml" media-type="application/xml"/></opf:manifest>'
               '<opf:spine><opf:itemref idref="header" linear="yes"/><opf:itemref idref="section0" linear="yes"/></opf:spine></opf:package>')
        container = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
                     '<ocf:container xmlns:ocf="urn:oasis:names:tc:opendocument:xmlns:container" xmlns:hpf="http://www.hancom.co.kr/schema/2011/hpf">'
                     '<ocf:rootfiles><ocf:rootfile full-path="Contents/content.hpf" media-type="application/hwpml-package+xml"/></ocf:rootfiles></ocf:container>')
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with zipfile.ZipFile(tmp, "w") as z:
            z.writestr(zipfile.ZipInfo("mimetype"), "application/hwp+zip", compress_type=zipfile.ZIP_STORED)   # 첫 항목 · 압축 안 함
            if self.version_xml:
                z.writestr("version.xml", self.version_xml, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("Contents/content.hpf", hpf, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("Contents/header.xml", self.header, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("Contents/section0.xml", section, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("Preview/PrvText.txt", "\r\n".join(self.plain)[:1024], compress_type=zipfile.ZIP_DEFLATED)
        tmp.replace(path)
        return path


def write_md(md: str, path: Path, template: Path | None = None, font_pt: int = 11, boxes: str = "marked", title: str = "") -> Path:
    doc = HwpxDoc(template, font_pt)
    doc.from_markdown(md, boxes=boxes)
    if not title:
        m = re.search(r"^# (.+)$", md, re.M)
        title = m.group(1) if m else path.stem
    return doc.save(path, title)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="마크다운 → HWPX")
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--template", type=Path)
    ap.add_argument("--font", type=int, default=11)
    ap.add_argument("--auto-boxes", action="store_true")
    a = ap.parse_args(argv)
    p = write_md(a.src.read_text(encoding="utf-8"), a.out, a.template, a.font, "auto" if a.auto_boxes else "marked")
    print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
