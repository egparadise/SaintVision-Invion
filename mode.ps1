& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
if (($python + $repo) -match '[<>]') { throw '중단: 채우지 않은 값이 있습니다' }
$root = Join-Path $env:USERPROFILE 'SaintVisionIssuance'
if (-not (Test-Path -LiteralPath $root -PathType Container)) { throw '중단: SaintVisionIssuance 폴더가 없습니다' }
$mode = Join-Path $root 'approval-mode'; $home1 = Join-Path $mode 'writer-operator'
if (Test-Path -LiteralPath $home1) { throw '중단: 이미 만든 폴더가 있습니다. 지우지 말고 안을 확인하세요' }
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
foreach ($dir in @($mode, $home1)) {
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
  icacls $dir /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null
  if ($LASTEXITCODE) { throw '중단: 폴더 권한을 설정하지 못했습니다' }
}
$code = "import sys; sys.path.insert(0, sys.argv[1]); import node_bootstrap_windows as w; w.TRUST = w.TRUST / 'approval-mode'; import node_writer_evidence as e; print('ENABLE_KEY_READY', e.pc5('keygen', None))"
& $python -B -c $code (Join-Path $repo 'tools')
if ($LASTEXITCODE) { throw '중단: 키를 만들지 못했습니다' }
Get-ChildItem -LiteralPath $home1 | Select-Object Name, Length
}
