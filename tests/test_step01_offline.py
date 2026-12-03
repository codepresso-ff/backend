"""STEP 01 오프라인 테스트 (API·인증키 없이 실행).

    .\\.venv\\Scripts\\python tests\\test_step01_offline.py
"""

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import step01_bid_collector as c  # noqa: E402

D = dt.datetime


def test_split_windows_calendar_dates():
    # 실측 규칙: 시작일~종료일이 7개 날짜 이내
    w = c.split_windows(D(2026, 11, 20, 22, 23), D(2026, 11, 27, 22, 23))
    assert w == [(D(2026, 11, 20, 22, 23), D(2026, 11, 26, 23, 59)), (D(2026, 11, 27, 0, 0), D(2026, 11, 27, 22, 23))], w
    for b, e in c.split_windows(D(2026, 10, 1, 9, 0), D(2026, 11, 27, 18, 0)):
        assert (e.date() - b.date()).days <= 6
    # 연속성: 빈틈 없이 이어짐
    ws = c.split_windows(D(2026, 10, 1, 9, 0), D(2026, 11, 27, 18, 0))
    for (b1, e1), (b2, e2) in zip(ws, ws[1:]):
        assert b2 - e1 == dt.timedelta(minutes=1)


def test_error_envelope_is_not_empty_success():
    cl = c.G2BClient("TESTKEY")
    err = json.dumps({"nkoneps.com.response.ResponseError": {"header": {"resultCode": "07", "resultMsg": "입력범위값 초과 에러"}}})
    try:
        cl._parse(err)
    except c.ApiError as e:
        assert e.code == "07"
    else:
        raise AssertionError("오류 응답을 정상(0건)으로 처리함")
    ok = json.dumps({"response": {"header": {"resultCode": "00"}, "body": {"items": [{"bidNtceNo": "R1"}], "totalCount": 1}}})
    assert cl._parse(ok)["total"] == 1
    xml = "<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>30</returnReasonCode><returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>"
    try:
        cl._parse(xml)
    except c.ApiError as e:
        assert e.code == "30"


def test_redactor_hides_key():
    r = c.Redactor("abc123%2Fxyz")
    assert "abc123" not in r("url?serviceKey=abc123%2Fxyz&x=1 and abc123%2Fxyz")
    assert "serviceKey=***" in r("https://x/y?serviceKey=anything&pageNo=1")


def _cls(name, clsfc=""):
    return c.classify(name, clsfc, c.load_keywords(), c.load_settings()["grades"])


def test_two_stage_filter_examples():
    # 실제 나라장터 공고명(2026-11 수집분)으로 고정한 예 — 표시는 '공고 유형 / 확인된 사업'
    r = _cls("(동의대학교 산학협력단) [앵커] 부산지역 기업 AX 전환을 위한 역량진단 및 재직자 교육(통합) 용역", "기타교육서비스")
    assert r["fit"] == 100 and r["lines"].startswith("공공기관 AI 교육 용역 / ") and "직무 역량진단" in r["lines"] and "AX 컨설팅" in r["lines"]
    assert "2개 이상 사업 연계" in r["evidence"] and "상한 100" in r["evidence"]
    assert _cls("UST AI 전환(AX) ISP 수립 사업", "정보화전략계획서비스")["fit"] >= 80
    assert _cls("[5극3특)공유대학 공동 교과목(온라인) 개발 용역")["fit"] < 80                 # 이러닝 유형만(사업 핵심어 없음)
    assert _cls("2027년 임직원 교육훈련 및 조직문화 통합 위탁운영", "교육지원서비스")["fit"] < 80   # AI 없는 직무교육은 세 사업 밖
    # 이러닝·플랫폼 구축도 회사 사업 유형 → 제외하지 않음. 주의 패턴은 점수를 깎지 않고 표시만
    r = _cls("[긴급]인천무크(i-MOOC) 5단계 교육플랫폼 운영 및 고도화 사업 용역")
    assert r["caution"] and not r["exclude"] and "주의 패턴 있음(점수 반영 안 함)" in r["evidence"]
    # 분류로만 걸리는 이름 일반적인 공고는 낮음
    assert _cls("2027~2028년 ○○센터 위탁 운영 용역", "기타교육서비스")["fit"] < 50
    # 앵커 사업이라도 AI · 교육이 아니면 회사 사업이 아님
    assert _cls("경운대학교 앵커사업 지식재산권 전담대리업체 선정")["fit"] < 80


