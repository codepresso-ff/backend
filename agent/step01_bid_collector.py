"""STEP 01 · A01 공고 수집 Agent

나라장터 입찰공고정보서비스(조달청 OpenAPI)에서 용역 공고를 모아, 회사 사업에 맞는지 걸러
A(핵심)·B(검토)·C(참고) 등급과 우선순위를 매겨 저장합니다. 정정·취소·재공고도 추적합니다.

수집과 필터는 두 단계입니다(config/keywords.json).
  1단계 수집(넓게): 공고명 키워드 또는 공공조달분류명(예: 기타교육서비스)이 맞으면 모읍니다.
                  이름이 일반적인 공고('○○대학교 위탁 용역')도 분류로 잡기 위해서입니다.
  2단계 필터(좁게): 회사 사업 라인(AI 교육, 역량진단, AX 컨설팅, 이러닝, 인재양성 운영, 직무교육)과
                  맞춰 등급을 매기고 근거 단어를 남깁니다. 방과후·해외연수·행사 대행 등은 '제외됨'으로 보관합니다.

원칙
- 인증키는 .env(또는 환경변수 DATA_GO_KR_SERVICE_KEY)에만 둡니다. 화면·로그·오류 메시지·파일에
  키를 남기지 않습니다(자동으로 *** 처리).
- 인증키 발급일을 config/settings.json에 두고, 만료(기본 2년) 60·30·7일 전부터 실행할 때마다
  경고하고 알림함(data/notify/outbox.jsonl)에 알림을 한 번씩 남깁니다.
- 공고를 지우지 않습니다. 제외·취소·옛 차수는 상태와 변경 이력으로 남깁니다.
- 담당자가 수동 제외한 공고는 다시 수집해도 상태를 덮어쓰지 않습니다(취소공고만 예외).

사용법
    python agent/step01_bid_collector.py collect --daily      # 매일 08:00 작업: 전날 08:00 ~ 오늘 08:00
    python agent/step01_bid_collector.py collect --days 3     # 최근 3일 (수동)
    python agent/step01_bid_collector.py list --top 20        # 우선순위순 (기본 A·B, --grade C, --all)
    python agent/step01_bid_collector.py rescore              # 키워드를 고친 뒤 기존 공고 다시 분류
    python agent/step01_bid_collector.py exclude R26BK01234567 "SI 구축 사업"
    python agent/step01_bid_collector.py export               # data/output/step01_공고목록.csv (엑셀용)
    python agent/step01_bid_collector.py ping                 # 인증키·연결 확인
    python agent/step01_bid_collector.py key-status           # 인증키 만료일·남은 날
    python agent/step01_bid_collector.py key-renewed --date 2028-11-20   # 키 재발급 후 발급일 갱신
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from xml.etree import ElementTree as ET

PROJECT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT / "data"
SETTINGS_PATH = PROJECT / "config" / "settings.json"
KEYWORDS_PATH = PROJECT / "config" / "keywords.json"
ENV_PATH = PROJECT / ".env"
DB_PATH = DATA_DIR / "proposal.db"
OUTPUT_DIR = DATA_DIR / "output"
LOG_DIR = DATA_DIR / "logs"
OUTBOX = DATA_DIR / "notify" / "outbox.jsonl"

ENDPOINT = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02"
OP_SEARCH = "getBidPblancListInfoServcPPSSrch02"   # 나라장터검색조건 용역조회 (1=공고게시일시)
OP_LIST = "getBidPblancListInfoServc02"            # 용역조회 (1=등록일시, 2=공고번호, 3=변경일시)
MAX_DATES = 7  # 26.11.10부터 조회기간 최대 7일. 시각이 아니라 '날짜' 기준(시작일~종료일이 7개 날짜 이내)

ACTIVE = ("수집됨", "자격 검토 대기")
# 자격 검토 이후 단계: 다시 수집(정정공고)하거나 rescore해도 '수집됨'으로 되돌리지 않음
LATER = ("대표 검토 대기", "참여 확정", "작업 요청 완료", "보류", "불참", "기간 만료", "자동 분석 중", "분석 실패")
WATCH = ACTIVE + ("대표 검토 대기", "참여 확정", "작업 요청 완료", "보류")   # 정정 알림 대상
GRADE_NAME = {"A": "핵심", "B": "검토", "C": "참고"}
ERROR_HELP = {
    "03": "데이터 없음",
    "06": "날짜 형식 오류",
    "07": "입력 범위 초과(조회기간 7일, 한 페이지 결과 수 등을 확인)",
    "08": "필수 파라미터 누락",
    "10": "serviceKey 파라미터 없음",
    "11": "필수 파라미터 누락",
    "12": "서비스 URL 오류 또는 폐기된 서비스",
    "20": "활용 승인 전입니다. 공공데이터포털 활용신청 승인 상태를 확인하세요",
    "22": "일일 호출 한도 초과. 다음 실행에서 이어서 수집합니다",
    "30": "등록되지 않은 인증키. .env 값을 확인하세요(Encoding 키를 넣었다면 Decoding 키로 바꾸세요). 승인 직후 1~2시간은 이 오류가 날 수 있습니다",
    "31": "인증키 활용기간 만료. 공공데이터포털에서 활용 연장을 신청한 뒤 key-renewed로 발급일을 갱신하세요",
    "32": "등록되지 않은 IP·도메인",
}


# ---------------------------------------------------------------------------
# 설정과 인증키 (비밀 값은 .env에만)
# ---------------------------------------------------------------------------


def load_settings() -> dict:
    return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))


def load_keywords() -> dict:
    return json.loads(KEYWORDS_PATH.read_text(encoding="utf-8"))


def save_settings(s: dict) -> None:
    """api_key 값만 바꿉니다. 담당자가 손으로 정리한 나머지 설정 파일 모양은 그대로 둡니다."""
    text = SETTINGS_PATH.read_text(encoding="utf-8")
    for fld in ("issued_at", "fingerprint"):
        text = re.sub(rf'("{fld}"\s*:\s*)"[^"]*"', lambda mm: f'{mm.group(1)}"{s["api_key"][fld]}"', text, count=1)
    SETTINGS_PATH.write_text(text, encoding="utf-8")


def _read_env_file() -> dict:
    env = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def load_service_key() -> str:
    key = os.environ.get("DATA_GO_KR_SERVICE_KEY") or _read_env_file().get("DATA_GO_KR_SERVICE_KEY", "")
    if not key:
        raise SystemExit("인증키가 없습니다. .env 파일에 DATA_GO_KR_SERVICE_KEY=<Decoding 키>를 넣어 주세요(.env.example 참고)")
    if "%" in key:  # Encoding 키를 넣은 경우: 한 번 풀어서 이중 인코딩을 막음
        key = urllib.parse.unquote(key)
    return key


def key_fingerprint(key: str) -> str:
    """키를 식별만 하는 짧은 지문(키를 되돌릴 수 없음). 키가 바뀌었는지 알아보는 데 씁니다."""
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()[:12]


class Redactor:
    """출력·오류 메시지에서 인증키를 *** 로 가립니다."""

    def __init__(self, key: str):
        self.secrets = {key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key)}

    def __call__(self, text: str) -> str:
        for s in self.secrets:
            if s:
                text = text.replace(s, "***")
        return re.sub(r"(serviceKey=)[^&\s]+", r"\1***", text)


def _add_months(d: dt.date, months: int) -> dt.date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    last = [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return dt.date(y, m, min(d.day, last))


def notify(event_type: str, to: str, message: str, dedupe: str | None = None) -> bool:
    """공통 알림 모듈(notify/, 미구현)이 가져갈 알림함에 이벤트를 남깁니다. dedupe 키가 같으면 한 번만."""
    OUTBOX.parent.mkdir(parents=True, exist_ok=True)
    if dedupe and OUTBOX.exists():
        for line in OUTBOX.read_text(encoding="utf-8").splitlines():
            try:
                if json.loads(line).get("dedupe") == dedupe:
                    return False
            except json.JSONDecodeError:
                continue
    with OUTBOX.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "type": event_type,
                            "to": to, "message": message, "dedupe": dedupe}, ensure_ascii=False) + "\n")
    return True


def check_key_expiry(key: str | None = None, today: dt.date | None = None, quiet: bool = False) -> dict:
    """인증키 만료일을 계산하고, 알림 시점이면 경고·알림을 남깁니다. 다른 Agent도 불러 쓸 수 있습니다."""
    s = load_settings()
    ak = s.get("api_key", {})
    today = today or dt.date.today()
    issued = dt.date.fromisoformat(ak["issued_at"])
    expires = _add_months(issued, int(ak.get("valid_months", 24)))
    left = (expires - today).days
    info = {"issued_at": issued.isoformat(), "expires_at": expires.isoformat(), "days_left": left, "warning": ""}

    if key:
        fp = key_fingerprint(key)
        if not ak.get("fingerprint"):
            ak["fingerprint"] = fp
            save_settings(s)
        elif ak["fingerprint"] != fp:
            info["warning"] = ("인증키가 바뀌었는데 발급일은 그대로입니다. 새 키를 받았다면 "
                               "'key-renewed --date YYYY-MM-DD'로 발급일을 갱신하세요")

    thresholds = sorted(int(x) for x in ak.get("remind_days_before", [60, 30, 7]))
    if left < 0:
        info["warning"] = f"인증키 활용기간이 {expires}에 끝났습니다({-left}일 지남). 공공데이터포털에서 연장 신청하세요"
        notify("api_key_expired", "사업운영팀 공고 담당자", info["warning"], dedupe=f"api_key:{expires}:expired")
    else:
        hit = next((t for t in thresholds if left <= t), None)
        if hit is not None:
            info["warning"] = (f"인증키 만료 {left}일 전입니다(만료일 {expires}). "
                               "공공데이터포털 > 마이페이지 > 활용신청 현황에서 연장 신청하세요")
            notify("api_key_expiry", "사업운영팀 공고 담당자", info["warning"], dedupe=f"api_key:{expires}:{hit}")
    if info["warning"] and not quiet:
        print(f"⚠ {info['warning']}")
    return info


# ---------------------------------------------------------------------------
# API 클라이언트
# ---------------------------------------------------------------------------


class ApiError(Exception):
    def __init__(self, code: str, msg: str):
        self.code = code
        super().__init__(f"[{code}] {msg} — {ERROR_HELP.get(code, '')}".rstrip(" —"))


class G2BClient:
    def __init__(self, key: str, num_of_rows: int = 999, sleep: float = 0.1):
        self.key = key
        self.redact = Redactor(key)
        self.rows = num_of_rows
        self.sleep = sleep
        self.calls = 0

    def _get(self, op: str, params: dict) -> dict:
        q = {"serviceKey": self.key, "type": "json", **params}
        url = f"{ENDPOINT}/{op}?{urllib.parse.urlencode(q)}"
        last = None
        for attempt in range(3):
            try:
                self.calls += 1
                req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "proposal-agent/0.1"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    text = r.read().decode("utf-8", errors="replace")
                time.sleep(self.sleep)
                return self._parse(text)
            except ApiError as e:
                if e.code in ("01", "02", "04", "05") and attempt < 2:  # 제공기관 일시 장애
                    last = e
                    time.sleep(2 * (attempt + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                last = e
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(self.redact(f"API 호출 실패({op}): {last}"))

    def _parse(self, text: str) -> dict:
        t = text.strip()
        if t.startswith("<"):  # 인증 오류 등은 type=json이어도 XML로 옴
            root = ET.fromstring(t)
            code = root.findtext(".//returnReasonCode") or root.findtext(".//resultCode") or "99"
            msg = root.findtext(".//returnAuthMsg") or root.findtext(".//resultMsg") or "알 수 없는 오류"
            if code != "00":
                raise ApiError(code, self.redact(msg))
            raise ApiError("99", "XML 응답을 해석하지 못했습니다")
        data = json.loads(t)
        # 정상 응답은 {"response": …}, 오류는 {"nkoneps.com.response.ResponseError": …}처럼 감싸는 키가 다름
        resp = data.get("response") or (next(iter(data.values())) if len(data) == 1 and isinstance(next(iter(data.values())), dict) else data)
        header = resp.get("header")
        if not header:
            raise ApiError("99", "응답에 header가 없습니다(형식 변경 가능)")
        code = str(header.get("resultCode", "99"))
        if code not in ("00", "0"):
            raise ApiError(code, self.redact(str(header.get("resultMsg", ""))))
        body = resp.get("body", {}) or {}
        items = body.get("items") or []
        if isinstance(items, dict):  # {"item": [...]} 형태 대응
            items = items.get("item", [])
        if isinstance(items, dict):
            items = [items]
        return {"items": items, "total": int(body.get("totalCount") or 0)}

    def fetch_all(self, op: str, params: dict) -> list[dict]:
        out, page = [], 1
        while True:
            try:
                res = self._get(op, {**params, "numOfRows": self.rows, "pageNo": page})
            except ApiError as e:
                if e.code == "03":
                    return out
                if e.code == "07" and self.rows > 100:  # 한 페이지 결과 수 한도 초과 → 줄여서 다시
                    self.rows = 100
                    continue
                raise
            out.extend(res["items"])
            if not res["items"] or page * self.rows >= res["total"]:
                return out
            page += 1

    def search_period(self, begin: dt.datetime, end: dt.datetime) -> list[dict]:
        return self.fetch_all(OP_SEARCH, {"inqryDiv": 1, "inqryBgnDt": _fmt(begin), "inqryEndDt": _fmt(end)})

    def changed_period(self, begin: dt.datetime, end: dt.datetime) -> list[dict]:
        return self.fetch_all(OP_LIST, {"inqryDiv": 3, "inqryBgnDt": _fmt(begin), "inqryEndDt": _fmt(end)})

    def by_number(self, bid_no: str) -> list[dict]:
        return self.fetch_all(OP_LIST, {"inqryDiv": 2, "bidNtceNo": bid_no})


def _fmt(t: dt.datetime) -> str:
    return t.strftime("%Y%m%d%H%M")


def split_windows(begin: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """API 조회기간 한도 안으로 구간을 나눕니다.
    실측(2026-11-27): 11/21 00:00~11/27 23:59는 정상, 11/20 23:00~11/27 22:00은 '입력범위값 초과'.
    즉 시작일과 종료일이 7개 날짜 안에 들어야 합니다."""
    out = []
    cur = begin
    while cur <= end:
        last_day = dt.datetime.combine(cur.date() + dt.timedelta(days=MAX_DATES - 1), dt.time(23, 59))
        nxt = min(last_day, end)
        out.append((cur, nxt))
        cur = dt.datetime.combine(nxt.date() + dt.timedelta(days=1), dt.time(0, 0))
    return out


def daily_window(last_end: dt.datetime | None, now: dt.datetime, hour: int = 8, catchup_days: int = 14
                 ) -> tuple[dt.datetime, dt.datetime] | None:
    """매일 hour시 작업의 수집 구간: 전날 hour시 ~ 오늘 hour시.
    컴퓨터가 꺼져 며칠 빠졌으면 마지막 성공 지점부터 이어서(최대 catchup_days일). 이미 수집했으면 None."""
    end = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if now < end:  # hour시 전에 돌면 직전에 끝난 구간을 수집
        end -= dt.timedelta(days=1)
    begin = end - dt.timedelta(days=1)
    if last_end:
        if last_end >= end:
            return None
        begin = max(min(last_end, begin), end - dt.timedelta(days=catchup_days))
    return begin, end


# ---------------------------------------------------------------------------
# 저장소 (SQLite)
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS notices (
    bid_no TEXT PRIMARY KEY, bid_ord TEXT, name TEXT, ntce_instt TEXT, dminstt TEXT,
    budget INTEGER, presmpt_prce INTEGER, contract_method TEXT, award_method TEXT,
    bid_ntce_dt TEXT, bid_clse_dt TEXT, openg_dt TEXT,
    ofcl_name TEXT, ofcl_tel TEXT, ofcl_email TEXT, url TEXT,
    ntce_kind TEXT, re_ntce TEXT, prev_bid_no TEXT, chg_reason TEXT,
    status TEXT, exclude_reason TEXT, manual_excluded INTEGER DEFAULT 0,
    regroup_id TEXT, regroup_basis TEXT,
    matched TEXT, fit INTEGER, priority REAL,
    first_seen TEXT, last_seen TEXT, raw TEXT
);
CREATE TABLE IF NOT EXISTS notice_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, bid_no TEXT, changed_at TEXT, field TEXT, old TEXT, new TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT, finished_at TEXT, status TEXT,
    range_begin TEXT, range_end TEXT, fetched INTEGER, kept INTEGER, new INTEGER, updated INTEGER,
    api_calls INTEGER, error TEXT
);
"""
# 2단계 필터로 추가된 열 (기존 DB는 자동으로 열을 더함)
MIGRATIONS = {"notices": {"clsfc": "TEXT", "grade": "TEXT", "lines": "TEXT", "caution": "TEXT", "priority_detail": "TEXT",
                          "review_path": "TEXT", "review_rec": "TEXT", "decision": "TEXT", "rfp_path": "TEXT"},
              "runs": {"mode": "TEXT"}}

