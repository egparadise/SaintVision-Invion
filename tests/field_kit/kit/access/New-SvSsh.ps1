# 서명 장비에서 사용자가 한 번만 실행한다. 접속용 열쇠를 만든다. 서명 키가 아니다.
# relay와 issue는 암호가 없고 정해진 명령에만 쓰인다. -Owner를 주면 암호로 잠근 사용자 전용 열쇠도 만든다.
param([switch]$Owner)
$ErrorActionPreference = 'Stop'
$S = Join-Path $env:USERPROFILE 'SvSsh'; $K = "$env:SystemRoot\System32\OpenSSH\ssh-keygen.exe"
if (Test-Path -LiteralPath $S) { throw '중단: SvSsh 폴더가 이미 있습니다. 바꾸지 않았습니다' }
New-Item -ItemType Directory $S | Out-Null
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $S /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE) { throw '중단: 폴더 권한을 설정하지 못했습니다' }
foreach ($n in 'relay', 'issue') { & $K -q -t ed25519 -N '""' -C "sv-$n" -f "$S\$n"; if ($LASTEXITCODE) { throw "중단: $n" } }
if ($Owner) {
  Write-Host '사용자 전용 열쇠의 새 암호를 두 번 적습니다. 빈칸으로 넘기지 마세요.'
  & $K -q -t ed25519 -C sv-owner -f "$S\owner"; if ($LASTEXITCODE) { throw '중단: owner' }
  # 빈 암호로 열리면 잠기지 않은 것이다
  $ErrorActionPreference = 'Continue'; & $K -y -P '""' -f "$S\owner" 2>$null | Out-Null; $opened = -not $LASTEXITCODE; $ErrorActionPreference = 'Stop'
  if ($opened) { Remove-Item -LiteralPath "$S\owner", "$S\owner.pub"; throw '중단: 암호가 비어 있어 owner를 지웠습니다. SvSsh 폴더를 지우고 다시 하세요' }
}
Get-ChildItem -LiteralPath $S | Select-Object -ExpandProperty Name
'SSH KEYS OK'
