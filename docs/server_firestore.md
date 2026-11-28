# 서버 정기 실행과 Firestore 동기화

Linux 서버에서 매일 08:00(한국 시간)에 STEP 01~03을 돌리고, 결과를 Firebase Firestore에 올립니다.

```
08:00  scripts/run_daily.sh
        ├─ step01_bid_collector.py collect --daily   STEP 01 수집 → 새 A·B 공고 자동으로
        │                                             STEP 02 첨부 다운로드·변환·자격 검토 → STEP 03 RFP ①~⑦
        └─ firestore_sync.py                          SQLite·data/output·알림함 → Firestore (바뀐 문서만)
```

- **SQLite(`data/proposal.db`)는 그대로 둡니다.** 중복 판정, 변경 이력, 재공고 그룹, 이어서 수집하기는 Agent가 SQLite로 계산합니다. Firestore는 프론트가 읽는 사본입니다.
- 문서마다 내용 해시를 `firestore_sync` 표에 남겨, 바뀐 문서만 씁니다. 하루 쓰기 수가 적어 무료 한도 안에서 돌 가능성이 큽니다.
- Firestore 문서는 지우지 않습니다(운영 원칙 7).

## Firestore 구조

| 경로 | 내용 | 원본 |
|---|---|---|
| `notices/{공고번호}` | 공고 한 건(등급, 우선순위, 상태, 마감, `raw`는 API 원문 맵, `nid`=공고번호-차수) | SQLite `notices` |
| `notices/{공고번호}/history/{id}` | 변경 이력 | `notice_history` |
| `notices/{공고번호}/attachments/{id}` | 첨부 다운로드 결과 | `attachments` |
| `runs/{id}` | 수집 실행 기록(성공·실패, 구간, 건수) | `runs` |
| `qualifications/{공고번호-차수}` | STEP 02 자격 검토 | `data/output/<폴더>/step02_자격검토.json` |
| `rfp_analyses/{공고번호-차수}` | STEP 03 RFP 분석 | `data/output/<폴더>/step03_RFP분석.json` |
| `notifications/{해시}` | 알림(대표 검토 요청, 정정, 인증키 만료 등). `read: false`로 시작 | `data/notify/outbox.jsonl` |
| `site/summary` | 사이트 공고 목록 | `site_export.py` |
| `site_details/{공고번호-차수}` | 사이트 공고별 요약·담당자 할 일·질의 | `site_export.py` |
| `meta/sync` | 마지막 동기화 시각과 건수 | — |

변환 규칙
- 날짜·시각은 SQLite와 같은 문자열(`YYYY-MM-DD HH:MM:SS`)입니다. 문자열 정렬로 범위 조회가 됩니다.
- Firestore는 배열 안의 배열을 저장하지 못합니다. 안쪽 배열은 `{"values": [...]}`로 감쌉니다.
- 1MB를 넘는 문서는 본 문서에 `_chunked`(조각 수)만 두고, `{문서}/chunks/0..n`의 `json` 문자열을 이어 붙여 파싱합니다.
- 모든 문서에 `_synced_at`(올린 시각)이 붙습니다.

## 서버 설치 (한 번)

```bash
sudo useradd -m -s /bin/bash proposal          # 실행 계정(이미 있으면 생략)
sudo mkdir -p /opt/proposal-agent && sudo chown proposal: /opt/proposal-agent
sudo -u proposal git clone https://github.com/codepresso-ff/backend.git /opt/proposal-agent
cd /opt/proposal-agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env                           # DATA_GO_KR_SERVICE_KEY, FIREBASE_CREDENTIALS 입력
chmod 600 .env
```

1. **Firebase 서비스 계정 키**: Firebase 콘솔 → 프로젝트 설정 → 서비스 계정 → 새 비공개 키 생성. 받은 JSON을 저장소 밖에 둡니다.
   ```bash
   sudo mkdir -p /etc/proposal-agent && sudo mv ~/Downloads/*-firebase-adminsdk-*.json /etc/proposal-agent/firebase.json
   sudo chown proposal: /etc/proposal-agent/firebase.json && sudo chmod 600 /etc/proposal-agent/firebase.json
   ```
   `.env`에 `FIREBASE_CREDENTIALS=/etc/proposal-agent/firebase.json`.
2. **회사 자료 복사**: 자격 검토가 쓰는 `data/03_회사자료/`(와 시연용 `data/01_예시공고/` 등)는 git에 없습니다. 기존 PC에서 서버의 `/opt/proposal-agent/data/`로 직접 옮깁니다. 기존 `data/proposal.db`도 옮기면 이력과 '이어서 수집'이 그대로 이어집니다.
3. **확인**
   ```bash
   .venv/bin/python agent/step01_bid_collector.py ping
   .venv/bin/python agent/firestore_sync.py --dry-run
   .venv/bin/python agent/firestore_sync.py --full      # 처음 한 번 전체 업로드
   ```
4. **매일 08:00 자동 실행 (systemd 권장)**: 서버 시간대와 상관없이 한국 시간 08:00에 돌고, 꺼져 있던 날은 켜질 때 한 번 돌립니다.
   ```bash
   sudo cp scripts/systemd/proposal-agent.service scripts/systemd/proposal-agent.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now proposal-agent.timer
   systemctl list-timers proposal-agent.timer          # 다음 실행 시각 확인
   sudo systemctl start proposal-agent.service          # 지금 한 번 돌려 보기
   ```
   cron을 쓰려면 서버 시간대를 한국으로 맞춘 뒤(`sudo timedatectl set-timezone Asia/Seoul`) `crontab -e`에
   `0 8 * * * /opt/proposal-agent/scripts/run_daily.sh`를 넣습니다. cron은 꺼져 있던 날을 따라잡지 않지만, 수집기가 다음 실행 때 빠진 구간을 이어서 수집합니다.

## 운영

- 로그: `data/logs/run_daily.log`(전체), `data/logs/step01_collect.log`(수집).
- 대표 결정(`step02_qualification.py decide …`)처럼 수동 명령을 실행한 뒤 바로 반영하려면 `agent/firestore_sync.py`를 한 번 더 실행합니다.
- Firestore를 비웠거나 다른 프로젝트로 바꿨으면 `--full`로 전부 다시 올립니다.
- 동기화가 중간에 실패하면 올리지 못한 문서는 해시가 남지 않아 다음 실행에서 다시 올립니다.
- 같은 시각에 두 번 실행되지 않게 `run_daily.sh`가 잠금 파일(`data/logs/run_daily.lock`)을 씁니다.

## 보안

- 서비스 계정 키는 Firestore 전체 권한입니다. 커밋·공유하지 말고 서버에만 둡니다(`.gitignore`와 pre-commit 훅이 `*firebase-adminsdk*.json`, `service-account*.json`, `secrets/`를 막습니다).
- `notices`의 `ofcl_name·ofcl_tel·ofcl_email`, `rfp_analyses`의 `contacts`에는 공고 담당자 연락처가 들어 있습니다. Firestore 보안 규칙에서 로그인한 회사 사용자만 읽게 하고, 쓰기는 막으세요(서버는 Admin SDK라 규칙과 상관없이 씁니다).
  ```
  rules_version = '2';
  service cloud.firestore {
    match /databases/{db}/documents {
      match /{document=**} {
        allow read: if request.auth != null;   // 회사 도메인만 허용하려면 request.auth.token.email 조건 추가
        allow write: if false;
      }
    }
  }
  ```
  대표 결정·담당자 업무처럼 프론트가 쓰는 컬렉션을 만들면 그 경로만 따로 쓰기를 엽니다.