TRACKED = {"bid_ord": "공고차수", "name": "공고명", "bid_clse_dt": "입찰마감", "openg_dt": "개찰일시",
           "budget": "예산", "ntce_kind": "공고종류", "chg_reason": "변경사유"}


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    return con


# ---------------------------------------------------------------------------
# 2단계 선별: 수집 범위 → 사업 라인 등급
# ---------------------------------------------------------------------------


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "").lower()


def _has(keyword: str, text: str) -> bool:
    k = _norm(keyword)
    if re.fullmatch(r"[a-z0-9\-\+]+", k):  # 영문 키워드는 단어 경계 필요('ai'가 'maintenance'에 걸리지 않게)
        return re.search(rf"(?<![a-z]){re.escape(k)}(?![a-z])", text) is not None
    return k in text


def _found(words: list[str], text: str) -> list[str]:
    return sorted({w for w in words if _has(w, text)})


def _secondary(words: list[str], text: str, m: dict) -> tuple[float, list[str]]:
    hits = _found(words, text)
    return min(len(hits) * m["secondary_each"], m["secondary_max"]), hits


def fit_score(n_biz: str, clsfc: str, m: dict, caution: bool = False) -> dict:
    """적합도 = 공고 유형(최대 50) + 회사 사업(최대 40) + 가점(각 10), 상한 100. 기준은 config/keywords.json 'fit_model'(= IA 추천 기준)."""
    ai = _found(m["ai_words"], n_biz)
    # ② 회사 사업 먼저(기타 유형 판단에 씀): 핵심어(또는 AI 관련어 + 활동어) 40, 없으면 보조어당 10(최대 20)
    core_biz, best_b = [], None
    for b in m["businesses"]:
        core = _found(b.get("core", []), n_biz)
        if not core and b.get("core_ai_with") and ai:
            pair = _found(b["core_ai_with"], n_biz)
            core = (ai[:2] + pair[:2]) if pair else []
        if core:
            core_biz.append(b["name"])
            pts, hits, kind = m["business_core"], core, "핵심어"
        else:
            pts, hits = _secondary(b.get("secondary", []), n_biz, m)
            kind = f"보조어 {len(hits)}개"
        if pts and (not best_b or pts > best_b["points"]):
            best_b = {"id": b["id"], "name": b["name"], "points": pts, "core": bool(core), "kind": kind, "hits": hits[:4]}
    # ① 공고 유형: 핵심어 50, 없으면 보조어당 10(최대 20) × 유형 가중치. AI 관련어가 필요한 유형은 없으면 절반
    best_t = None
    for t in m["notice_types"]:
        core = _found(t.get("signals", []), n_biz)
        if not core and t.get("ai_with") and ai:
            pair = _found(t["ai_with"], n_biz)
            core = (ai[:2] + pair[:2]) if pair else []
        base, hits = (m["type_max"], core) if core else _secondary(t.get("secondary", []), n_biz, m)
        if not base:
            continue
        half = bool(t.get("needs_ai") and not ai)
        pts = round(base * t["weight"] * (0.5 if half else 1), 1)
        if not best_t or pts > best_t["points"]:
            best_t = {"id": t["id"], "name": t["name"], "weight": t["weight"], "points": pts, "half": half, "core": bool(core),
                      "kind": "핵심어" if core else f"보조어 {len(hits)}개", "hits": hits[:4]}
    if not (best_t and best_t["core"]) and core_biz and (not best_t or best_t["points"] < m["other_type_points"]):
        best_t = {"id": "기타", "name": "기타 유형", "weight": 0.8, "points": m["other_type_points"], "half": False, "core": False,
                  "kind": "유형 핵심어 없이 사업 핵심어만", "hits": []}
    # ③ 가점
    bonus = []
    if clsfc and any(c in clsfc for c in m["bonus_classifications"]):
        bonus.append(f"조달분류 {clsfc}")
    if len(core_biz) >= 2:
        bonus.append("2개 이상 사업 연계(" + " · ".join(core_biz) + ")")
    assets = [a["name"] for a in m["assets"] if _found(a["words"], n_biz)]
    if assets:
        bonus.append(" · ".join(assets) + "으로 대응")
    tp, bp = (best_t or {}).get("points", 0), (best_b or {}).get("points", 0)
    raw = tp + bp + m["bonus"] * len(bonus)
    fit = int(round(max(0, min(100, raw))))
    grade = "A" if fit >= 80 else ("B" if fit >= 50 else "C")   # 화면에 쓰지 않음(옛 필터 호환용)
    parts = [f"공고 유형 {tp:g}" + (f"({best_t['name']} · {best_t['kind']}" + (f" × {best_t['weight']:g}" if best_t["id"] != "기타" else "")
                                    + (" · AI 관련어 없어 절반" if best_t["half"] else "") + ")" if best_t else "(맞는 유형 없음)"),
             f"사업 {bp:g}" + (f"({best_b['name']} {best_b['kind']})" if best_b else "(맞는 사업 없음)")]
    parts += [f"가점 {m['bonus']}({x})" for x in bonus]
    detail = f"적합도 {fit} = " + " + ".join(parts) + (" (상한 100)" if raw > 100 else "") + (" · 주의 패턴 있음(점수 반영 안 함)" if caution else "")
    label = " / ".join(x for x in ((best_t or {}).get("name", ""), " · ".join(core_biz)) if x)   # '공고 유형 / 확인된 사업'(사업은 핵심어로 확인된 것만)
    return {"fit": fit, "grade": grade, "type": best_t, "business": best_b, "business_names": core_biz, "bonus": bonus, "ai": ai, "detail": detail, "label": label}


