# 보관 도구 설치 대조용 블록

현장 도구 407b71f2를 위한 설치 초안이다. Codex 3가 여섯 파일의 코드를 승인했다. Linux 블록은 GitHub 일회용 환경 53196402120에서 설치·해시 확인·중복 설치 거절에 통과했다. PC5 블록은 그 뒤에 고쳤고 53261904280(f4b1f06a)에서 Windows PowerShell 5.1 창에 키 입력으로 붙여 정상 설치, 바뀐 목록과 원본, 없는 원본, 이미 있는 파일을 확인했다. 복사본의 해시가 다른 경우만 해시 명령을 대역으로 바꿔 확인했다. 실제 PC5, 폴더 권한, 마우스나 Ctrl+V로 붙이는 방식, 계정 설정은 시험하지 않았다. 기존 전송 도구의 한 파일짜리 설치와 섞지 않는다. sv-access.sh setup의 CUT 전에 승인된 여섯 파일과 SHA256SUMS만 준비한다. 다른 버전이 있으면 자동으로 교체하지 않고 멈춘다. 양쪽 전용 실행 파일과 인자 없는 관문은 기존 설치 절차를 따른다.

## PC2와 PC3 각각

승인된 원본 폴더에서 설치 담당 root가 실행한다. /opt/saintvision은 이미 검증한 root 소유 경로여야 한다. 다른 사용자가 중간 폴더나 불러오는 모듈을 바꿀 수 있으면 멈춘다.

```bash
(
set -eu
echo 'b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002  SHA256SUMS' | sha256sum --check -
sha256sum --check --strict SHA256SUMS
dest=/opt/saintvision
test "$(id -u)" = 0
test -d "$dest" && test ! -L "$dest" || exit 1
test "$(stat -c %u "$dest")" = 0
test -z "$(find "$dest" -maxdepth 0 -perm /022 -print)"
while read -r hash name; do
  test -f "$name" && test ! -L "$name" || exit 1
  test ! -e "$dest/$name" && test ! -L "$dest/$name" || exit 1
done < SHA256SUMS
while read -r hash name; do
  (umask 022; set -C; cat "$name" > "$dest/$name")
  echo "$hash  $dest/$name" | sha256sum --check -
done < SHA256SUMS
)
```

## PC5

승인된 원본 폴더에서 본인 전용 NTFS ACL을 확인한 뒤 Windows PowerShell에서 실행한다. 끊기면 일부 파일을 그대로 보존하고 검토를 요청한다.

```powershell
& {
$ErrorActionPreference = 'Stop'
$dest = Join-Path $env:USERPROFILE SaintVisionIssuance
if (-not (Test-Path -LiteralPath $dest -PathType Container)) { throw 'STOP folder' }
if ((Get-FileHash -Algorithm SHA256 -LiteralPath .\SHA256SUMS).Hash -ne 'b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002') { throw 'STOP manifest' }
$rows = @(Get-Content -LiteralPath .\SHA256SUMS | ForEach-Object { if ($_ -cnotmatch '^([0-9a-f]{64})  ([a-z_]+\.py)$') { throw 'STOP line' }; [pscustomobject]@{ Hash = $Matches[1]; Name = $Matches[2]; Source = (Join-Path $PWD.ProviderPath $Matches[2]); Out = (Join-Path $dest $Matches[2]) } })
if ($rows.Count -ne 6) { throw 'STOP count' }
foreach ($row in $rows) {
  if ((Get-FileHash -Algorithm SHA256 -LiteralPath $row.Source).Hash -ne $row.Hash) { throw "STOP source $($row.Name)" }
  if (Test-Path -LiteralPath $row.Out) { throw "STOP exists $($row.Name)" }
}
foreach ($row in $rows) {
  [IO.File]::Copy($row.Source, $row.Out, $false)
  if ((Get-FileHash -Algorithm SHA256 -LiteralPath $row.Out).Hash -ne $row.Hash) { throw "STOP destination $($row.Name)" }
  Write-Host "OK $($row.Name)"
}
Write-Host "KIT_READY $($rows.Count)"
}
```

**정답**: `OK`가 여섯 줄 나오고 마지막이 `KIT_READY 6`이다. 첫 `& {`부터 마지막 `}`까지 한 번에 붙인다. 목록, 원본 여섯 개, 같은 이름의 파일이 없는지를 모두 본 뒤에 복사를 시작하므로 `STOP manifest`, `STOP source`, `STOP exists`가 나오면 아무 파일도 놓이지 않았다. `STOP destination`이나 복사 중의 다른 오류면 일부 파일이 남아 있다. 지우거나 다시 붙이지 말고 검토를 요청한다.

실행 전에 각 PC의 설치된 해시와 소유권을 다시 대조한다. 키 준비와 원장 마감 명령은 OWNER-RECOVERY.md에 있다.
