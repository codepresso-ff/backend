# 작업 내용을 GitHub(이 저장소의 origin, 현재 codepresso-ff/backend)에 올립니다.
#   수동:  .\scripts\sync.ps1 -Message "STEP 04 커리큘럼 Agent 추가"
#   자동:  작업 스케줄러 "proposal-agent GitHub 동기화"가 매일 18:00에 메시지 없이 실행
# .env·data/는 .gitignore와 pre-commit 훅이 막습니다.
param([string]$Message = "")
$ErrorActionPreference = "Continue"   # git의 줄바꿈 경고(stderr)로 멈추지 않게; 실패는 종료 코드로 판단
Set-Location (Split-Path $PSScriptRoot -Parent)
$git = "C:\Program Files\Git\cmd\git.exe"
if (-not (Test-Path $git)) { $git = "git" }
$log = Join-Path (Get-Location) "data\logs\git_sync.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
function Write-Log($m) { $line = "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m"; Write-Output $line; Add-Content -Path $log -Value $line -Encoding utf8 }

& $git config core.hooksPath scripts/git-hooks
& $git add -A
& $git diff --cached --quiet
if ($LASTEXITCODE -ne 0) {
  if (-not $Message) { $Message = "작업 내용 동기화 $(Get-Date -Format 'yyyy-MM-dd HH:mm')" }
  & $git commit -q -m $Message
  if ($LASTEXITCODE -ne 0) { Write-Log "커밋 실패(pre-commit 차단 등) - 올리지 않음"; exit 1 }
  Write-Log "커밋: $Message"
}
& $git pull -q --rebase origin main
if ($LASTEXITCODE -ne 0) { & $git rebase --abort 2>$null; Write-Log "원격 변경과 충돌 - 직접 해결 필요(git status 확인)"; exit 1 }
& $git push -q origin main
if ($LASTEXITCODE -ne 0) { Write-Log "푸시 실패(로그인·권한 확인)"; exit 1 }
Write-Log "푸시 완료"