def classify(name: str, clsfc: str, kw: dict, grades: dict) -> dict:
    """공고명·공공조달분류명으로 수집 여부, 사업 라인, 등급, 근거를 정합니다."""
    n = _norm(name)
    n_biz = n
    for ig in kw["ignore_in_title"]["words"]:  # 기관·건물 이름 속 단어는 사업 판단에서 뺌
        n_biz = n_biz.replace(_norm(ig), "")

    lines, evidence = [], []
    for ln in kw["business_lines"]:
        sig = _found(ln.get("signals", []), n_biz)
        top, act = _found(ln.get("topic", []), n_biz), _found(ln.get("activity", []), n_biz)
        if sig or (top and act):
            lines.append(ln)
            evidence.append(f"{ln['id']}: " + ", ".join(sig or (top + act)))

    all_act = sorted({a for ln in kw["business_lines"] for a in ln.get("activity", [])})
    all_top = sorted({t for ln in kw["business_lines"] for t in ln.get("topic", [])})
    act_hit, top_hit = _found(all_act, n_biz), _found(all_top, n_biz)
    targets = _found(kw["targets"]["words"], n_biz)
    in_cls = bool(clsfc) and any(c in clsfc for c in kw["collect"]["classifications"])
    extra = _found(kw["collect"].get("extra_title_words", []), n_biz)
    exclude = [(g, w) for g, ws in kw["exclude"].items() if not g.startswith("_") for w in _found(ws, n)]
    caution = [(g, w) for g, ws in kw["caution"].items() if not g.startswith("_") for w in _found(ws, n)]

    collected = bool(lines or act_hit or top_hit or in_cls or extra)
    F = fit_score(n_biz, clsfc, kw["fit_model"], bool(caution))
    grade = F["grade"]
    evidence = [F["detail"]] + ([f"공고 유형 {F['type']['name']}: {', '.join(F['type']['hits'])}"] if F["type"] and F["type"]["hits"] else []) + \
               ([f"사업 {F['business']['name']}: {', '.join(F['business']['hits'])}"] if F["business"] else [])
    if not F["type"] and not F["business"]:
        hint = act_hit + top_hit + extra
        if hint:
            evidence.append("단어: " + ", ".join(hint))
    if in_cls:
        evidence.append(f"분류: {clsfc}")
    if targets:
        evidence.append("대상: " + ", ".join(targets))
    return {
        "collected": collected,
        "grade": grade,
        "fit": F["fit"],
        "fit_parts": F,
        "lines": F["label"],   # 화면 표시: '공고 유형 / 확인된 사업'(예: 공공기관 AI 교육 용역 / AI 교육 · 직무 역량진단)
        "evidence": " · ".join(evidence),
        "exclude": ", ".join(sorted({g for g, _ in exclude})) + (f" ({', '.join(sorted({w for _, w in exclude}))})" if exclude else ""),
        "caution": ", ".join(sorted({g for g, _ in caution})) + (f" ({', '.join(sorted({w for _, w in caution}))})" if caution else ""),
    }


