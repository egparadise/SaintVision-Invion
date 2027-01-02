# 보관 도구 설치 대조용 블록

현장 도구 407b71f2를 위한 설치 초안이다. Codex 3가 여섯 파일의 코드를 승인했다. 두 설치 블록은 GitHub 일회용 환경 53196402120에서 Linux와 Windows 각각 설치·해시 확인·중복 설치 거절에 통과했다. 실제 장비와 계정 설정은 시험 범위 밖이다. 기존 전송 도구의 한 파일짜리 설치와 섞지 않는다. sv-access.sh setup의 CUT 전에 승인된 여섯 파일과 SHA256SUMS만 준비한다. 다른 버전이 있으면 자동으로 교체하지 않고 멈춘다. 양쪽 전용 실행 파일과 인자 없는 관문은 기존 설치 절차를 따른다.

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

승인된 원본 폴더에서 본인 전용 NTFS ACL을 확인한 뒤 Windows PowerShell에서 실행한다. 여섯 이름 각각에 대해 OK를 확인한다. 끊기면 일부 파일을 그대로 보존하고 검토를 요청한다.

```powershell
$ErrorActionPreference = 'Stop'
$dest = Join-Path $env:USERPROFILE SaintVisionIssuance
if ((Get-FileHash -LiteralPath .\SHA256SUMS).Hash -ne 'b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002') { throw 'STOP manifest' }
foreach ($line in Get-Content -LiteralPath .\SHA256SUMS) {
  $hash,$name = $line -split '  '
  $src = (Resolve-Path -LiteralPath $name).Path
  $out = Join-Path $dest $name
  if ((Get-FileHash -LiteralPath $src).Hash -ne $hash) { throw 'STOP source' }
  [IO.File]::Copy($src,$out,$false)
  if ((Get-FileHash -LiteralPath $out).Hash -ne $hash) { throw 'STOP destination' }
  Write-Host "OK $name"
}
```

실행 전에 각 PC의 설치된 해시와 소유권을 다시 대조한다. 키 준비와 원장 마감 명령은 OWNER-RECOVERY.md에 있다.