def test_fit_model():
    """IA 추천 기준(12.01): 적합도 = 공고 유형(핵심어 50, 없으면 보조어당 10 · 최대 20, × 유형 가중치) + 사업(핵심어 40, 없으면 보조어당 10 · 최대 20) + 가점 각 10, 상한 100."""
    f = lambda n, cls="": _cls(n, cls)  # noqa: E731
    r = f("재직자 AI 실무역량 교육 용역", "교육서비스")
    assert r["fit"] == 100 and "공고 유형 50" in r["evidence"] and "사업 40" in r["evidence"] and "조달분류" in r["evidence"]
    assert f("재직자 AI 실무역량 교육 용역")["fit"] == 90                                     # 분류 가점 없으면 90
    # 유형 핵심어 없이 사업 핵심어만 → 공고 유형 자리에 '기타 유형' 40 (IA 예)
    r = f("임직원 역량 진단 도구 도입 및 운영")
    assert r["fit"] == 90 and "기타 유형" in r["evidence"] and "자사 역량진단 솔루션으로 대응" in r["evidence"]
    assert r["lines"] == "기타 유형 / 직무 역량진단"
    r = f("이러닝 콘텐츠 개발")
    assert r["fit"] == 55 and "× 0.7" in r["evidence"] and r["lines"] == "이러닝 플랫폼·콘텐츠 구축"   # 이러닝 35 + 교육 보조어 2개 20
    # AI 관련어가 필요한 유형(인재양성 · 지역 AX · 바우처)은 없으면 절반
    assert "AI 관련어 없어 절반" in f("2026년 청년 인재양성 아카데미 운영")["evidence"]
    assert f("2026년 청년 AI 인재양성 아카데미 운영")["fit"] >= 80
    assert f("2026 AI 바우처 공급기업 모집")["fit"] == 75                                    # 바우처 35 + AX 40
    # 2개 이상 사업 연계 가점
    assert "2개 이상 사업 연계" in f("공무원 AI 역량진단 및 맞춤 교육 운영")["evidence"]
    # 회사 사업과 무관하면 0
    assert f("시설 경비 용역 운영")["fit"] == 0
    # 80점 이상은 공고 유형과 사업 핵심어가 둘 다 맞을 때만
    for n in ("2027년 임직원 교육훈련 및 조직문화 통합 위탁운영", "[5극3특)공유대학 공동 교과목(온라인) 개발 용역", "2027 중소기업 지원사업 위탁운영"):
        assert f(n, "교육서비스")["fit"] < 80, n


def test_exclusions_and_noise():
    assert _cls("2027학년도 신길초 방과후프로그램 위탁 용역", "교육지원서비스")["exclude"].startswith("방과후")
    assert _cls("교원 글로벌 역량강화 해외연수 용역")["exclude"].startswith("해외연수")
    assert _cls("○○교육지원청 청사 청소 용역")["exclude"]
    assert not _cls("시설 경비 용역 운영")["lines"]
    assert "AI" not in _cls("청사 Maintenance 및 Chain 관리")["evidence"]  # 영문 단어 속 'ai' 오탐 방지
    assert "AI" in _cls("생산부문AI기초교육")["evidence"]
    assert not _cls("국민건강보험공단 AI 교육 운영")["exclude"]  # 기관명 속 '보험'으로 제외하지 않음
    assert not _cls("2027년 분뇨 위탁처리 용역", "분뇨처리서비스")["collected"]


def test_daily_window():
    # 매일 08:00 실행 → 전날 08:00 ~ 오늘 08:00
    assert c.daily_window(None, D(2026, 11, 28, 8, 0)) == (D(2026, 11, 27, 8, 0), D(2026, 11, 28, 8, 0))
    # 08:00 전에 돌면 직전 구간
    assert c.daily_window(None, D(2026, 11, 28, 7, 30)) == (D(2026, 11, 26, 8, 0), D(2026, 11, 27, 8, 0))
    # 이미 수집했으면 건너뜀
    assert c.daily_window(D(2026, 11, 28, 8, 0), D(2026, 11, 28, 9, 0)) is None
    # 3일 동안 꺼져 있었으면 마지막 성공 지점부터 이어서
    assert c.daily_window(D(2026, 11, 25, 8, 0), D(2026, 11, 28, 8, 5)) == (D(2026, 11, 25, 8, 0), D(2026, 11, 28, 8, 0))
    # 너무 오래 꺼져 있었으면 최대 14일
    assert c.daily_window(D(2026, 10, 1, 8, 0), D(2026, 11, 28, 8, 0))[0] == D(2026, 11, 14, 8, 0)


def test_priority_detail():
    """우선순위 = 적합도 × 60% + 결정 시급도 × 25% + 예산 규모 × 15%. 재공고는 표시만."""
    s = c.load_settings()
    now = D(2026, 11, 28, 8, 0)
    row = {"bid_clse_dt": "2026-12-04 10:00:00", "budget": 150_000_000, "re_ntce": "Y", "prev_bid_no": "R1"}
    score, detail = c.priority_score(row, 80, s["priority"], now)
    assert score == 48 + 25 + 7.5 and "D-6" in detail and "[재공고]" in detail          # 시급도 4~7일 100, 예산 1.5억/3억 = 50
    assert c.priority_score({**row, "re_ntce": "N", "prev_bid_no": ""}, 80, s["priority"], now)[0] == score   # 재공고 가점 없음
    assert "[재공고 추정]" in c.priority_score({**row, "re_ntce": "N", "prev_bid_no": "", "regroup_basis": "재공고 추정(…)"}, 80, s["priority"], now)[1]
    p = s["priority"]
    assert [c.urgency_score(d, p) for d in (0, 3, 4, 7, 8, 14, 15, 21, 22, None, -1)] == [20, 20, 100, 100, 80, 80, 60, 60, 40, 30, 0]
    assert [c.budget_scale(b, p) for b in (None, 0, 60_000_000, 300_000_000, 900_000_000)] == [30, 30, 20, 100, 100]