def _band(value: float, bands: list[dict]) -> int:
    for b in bands:
        if b["min"] <= value <= b["max"]:
            return int(b["score"])
    return 0


def urgency_score(days: int | None, cfg: dict) -> int:
    """결정 시급도: 남은 날 구간 점수. 마감일 없음 30, 마감 지남 0."""
    if days is None:
        return int(cfg.get("no_deadline_score", 30))
    if days < 0:
        return 0
    return _band(days, cfg["deadline_days"])


def budget_scale(budget: int | None, cfg: dict) -> int:
    """예산 규모: 3억 원 이상 100, 그 아래는 예산 ÷ 3억 원 비례, 예산 없음 30."""
    full = cfg.get("budget_full_won", 300_000_000)
    if not budget:
        return int(cfg.get("no_budget_score", 30))
    return int(round(min(budget / full, 1) * 100))


def priority_score(row: dict, fit: int, cfg: dict, now: dt.datetime) -> tuple[float, str]:
    """우선순위 = 적합도 × 60% + 결정 시급도 × 25% + 예산 규모 × 15%. 재공고는 점수 없이 표시만. 계산식을 그대로 돌려줌."""
    w = cfg["weights"]
    close = _parse_dt(row.get("bid_clse_dt"))
    days = (close - now).days if close else None
    urgency = urgency_score(days, cfg)
    budget = budget_scale(row.get("budget"), cfg)
    score = round((fit * w["fit"] + urgency * w["urgency"] + budget * w["budget"]) / 100, 1)
    d_txt = f"D-{days}" if days is not None and days >= 0 else ("마감 지남" if days is not None else "마감일 없음")
    b_txt = "예산 없음" if not row.get("budget") else f"{row['budget'] / 1e8:.1f}억 원"
    tag = ""
    if row.get("re_ntce") == "Y" or row.get("prev_bid_no"):
        tag = " · [재공고]"
    elif "추정" in (row.get("regroup_basis") or ""):
        tag = " · [재공고 추정]"
    detail = (f"적합도 {fit}×{w['fit']}% + 결정 시급도({d_txt}) {urgency}×{w['urgency']}% + 예산 규모({b_txt}) {budget}×{w['budget']}% = {score:g}"
              + (tag + "(점수 반영 안 함 — 지난 공고가 왜 유찰됐는지 확인)" if tag else ""))
    return score, detail


