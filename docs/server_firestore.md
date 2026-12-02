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

정합성 확인 앱(`factcheck-s05-e871f5`)과 같은 `(default)` DB를 씁니다(추가 DB는 결제가 필요해 쓰지 않음).
그 앱의 `facts`·`logs`와 섞이지 않게 **최상위 컬렉션 이름에 `proposal_`을 붙입니다**(`.env`의 `FIRESTORE_PREFIX`).
아래 표는 접두어를 뺀 이름입니다. 실제 경로는 `proposal_notices/{공고번호}`, `proposal_meta/sync`처럼 됩니다. 하위 컬렉션(`history`, `attachments`, `chunks`)에는 접두어가 붙지 않습니다.

STEP 02 자격 검토가 쓰는 기준 데이터는 같은 DB의 `facts`(사람이 확정한 값)를 `agent/step00_facts_export.py`가 읽어 `data/step00_facts.json`으로 만듭니다. 이 Agent는 `facts`·`logs`에 쓰지 않습니다.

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
| `site/company` | 사이트 회사 정보·자료 DB: 위키 엔티티 핵심 값·충돌 페이지·작업 기록·보유 자료 목록(유효기간) | `company_export.py` (위키 `LLM_WIKI_DIR`) |
| `site_details/{공고번호-차수}` | 사이트 공고별 요약·담당자 할 일·질의 | `site_export.py` |
| `work/{공고}` | 제안 진행(STEP 04~07) 작업 상태: 담당자 작업 상태, A05 커리큘럼 · A06 증빙 · A07 본문 · 질의, A08 통합, A09 숫자 검증, A10 제출 검수, A11 결과 · 회고 (개인 휴대전화 가림, 대외비 문자열이 있으면 만들지 않음) | `work_export.py` (`data/output/<공고>/step04~07`) |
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
2. **위키(STEP 00 DB) 받기**: 회사 정보 · 자료 DB 화면과 자격 검토가 읽는 위키는 별도 git 저장소(`codepresso-ff/wiki`, 비공개)입니다. backend 옆 `ff/llm-wiki` 자리에 받습니다(`.env`의 `LLM_WIKI_DIR` 기본값과 같음).
   ```bash
   sudo mkdir -p /opt/ff && sudo chown proposal: /opt/ff
   sudo -u proposal git clone https://github.com/codepresso-ff/wiki.git /opt/ff/llm-wiki
   ```
   - 정기 실행이 매일 `wiki_ingest.py pull`로 최신 판을 받습니다(fast-forward만). 받기만 하면 읽기 권한 인증(배포 키 등)으로 충분합니다.
   - 서버에서 `wiki_ingest.py apply`까지 하려면 쓰기 권한이 필요합니다. 커밋 작성자도 정해 둡니다: `sudo -u proposal git -C /opt/ff/llm-wiki config user.name "proposal-agent"`(`user.email`도 같이).
3. **회사 자료 복사**: 자격 검토가 쓰는 `data/03_회사자료/`(와 시연용 `data/01_예시공고/` 등)는 git에 없습니다. 기존 PC에서 서버의 `/opt/proposal-agent/data/`로 직접 옮깁니다. 기존 `data/proposal.db`도 옮기면 이력과 '이어서 수집'이 그대로 이어집니다.
4. **확인**
   ```bash
   .venv/bin/python agent/step01_bid_collector.py ping
   .venv/bin/python agent/firestore_sync.py --dry-run
   .venv/bin/python agent/firestore_sync.py --full      # 처음 한 번 전체 업로드
   ```
5. **매일 08:00 자동 실행 (systemd 권장)**: 서버 시간대와 상관없이 한국 시간 08:00에 돌고, 꺼져 있던 날은 켜질 때 한 번 돌립니다.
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

6. **사이트 입력 10분마다 반영 (선택, 권장)**: 사이트에서 내린 참여 결정 · 공고 직접 추가 요청 · 제안 진행 요청(`work_inputs`)을 파이프라인에 반영하고(`agent/web_inputs.py`: 참여면 STEP 03 ⑧ 담당자 요청 + A05 · A06 · A07 초안, 직접 추가는 공개 인터넷 주소만 받음, 제안 진행 요청은 각 Agent 명령 — 작업 완료 · 통합 · 질의 답변 · 검수 승인 · 투찰/제출 · 결과 · 회고) 바뀐 것이 있을 때만 동기화합니다. 정기 실행(`run_daily.sh`)도 시작할 때 한 번 반영합니다.
   ```bash
   sudo cp scripts/systemd/proposal-inputs.service scripts/systemd/proposal-inputs.timer /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now proposal-inputs.timer
   ```
   미리 보기: `.venv/bin/python agent/web_inputs.py --dry-run`

- 로그: `data/logs/run_daily.log`(전체), `data/logs/run_inputs.log`(사이트 입력), `data/logs/step01_collect.log`(수집).
- 대표 결정(`step02_qualification.py decide …`)처럼 수동 명령을 실행한 뒤 바로 반영하려면 `agent/firestore_sync.py`를 한 번 더 실행합니다.
- Firestore를 비웠거나 다른 프로젝트로 바꿨으면 `--full`로 전부 다시 올립니다.
- 동기화가 중간에 실패하면 올리지 못한 문서는 해시가 남지 않아 다음 실행에서 다시 올립니다.
- 같은 시각에 두 번 실행되지 않게 `run_daily.sh`가 잠금 파일(`data/logs/run_daily.lock`)을 씁니다.

## 보안

- 서비스 계정 키는 Firestore 전체 권한입니다. 커밋·공유하지 말고 서버에만 둡니다(`.gitignore`와 pre-commit 훅이 `*firebase-adminsdk*.json`, `service-account*.json`, `secrets/`를 막습니다).
- `proposal_notices`의 `ofcl_name·ofcl_tel·ofcl_email`, `proposal_rfp_analyses`의 `contacts`에는 공고 담당자 연락처가 들어 있습니다.
- 정합성 확인 앱의 규칙 파일(`ff/verify-app/firestore.rules`, 배포본과 같다고 가정)은 `facts`·`logs`만 열어 두므로, `proposal_*` 컬렉션은 앱 사용자가 읽을 수 없습니다(서버는 Admin SDK라 규칙과 상관없이 씁니다).
- **`match /{document=**}` 같은 전체 허용 규칙을 이 프로젝트에 배포하지 마세요.** 정합성 확인 앱의 `facts`·`logs` 보호 규칙이 무력해집니다.
- 프론트가 읽어야 할 때는 `ff/verify-app/firestore.rules`에 `proposal_` 경로만 따로 추가해 배포합니다. 예:
  ```
  match /{coll}/{doc=**} {
    allow read: if coll.matches('proposal_.*') && request.auth != null && request.auth.token.firebase.sign_in_provider != 'anonymous';
    allow write: if false;
  }
  ```
  (이 프로젝트는 익명 로그인을 허용하므로 익명 사용자는 빼야 합니다.)
