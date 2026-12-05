#!/usr/bin/env bash
# 서버(Linux) 10분마다: 사이트 입력(참여 결정·공고 직접 추가) 반영 → Firestore 동기화
#   매일 08:00 정기 실행(run_daily.sh)과 같은 잠금을 써서 둘이 겹치지 않습니다.
set -u
export TZ=Asia/Seoul
export PYTHONIOENCODING=utf-8

cd "$(dirname "$0")/.."
PY="${PY:-.venv/bin/python}"
mkdir -p data/logs
LOG=data/logs/run_inputs.log

exec 9>data/logs/run_daily.lock
flock -n 9 || exit 0   # 정기 실행 중이면 이번 차례는 건너뜀

# 대표·매니저가 올린 최종 제안서 받기(새 파일이 있을 때만 로그)
fin=$("$PY" agent/finals_corpus.py sync 2>&1)
case "$fin" in
  *"새 최종본 없음"*) ;;
  *) { echo "=== $(date '+%F %T') 최종 제안서"; echo "$fin"; } >>"$LOG" ;;
esac

out=$("$PY" agent/web_inputs.py 2>&1)
rc=$?
case "$out" in
  *"새 사이트 입력 없음"*) exit $rc ;;   # 바뀐 것이 없으면 동기화도 하지 않음(로그도 남기지 않음)
esac
{
  echo "=== $(date '+%F %T') 사이트 입력"
  echo "$out"
  "$PY" agent/firestore_sync.py
} >>"$LOG" 2>&1