def _parse_dt(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    return None


def _int(v) -> int | None:
    try:
        return int(float(str(v).replace(",", ""))) if v not in (None, "") else None
    except ValueError:
        return None


def normalize_name(name: str) -> str:
    s = re.sub(r"[\(\[【<]?\s*(재공고|재입찰|긴급|변경|정정|취소)\s*[\)\]】>]?", "", name or "")
    return re.sub(r"[\s\W_]+", "", s).lower()


def to_row(item: dict) -> dict:
    no, ordn = item.get("bidNtceNo", ""), item.get("bidNtceOrd", "000") or "000"
    url = (item.get("bidNtceDtlUrl") or item.get("bidNtceUrl")
           or f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={no}&bidPbancOrd={ordn}")
    return {
        "bid_no": no, "bid_ord": ordn, "name": item.get("bidNtceNm", ""),
        "ntce_instt": item.get("ntceInsttNm", ""), "dminstt": item.get("dminsttNm", ""),
        "budget": _int(item.get("asignBdgtAmt")) or _int(item.get("presmptPrce")),
        "presmpt_prce": _int(item.get("presmptPrce")),
        "contract_method": item.get("cntrctCnclsMthdNm", ""), "award_method": item.get("sucsfbidMthdNm", ""),
        "bid_ntce_dt": item.get("bidNtceDt", ""), "bid_clse_dt": item.get("bidClseDt", ""), "openg_dt": item.get("opengDt", ""),
        # 공고기관 담당자 = 나라장터에 공고를 올린 사람(실제 사업·질의 담당자가 아님). 실제 문의처는 STEP 03이 공고문·제안요청서에서 뽑음
        "ofcl_name": item.get("ntceInsttOfclNm", ""), "ofcl_tel": item.get("ntceInsttOfclTelNo", ""),
        "ofcl_email": item.get("ntceInsttOfclEmailAdrs", ""), "url": url,
        "ntce_kind": item.get("ntceKindNm", ""), "re_ntce": item.get("reNtceYn", ""),
        "prev_bid_no": item.get("befBidBbancNo") or item.get("befBidPblancNo") or "",
        "chg_reason": item.get("chgNtceRsn", ""), "chg_dt": item.get("chgDt", ""),
        "clsfc": item.get("pubPrcrmntClsfcNm", ""),
        "raw": json.dumps(item, ensure_ascii=False),
    }


def latest_per_notice(items: list[dict]) -> list[dict]:
    """공고번호별로 가장 높은 차수(같으면 최근 변경)만 남깁니다."""
    best: dict[str, tuple] = {}
    for it in items:
        no = it.get("bidNtceNo")
        if not no:
            continue
        key = (it.get("bidNtceOrd") or "000", it.get("chgDt") or "", it.get("rgstDt") or "")
        if no not in best or key > best[no][0]:
            best[no] = (key, it)
    return [v[1] for v in best.values()]


def is_older(row: dict, prev) -> bool:
    """새로 받은 공고 데이터가 이미 저장된 것보다 옛 것인지(차수, 같은 차수면 변경일시로 비교).
    변경일시 조회는 구간 안에서 바뀐 옛 차수만 돌려줄 수 있어서, 비교 없이 덮어쓰면 차수가 거꾸로 갑니다."""
    try:
        prev_chg = json.loads(prev["raw"] or "{}").get("chgDt") or ""
    except json.JSONDecodeError:
        prev_chg = ""
    return (row["bid_ord"] or "000", row.get("chg_dt") or "") < (prev["bid_ord"] or "000", prev_chg)


def find_regroup(con: sqlite3.Connection, row: dict) -> tuple[str | None, str | None]:
    """재공고 묶음: ① 이전공고번호 ② 정규화 공고명+수요기관+예산 일치 ③ 이름 유사도(추정, 병합 안 함)"""
    if row["prev_bid_no"]:
        prev = con.execute("SELECT bid_no, regroup_id FROM notices WHERE bid_no=?", (row["prev_bid_no"],)).fetchone()
        return (prev["regroup_id"] or prev["bid_no"]) if prev else row["prev_bid_no"], "이전공고번호"
    norm = normalize_name(row["name"])
    cands = con.execute("SELECT bid_no, name, dminstt, budget, regroup_id FROM notices WHERE dminstt=? AND bid_no<>?",
                        (row["dminstt"], row["bid_no"])).fetchall()
    for c in cands:
        if normalize_name(c["name"]) == norm and c["budget"] == row["budget"]:
            return c["regroup_id"] or c["bid_no"], "공고명+수요기관+예산 일치"
    for c in cands:
        if difflib.SequenceMatcher(None, normalize_name(c["name"]), norm).ratio() >= 0.85:
            return None, f"재공고 추정({c['bid_no']}과 공고명 유사, 담당자 확인 필요)"
    return None, None


def decide_status(cls: dict, cancelled: bool, prev, chg_reason: str) -> tuple[str, str | None]:
    if cancelled:  # 취소공고는 항상 반영
        return "취소", chg_reason or "취소공고"
    if prev is not None and prev["manual_excluded"]:
        return prev["status"], prev["exclude_reason"]
    if cls["exclude"]:  # 제외 패턴이면 보관만
        return "제외됨", "제외: " + cls["exclude"]
    if not cls["collected"]:  # 키워드 사전이 바뀌어 더는 맞지 않는 기존 공고 → 지우지 않고 제외 보관
        return "제외됨", "수집 키워드·분류 미해당(사전 변경 후 재평가)"
    if prev is not None and (prev["status"] in ACTIVE or prev["status"] in LATER):
        return prev["status"], None
    return "수집됨", None


# ---------------------------------------------------------------------------
# 수집 실행
# ---------------------------------------------------------------------------


def collect(days: int | None = None, daily: bool = False, now: dt.datetime | None = None) -> dict:
    s = load_settings()
    kw = load_keywords()
    cc = s["collect"]
    key = load_service_key()
    check_key_expiry(key)
    client = G2BClient(key, cc.get("num_of_rows", 999))
    con = connect()
    now = now or dt.datetime.now().replace(second=0, microsecond=0)

    if daily:
        last = con.execute("SELECT range_end FROM runs WHERE status='success' AND mode='daily' ORDER BY id DESC LIMIT 1").fetchone()
        win = daily_window(dt.datetime.fromisoformat(last["range_end"]) if last else None, now,
                           cc.get("daily_hour", 8), cc.get("catchup_days", 14))
        if win is None:
            con.close()
            return {"skipped": True}
        begin, end = win
        q_begin, q_end = begin - dt.timedelta(hours=cc.get("query_overlap_hours", 1)), end - dt.timedelta(minutes=1)
        mode = "daily"
    else:
        begin, end = now - dt.timedelta(days=days or 1), now
        q_begin, q_end = begin, end
        mode = "manual"

    run_id = con.execute("INSERT INTO runs(started_at, status, range_begin, range_end, mode) VALUES (?,?,?,?,?)",
                         (dt.datetime.now().isoformat(timespec="seconds"), "running", begin.isoformat(), end.isoformat(), mode)).lastrowid
    con.commit()

    stats = {"fetched": 0, "kept": 0, "new": 0, "updated": 0, "excluded": 0, "cancelled": 0, "corrections": [],
             "range": (begin, end), "mode": mode}
    new_rows = []
    try:
        items = []
        for b, e in split_windows(q_begin, q_end):
            items += client.search_period(b, e)
            items += client.changed_period(b, e)
        stats["fetched"] = len(items)
        ts = dt.datetime.now().isoformat(timespec="seconds")

        for item in latest_per_notice(items):
            row = to_row(item)
            cls = classify(row["name"], row["clsfc"], kw, s["grades"])
            prev = con.execute("SELECT * FROM notices WHERE bid_no=?", (row["bid_no"],)).fetchone()
            if not cls["collected"] and prev is None:
                continue  # 1단계: 수집 키워드·분류에 해당하지 않으면 버림
            if prev is not None and is_older(row, prev):
                continue  # 이미 더 최신 차수·변경분이 저장돼 있으면 옛 데이터로 덮어쓰지 않음
            row.update(fit=cls["fit"], grade=cls["grade"], lines=cls["lines"], matched=cls["evidence"], caution=cls["caution"])
            row["priority"], row["priority_detail"] = priority_score(row, cls["fit"], s["priority"], now)
            row["regroup_id"], row["regroup_basis"] = find_regroup(con, row)
            status, reason = decide_status(cls, "취소" in (row["ntce_kind"] or ""), prev, row["chg_reason"])
            stats["cancelled"] += status == "취소"
            stats["excluded"] += status == "제외됨"
            row.update(status=status, exclude_reason=reason, last_seen=ts)

            cols = [c for c in row if c != "chg_dt"]
            if prev is not None:  # 바뀐 필드를 변경 이력에 기록
                changes = [(f, str(prev[f] or ""), str(row[f] or "")) for f in TRACKED if str(prev[f] or "") != str(row[f] or "")]
                for f, o, n in changes:
                    con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                                (row["bid_no"], ts, TRACKED[f], o, n))
                if changes:
                    stats["updated"] += 1
                    if prev["status"] in WATCH and cls["grade"] in ("A", "B"):  # 정정 알림은 검토·진행 중인 A·B만
                        stats["corrections"].append({"bid_no": row["bid_no"], "name": row["name"],
                                                     "changes": [f"{TRACKED[f]}: {o} → {n}" for f, o, n in changes]})
                con.execute(f"UPDATE notices SET {', '.join(c + '=?' for c in cols if c != 'bid_no')} WHERE bid_no=?",
                            [row[c] for c in cols if c != "bid_no"] + [row["bid_no"]])
            else:
                row["first_seen"] = ts
                cols.append("first_seen")
                con.execute(f"INSERT INTO notices({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", [row[c] for c in cols])
                stats["new"] += 1
                if status == "수집됨":
                    new_rows.append(row)
            stats["kept"] += 1

        for c in stats["corrections"]:
            notify("notice_corrected", "해당 공고 담당자", f"[정정] {c['name']} ({c['bid_no']}): " + "; ".join(c["changes"]),
                   dedupe=f"corr:{c['bid_no']}:{ts}")
        con.execute("UPDATE runs SET finished_at=?, status='success', fetched=?, kept=?, new=?, updated=?, api_calls=? WHERE id=?",
                    (dt.datetime.now().isoformat(timespec="seconds"), stats["fetched"], stats["kept"], stats["new"],
                     stats["updated"], client.calls, run_id))
        con.commit()
        urgent = urgent_notices(con, now, cc.get("urgent_days", 7))
        excl = con.execute("SELECT exclude_reason, COUNT(*) n FROM notices WHERE status='제외됨' AND last_seen=? GROUP BY exclude_reason",
                           (ts,)).fetchall()
    except Exception as e:  # 실패도 기록. 다음 실행이 마지막 성공 구간부터 다시 수집
        con.rollback()
        msg = client.redact(str(e))
        con.execute("UPDATE runs SET finished_at=?, status='failed', api_calls=?, error=? WHERE id=?",
                    (dt.datetime.now().isoformat(timespec="seconds"), client.calls, msg, run_id))
        con.commit()
        con.close()
        raise SystemExit(f"수집 실패: {msg}")
    con.close()

    stats["api_calls"] = client.calls
    stats["new_rows"] = sorted(new_rows, key=lambda r: -r["priority"])
    stats["report"] = write_report(new_rows, urgent, excl, stats, now)
    a_cnt = sum(1 for r in new_rows if r["grade"] == "A")
    notify("daily_summary", "사업운영팀 공고 담당자",
           f"신규 공고 A {a_cnt} · B {sum(1 for r in new_rows if r['grade'] == 'B')} · C {sum(1 for r in new_rows if r['grade'] == 'C')}"
           f", 마감 임박 미검토 {len(urgent)}건 — {stats['report'].name}", dedupe=f"summary:{mode}:{end.isoformat()}")
    return stats


def urgent_notices(con: sqlite3.Connection, now: dt.datetime, days: int) -> list[sqlite3.Row]:
    """마감이 days일 안에 다가오는데 아직 '수집됨'(검토 전)인 A·B 공고. 늦게 발견해 놓치는 일을 막기 위함."""
    lo, hi = now.strftime("%Y-%m-%d %H:%M:%S"), (now + dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    return con.execute("SELECT * FROM notices WHERE status='수집됨' AND grade IN ('A','B') AND bid_clse_dt BETWEEN ? AND ? "
                       "ORDER BY bid_clse_dt", (lo, hi)).fetchall()


def _md(s) -> str:
    return str(s or "").replace("|", "/").replace("\n", " ")


def write_report(rows: list[dict], urgent, excl, stats: dict, now: dt.datetime) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    b, e = stats["range"]
    path = OUTPUT_DIR / (f"step01_일일공고_{e:%Y%m%d}.md" if stats["mode"] == "daily" else f"step01_수집_{now:%Y%m%d_%H%M}.md")
    rows = sorted(rows, key=lambda r: -r["priority"])
    by = {g: [r for r in rows if r["grade"] == g] for g in "ABC"}
    L = [f"# 공고 수집 요약 ({e:%Y-%m-%d %H:%M} 기준)", "",
         f"> 수집 구간 {b:%Y-%m-%d %H:%M} ~ {e:%Y-%m-%d %H:%M} · API 응답 {stats['fetched']}건 → 1단계 수집 {stats['kept']}건 "
         f"→ 신규 A(핵심) {len(by['A'])} · B(검토) {len(by['B'])} · C(참고) {len(by['C'])} · 제외 보관 {stats['excluded']} · 취소 {stats['cancelled']}", ""]

    L += [f"## ⚠ 마감 임박 미검토 공고 (D-{load_settings()['collect'].get('urgent_days', 7)} 이내, 아직 '수집됨')", ""]
    if urgent:
        L += ["| 마감 | 등급 | 공고명 | 수요기관 | 예산(원) | 사업 라인 | 공고 |", "|---|---|---|---|---|---|---|"]
        for r in urgent:
            L.append(f"| {r['bid_clse_dt'][:16]} | {r['grade']} | {_md(r['name'])} | {_md(r['dminstt'])} | "
                     f"{format(r['budget'], ',') if r['budget'] else '-'} | {_md(r['lines']) or '-'} | [{r['bid_no']}]({r['url']}) |")
    else:
        L.append("없습니다.")
    for g, title in (("A", "A · 핵심 (회사 사업 라인과 바로 맞음, 오늘 검토)"), ("B", "B · 검토 (일부만 맞거나 SI·연구 성격)")):
        L += ["", f"## 신규 {title}", ""]
        if by[g]:
            L += ["| 우선순위 | 공고명 | 수요기관 | 예산(원) | 입찰마감 | 사업 라인 · 근거 | 우선순위 계산 | 공고 |", "|---|---|---|---|---|---|---|---|"]
            for r in by[g]:
                why = _md(r["lines"]) + (" — " if r["lines"] else "") + _md(r["matched"]) + (f" ⚠ {_md(r['caution'])}" if r["caution"] else "")
                L.append(f"| {r['priority']} | {_md(r['name'])} | {_md(r['dminstt'])} | {format(r['budget'], ',') if r['budget'] else '-'} | "
                         f"{(r['bid_clse_dt'] or '-')[:16]} | {why} | {_md(r['priority_detail'])} | [{r['bid_no']}]({r['url']}) |")
        else:
            L.append("없습니다.")
    L += ["", f"## 신규 C · 참고 ({len(by['C'])}건, 분류·단어로만 걸림)", ""]
    L += [f"- {_md(r['name'])} ({_md(r['dminstt'])}) — {_md(r['matched'])}" for r in by["C"][:40]] or ["없습니다."]
    if len(by["C"]) > 40:
        L.append(f"- … 외 {len(by['C']) - 40}건 (`list --grade C`)")
    if excl:
        L += ["", "## 제외 보관 (삭제하지 않음, `list --all`로 확인)", ""]
        L += [f"- {_md(r['exclude_reason'])}: {r['n']}건" for r in sorted(excl, key=lambda r: -r["n"])]
    if stats["corrections"]:
        L += ["", "## 정정된 진행 중 공고", ""]
        L += [f"- **{_md(c['name'])}** ({c['bid_no']}): " + "; ".join(c["changes"]) for c in stats["corrections"]]
    L += ["", "> 잘못 걸린 공고는 `exclude <공고번호> \"사유\"`로 제외하세요. 사유는 월 1회 키워드(`config/keywords.json`) 개선에 씁니다.", ""]
    path.write_text("\n".join(L), encoding="utf-8")
    return path


def append_review_section(report: Path, results: list[dict]) -> None:
    """일일 보고서 끝에 STEP 02 자격 검토 결과를 붙입니다."""
    L = ["", "## STEP 02·03 자격 검토 · RFP 추출 결과 (자동, 대표 결정 대기)", "",
         "> 새 A·B 공고의 첨부를 받아 자격 검토와 RFP 추출(①~⑦)까지 했습니다. 대표는 **공고 요약**을 보고 참여/불참/보류를 정합니다. "
         "참여로 정하면 ⑧ 담당자별 요청이 나갑니다.", "",
         "| 자격 추천 | 확인할 항목 | 공고명 | 첨부 | 평가 배점 | 질의 | 공고 요약 | 자격 검토표 | RFP 분석서 |", "|---|---|---|---|---|---|---|---|---|"]

    def link(p, label):
        if not p:
            return "-"
        p = Path(p).resolve()
        try:
            return f"[{label}]({p.relative_to(report.parent.resolve()).as_posix()})"
        except ValueError:
            return f"[{label}]({p.as_posix()})"

    for r in results:
        if r.get("error"):
            L.append(f"| ⚠ 오류 | - | {r['bid_no']} | - | - | - | - | - | {_md(r['error'])} |")
            continue
        att = f"{r['attachments_ok']}건" + (f" (실패 {r['attachments_failed']})" if r["attachments_failed"] else "")
        L.append(f"| {r['recommendation']} | {r['todo']}건 | [{_md(r['name'])}]({r['url']}) | {att} | "
                 f"{'검산 일치' if r.get('eval_ok') else '확인 필요' if r.get('rfp') else '-'} | {r.get('questions', 0)}건 | "
                 f"{link(r.get('brief'), '요약')} | {link(r['md'], '검토표')} | {link(r.get('rfp'), '분석서')} |")
    with report.open("a", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


def refresh_priority(now: dt.datetime | None = None) -> int:
    """마감 전 공고의 추천도만 오늘 기준으로 다시 계산합니다(마감 점수는 남은 날짜에 따라 매일 바뀜). 등급·상태는 그대로."""
    s = load_settings()
    now = now or dt.datetime.now()
    con = connect()
    rows = con.execute("SELECT * FROM notices WHERE status NOT IN ('제외됨','취소') AND (bid_clse_dt IS NULL OR bid_clse_dt >= ?)",
                       (now.strftime("%Y-%m-%d %H:%M:%S"),)).fetchall()
    for r in rows:
        pr, detail = priority_score(dict(r), r["fit"] or 0, s["priority"], now)
        con.execute("UPDATE notices SET priority=?, priority_detail=? WHERE bid_no=?", (pr, detail, r["bid_no"]))
    con.commit()
    con.close()
    return len(rows)


EXPIRED = "기간 만료"


def expire_pending(now: dt.datetime | None = None) -> list[str]:
    """대표 결정 전(대표 검토 대기)에 마감이 지난 공고를 '기간 만료'로 바꾸고 변경 이력을 남깁니다."""
    now = now or dt.datetime.now()
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    con = connect()
    rows = con.execute("SELECT bid_no, status FROM notices WHERE status='대표 검토 대기' AND bid_clse_dt IS NOT NULL AND bid_clse_dt < ?",
                       (ts,)).fetchall()
    for r in rows:
        con.execute("UPDATE notices SET status=? WHERE bid_no=?", (EXPIRED, r["bid_no"]))
        con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                    (r["bid_no"], now.isoformat(timespec="seconds"), "상태", r["status"], f"{EXPIRED} (결정 전 마감 지남)"))
    # 정정공고로 마감이 늦춰진 공고는 다시 결정 대기로
    for r in con.execute("SELECT bid_no FROM notices WHERE status=? AND bid_clse_dt >= ?", (EXPIRED, ts)).fetchall():
        con.execute("UPDATE notices SET status='대표 검토 대기' WHERE bid_no=?", (r["bid_no"],))
        con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                    (r["bid_no"], now.isoformat(timespec="seconds"), "상태", EXPIRED, "대표 검토 대기 (마감 연장)"))
    con.commit()
    con.close()
    return [r["bid_no"] for r in rows]


def rescore(now: dt.datetime | None = None) -> dict:
    """keywords.json·settings.json을 고친 뒤, 이미 모은 공고를 API 호출 없이 다시 분류합니다."""
    s, kw = load_settings(), load_keywords()
    now = now or dt.datetime.now()
    con = connect()
    counts: dict[str, int] = {}
    for prev in con.execute("SELECT * FROM notices").fetchall():
        item = json.loads(prev["raw"] or "{}")
        row = to_row(item) if item else dict(prev)
        cls = classify(prev["name"], row.get("clsfc", ""), kw, s["grades"])
        pr, detail = priority_score(dict(prev), cls["fit"], s["priority"], now)
        status, reason = decide_status(cls, prev["status"] == "취소", prev, prev["exclude_reason"] or "")
        con.execute("UPDATE notices SET clsfc=?, grade=?, fit=?, lines=?, matched=?, caution=?, priority=?, priority_detail=?, "
                    "status=?, exclude_reason=? WHERE bid_no=?",
                    (row.get("clsfc", ""), cls["grade"], cls["fit"], cls["lines"], cls["evidence"], cls["caution"], pr, detail,
                     status, reason, prev["bid_no"]))
        k = status if status != "수집됨" else f"수집됨 {cls['grade']}"
        counts[k] = counts.get(k, 0) + 1
    con.commit()
    con.close()
    return counts


# ---------------------------------------------------------------------------
# 조회·제외·내보내기
# ---------------------------------------------------------------------------


def list_notices(top: int = 20, grades: str = "AB", show_all: bool = False) -> list[sqlite3.Row]:
    con = connect()
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if show_all:
        rows = con.execute("SELECT * FROM notices ORDER BY priority DESC LIMIT ?", (top,)).fetchall()
    else:
        g = list(grades.upper())
        rows = con.execute(f"SELECT * FROM notices WHERE status IN ({','.join('?' * len(ACTIVE))}) "
                           f"AND grade IN ({','.join('?' * len(g))}) AND (bid_clse_dt='' OR bid_clse_dt IS NULL OR bid_clse_dt >= ?) "
                           "ORDER BY priority DESC LIMIT ?", (*ACTIVE, *g, now, top)).fetchall()
    con.close()
    return rows


def exclude(bid_no: str, reason: str) -> None:
    con = connect()
    row = con.execute("SELECT status FROM notices WHERE bid_no=?", (bid_no,)).fetchone()
    if not row:
        raise SystemExit(f"공고 {bid_no}가 DB에 없습니다")
    ts = dt.datetime.now().isoformat(timespec="seconds")
    con.execute("UPDATE notices SET status='제외됨', exclude_reason=?, manual_excluded=1 WHERE bid_no=?", (f"수동: {reason}", bid_no))
    con.execute("INSERT INTO notice_history(bid_no, changed_at, field, old, new) VALUES (?,?,?,?,?)",
                (bid_no, ts, "상태", row["status"], f"제외됨(수동: {reason})"))
    con.commit()
    con.close()


def export_csv() -> Path:
    con = connect()
    rows = con.execute("SELECT * FROM notices ORDER BY CASE grade WHEN 'A' THEN 0 WHEN 'B' THEN 1 ELSE 2 END, priority DESC").fetchall()
    con.close()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_DIR / "step01_공고목록.csv"
    cols = [("grade", "등급"), ("priority", "우선순위"), ("bid_no", "공고번호"), ("bid_ord", "차수"), ("name", "공고명"),
            ("dminstt", "수요기관"), ("ntce_instt", "공고기관"), ("budget", "예산(원)"), ("bid_ntce_dt", "공고일시"),
            ("bid_clse_dt", "입찰마감"), ("openg_dt", "개찰일시"), ("lines", "사업 라인"), ("matched", "근거"), ("caution", "주의"),
            ("clsfc", "공공조달분류"), ("contract_method", "계약방법"), ("award_method", "낙찰방법"),
            ("ofcl_name", "공고 등록 담당자(나라장터)"), ("ofcl_tel", "공고 등록 담당자 전화"), ("url", "공고 URL"), ("status", "상태"), ("exclude_reason", "제외 사유"),
            ("regroup_id", "재공고 그룹"), ("regroup_basis", "재공고 판단 근거"), ("fit", "적합도"), ("priority_detail", "우선순위 계산")]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([c[1] for c in cols])
        for r in rows:
            w.writerow([r[c[0]] for c in cols])
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _Tee:
    """정기 실행 때 화면 출력을 로그 파일에도 남깁니다(인증키는 이미 가려진 상태)."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = path.open("a", encoding="utf-8")
        self.out = sys.stdout

    def write(self, s):
        self.out.write(s)
        self.f.write(s)

    def flush(self):
        self.out.flush()
        self.f.flush()


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="STEP 01 공고 수집 (나라장터 용역)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ping", help="인증키·연결 확인")
    p = sub.add_parser("collect", help="공고 수집")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--daily", action="store_true", help="정기 실행: 전날 08:00 ~ 오늘 08:00 (빠진 날은 이어서)")
    g.add_argument("--days", type=int, help="최근 N일 수집 (수동)")
    p = sub.add_parser("list", help="우선순위순 공고 목록")
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--grade", default="AB", help="표시할 등급 (기본 AB, 예: A, ABC)")
    p.add_argument("--all", action="store_true", help="마감·제외·취소 포함 전체")
    sub.add_parser("rescore", help="키워드·가중치를 고친 뒤 기존 공고 다시 분류")
    p = sub.add_parser("exclude", help="공고 수동 제외")
    p.add_argument("bid_no")
    p.add_argument("reason")
    sub.add_parser("export", help="CSV 내보내기")
    sub.add_parser("key-status", help="인증키 만료일 확인")
    p = sub.add_parser("key-renewed", help="인증키 재발급·연장 후 발급일 갱신")
    p.add_argument("--date", default=dt.date.today().isoformat(), help="새 발급(연장)일 YYYY-MM-DD (기본: 오늘)")
    args = ap.parse_args(argv)

    if args.cmd == "ping":
        key = load_service_key()
        info = check_key_expiry(key)
        client = G2BClient(key, num_of_rows=1)
        end = dt.datetime.now().replace(second=0, microsecond=0)
        try:
            res = client._get(OP_SEARCH, {"inqryDiv": 1, "inqryBgnDt": _fmt(end - dt.timedelta(days=1)),
                                          "inqryEndDt": _fmt(end), "numOfRows": 1, "pageNo": 1})
        except ApiError as e:
            print(f"연결 실패: {e}")
            return 1
        print(f"연결 정상: 최근 1일 용역 공고 {res['total']}건 · 인증키 {key_fingerprint(key)} · 만료 {info['expires_at']} ({info['days_left']}일 남음)")
        return 0

    if args.cmd == "collect":
        if args.daily:
            sys.stdout = _Tee(LOG_DIR / "step01_collect.log")
            print(f"\n=== {dt.datetime.now():%Y-%m-%d %H:%M:%S} 정기 수집 ===")
        st = collect(days=args.days, daily=args.daily)
        n = refresh_priority()   # 마감 점수는 남은 날짜로 매일 바뀌므로 마감 전 공고 추천도를 오늘 기준으로 갱신
        print(f"추천도 갱신: 마감 전 공고 {n}건")
        exp = expire_pending()   # 결정 전에 마감이 지난 공고는 '기간 만료'
        if exp:
            print(f"기간 만료: 결정 전에 마감이 지난 공고 {len(exp)}건 ({', '.join(exp)})")
        if st.get("skipped"):
            print("오늘 구간(전날 08:00 ~ 오늘 08:00)은 이미 수집했습니다.")
            return 0
        b, e = st["range"]
        print(f"수집 구간: {b:%Y-%m-%d %H:%M} ~ {e:%Y-%m-%d %H:%M} (API 호출 {st['api_calls']}회)")
        print(f"API 응답 {st['fetched']}건 → 1단계 수집 {st['kept']}건: 신규 {st['new']}, 변경 {st['updated']}, "
              f"제외 보관 {st['excluded']}, 취소 {st['cancelled']}")
        for c in st["corrections"]:
            print(f"  ★정정 {c['bid_no']} {c['name']}: " + "; ".join(c["changes"]))
        cc = load_settings()["collect"]
        grades = cc.get("auto_review_grades", "")
        if args.daily and grades:
            min_fit = int(cc.get("auto_review_min_fit", 80))   # 추천 기준(적합도 80점 이상)에 드는 공고만 첨부를 받아 검토
            targets = [r["bid_no"] for r in sorted(st["new_rows"], key=lambda r: -(r.get("priority") or 0))
                       if r["grade"] in grades and (r.get("fit") or 0) >= min_fit][: int(cc.get("auto_review_limit", 20))]
            if targets:
                print(f"\nSTEP 02 자동 연결: 새 {'·'.join(grades)} 공고 {len(targets)}건 첨부 다운로드 → 변환 → 자격 검토")
                import step02_qualification as q2  # 같은 agent/ 폴더
                append_review_section(st["report"], q2.review_pending(targets))
        print(f"요약 보고서: {st['report'].relative_to(PROJECT).as_posix()}")
        return 0

    if args.cmd == "list":
        rows = list_notices(args.top, args.grade, args.all)
        if not rows:
            print("표시할 공고가 없습니다. collect를 먼저 실행하세요")
        for r in rows:
            budget = f"{r['budget']:,}" if r["budget"] else "-"
            print(f"{r['grade'] or '-'} {r['priority']:>5} | {r['bid_no']} | {r['status']} | 마감 {(r['bid_clse_dt'] or '-')[:16]} | "
                  f"{budget}원 | {r['dminstt']} | {r['name']}")
            print(f"           └ {r['lines'] or '-'} · {r['matched'] or ''}{' ⚠ ' + r['caution'] if r['caution'] else ''}")
        return 0

    if args.cmd == "rescore":
        counts = rescore()
        print("다시 분류했습니다: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
        return 0

    if args.cmd == "exclude":
        exclude(args.bid_no, args.reason)
        print(f"{args.bid_no} 제외 처리(이후 수집에서도 유지, 취소공고만 반영)")
        return 0

    if args.cmd == "export":
        print(f"내보냄: {export_csv().relative_to(PROJECT).as_posix()}")
        return 0

    if args.cmd == "key-status":
        key = None
        try:
            key = load_service_key()
        except SystemExit:
            pass
        info = check_key_expiry(key, quiet=True)
        print(f"발급일 {info['issued_at']} · 만료일 {info['expires_at']} · {info['days_left']}일 남음"
              + (f" · 인증키 {key_fingerprint(key)}" if key else " · .env에 인증키 없음"))
        if info["warning"]:
            print(f"⚠ {info['warning']}")
        return 0

    if args.cmd == "key-renewed":
        new = dt.date.fromisoformat(args.date)
        s = load_settings()
        s["api_key"]["issued_at"] = new.isoformat()
        try:
            s["api_key"]["fingerprint"] = key_fingerprint(load_service_key())
        except SystemExit:
            s["api_key"]["fingerprint"] = ""
        save_settings(s)
        exp = _add_months(new, int(s["api_key"].get("valid_months", 24)))
        print(f"발급일을 {new}로 갱신했습니다. 새 만료일 {exp}")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
