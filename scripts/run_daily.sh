#!/usr/bin/env bash
# 서버(Linux) 매일 08:00 실행: 위키 받기 → 사이트 입력 반영 → STEP 01 수집(+ 낙찰 이력 · 제출 재점검 · 결과 조회) → (자동 연결) STEP 02 변환·자격 검토 → STEP 03 RFP 추출 → Firestore 동기화
#   수동:  ./scripts/run_daily.sh
#   자동:  systemd 타이머(scripts/systemd/) 또는 cron — docs/server_firestore.md 참고
# 수집이 실패해도 동기화는 돌려서 실패 기록(runs)이 Firestore에 남게 합니다.
set -u
export TZ=Asia/Seoul            # 수집 구간(전날 08:00 ~ 오늘 08:00)을 한국 시간으로 계산
export PYTHONIOENCODING=utf-8

cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
mkdir -p data/logs
LOG=data/logs/run_daily.log

exec 9>data/logs/run_daily.lock
if ! flock -n 9; then
  echo "$(date '+%F %T') 이미 실행 중 - 건너뜀" >>"$LOG"
  exit 0
fi

{
  echo "=== $(date '+%F %T') 정기 실행 시작"
  # STEP 00 기준 데이터(정합성 확인 앱 facts) 최신화. 실패하면 이전 data/step00_facts.json을 그대로 씀
  "$PY" agent/step00_facts_export.py || echo "⚠ 기준 데이터 내보내기 실패 - 이전 파일 사용"
  # 위키(STEP 00 DB, git 저장소 codepresso-ff/wiki) 최신 판 받기. 회사 정보 · 자료 DB 화면이 이 판으로 올라감
  "$PY" agent/wiki_ingest.py pull || echo "⚠ 위키 받기 실패 - 받아 둔 판을 그대로 씀"
  # 사이트에서 들어온 참여 결정·공고 직접 추가를 먼저 반영(참여면 STEP 03 ⑧ 담당자 요청 생성)
  "$PY" agent/web_inputs.py || echo "⚠ 사이트 입력 반영 실패 - 다음 실행에서 다시 시도"
  # 대표·매니저가 사이트에서 올린 최종 제안서(Storage) 받기 → 텍스트 변환(AI 초안 참고 · 한글 서식 후보, 서버에만 보관)
  "$PY" agent/finals_corpus.py sync || echo "⚠ 최종 제안서 받기 실패 - 다음 실행에서 다시 시도"
  "$PY" agent/step01_bid_collector.py collect --daily
  rc_collect=$?
  # 수집 공고의 낙찰 결과(비슷한 사업 낙찰 이력) · 제출 마감 D-3·D-1 재점검(A10) · 제출 완료 공고 결과 조회(A11)
  "$PY" agent/step01_award_history.py sync || echo "⚠ 낙찰 이력 조회 실패"
  "$PY" agent/step06_submission_check.py remind || echo "⚠ 제출 검수 재점검 실패"
  "$PY" agent/step07_retrospective.py poll || echo "⚠ 결과 조회 실패"
  "$PY" agent/firestore_sync.py
  rc_sync=$?
  echo "=== $(date '+%F %T') 종료 (collect=$rc_collect, firestore=$rc_sync)"
} >>"$LOG" 2>&1

[ "$rc_collect" -eq 0 ] && [ "$rc_sync" -eq 0 ]