def test_older_amendment_does_not_overwrite():
    prev = {"bid_ord": "003", "raw": json.dumps({"chgDt": "2026-11-27 10:00:00"})}
    assert c.is_older({"bid_ord": "002", "chg_dt": "2026-11-26 15:00:00"}, prev)
    assert not c.is_older({"bid_ord": "003", "chg_dt": "2026-11-27 10:00:00"}, prev)
    assert not c.is_older({"bid_ord": "004", "chg_dt": ""}, prev)


def test_latest_per_notice_and_regroup_name():
    items = [{"bidNtceNo": "R1", "bidNtceOrd": "000", "chgDt": ""}, {"bidNtceNo": "R1", "bidNtceOrd": "001", "chgDt": ""}]
    assert c.latest_per_notice(items)[0]["bidNtceOrd"] == "001"
    assert c.normalize_name("[재공고] AI 교육 운영") == c.normalize_name("AI 교육  운영")


def test_later_status_kept_and_expiry():
    """자격 검토 이후 상태는 다시 수집해도 유지 · 결정 전에 마감 지나면 '기간 만료' · 마감 연장되면 다시 결정 대기."""
    cls = {"exclude": "", "collected": True}
    for st in c.LATER:
        assert c.decide_status(cls, False, {"status": st, "manual_excluded": 0, "exclude_reason": None}, "")[0] == st
    orig = c.DB_PATH
    c.DB_PATH = Path(__file__).resolve().parent / "_tmp_expire.db"
    try:
        con = c.connect()
        for no, st, close in [("R1", "대표 검토 대기", "2026-11-20 10:00:00"), ("R2", "대표 검토 대기", "2026-12-20 10:00:00"),
                              ("R3", "참여 확정", "2026-11-20 10:00:00"), ("R4", "기간 만료", "2026-12-25 10:00:00")]:
            con.execute("INSERT INTO notices(bid_no, bid_ord, name, status, bid_clse_dt) VALUES (?,?,?,?,?)", (no, "000", no, st, close))
        con.commit(); con.close()
        assert c.expire_pending(D(2026, 11, 29, 9, 0)) == ["R1"]
        con = c.connect()
        got = {r["bid_no"]: r["status"] for r in con.execute("SELECT bid_no, status FROM notices")}
        hist = con.execute("SELECT COUNT(*) FROM notice_history").fetchone()[0]
        con.close()
        assert got == {"R1": "기간 만료", "R2": "대표 검토 대기", "R3": "참여 확정", "R4": "대표 검토 대기"}, got   # 참여 확정은 그대로
        assert hist == 2
    finally:
        c.DB_PATH = orig
        Path(__file__).resolve().parent.joinpath("_tmp_expire.db").unlink(missing_ok=True)


def test_key_expiry_and_reminders(tmp_outbox=None):
    s = c.load_settings()
    issued = dt.date.fromisoformat(s["api_key"]["issued_at"])
    exp = c._add_months(issued, s["api_key"]["valid_months"])
    orig_outbox = c.OUTBOX
    c.OUTBOX = Path(__file__).resolve().parent / "_tmp_outbox.jsonl"
    try:
        if c.OUTBOX.exists():
            c.OUTBOX.unlink()
        assert c.check_key_expiry(today=exp - dt.timedelta(days=100), quiet=True)["warning"] == ""
        info = c.check_key_expiry(today=exp - dt.timedelta(days=45), quiet=True)
        assert "만료 45일 전" in info["warning"]
        c.check_key_expiry(today=exp - dt.timedelta(days=44), quiet=True)  # 같은 60일 구간 → 알림 중복 안 됨
        c.check_key_expiry(today=exp - dt.timedelta(days=5), quiet=True)   # 7일 구간 → 새 알림
        c.check_key_expiry(today=exp + dt.timedelta(days=1), quiet=True)   # 만료 → 새 알림
        events = [json.loads(l) for l in c.OUTBOX.read_text(encoding="utf-8").splitlines()]
        assert [e["dedupe"].rsplit(":", 1)[1] for e in events] == ["60", "7", "expired"], events
    finally:
        if c.OUTBOX.exists():
            c.OUTBOX.unlink()
        c.OUTBOX = orig_outbox
    assert c._add_months(dt.date(2026, 11, 27), 24) == dt.date(2028, 11, 27)
    assert c._add_months(dt.date(2028, 2, 29), 24) == dt.date(2030, 2, 28)


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print(f"ok  {t.__name__}")
    print(f"\n{len(tests)}개 테스트 통과")
