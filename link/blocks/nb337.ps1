& {
$ErrorActionPreference = 'Stop'
$do = '<Start, Check, Stop, Remove 중 하나>'
$copy = '<fieldtrial이 든 배포 사본 폴더의 절대 경로>'
if ($do -cnotin 'Start', 'Check', 'Stop', 'Remove' -or $copy -match '[<>]' -or -not [IO.Path]::IsPathRooted($copy)) { throw '중단: 빈칸을 확인하세요' }
if (-not (New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole('S-1-5-32-544')) { throw '중단: 관리자 PowerShell에서 붙입니다' }
$tool = Join-Path $copy 'fieldtrial\Initialize-ObserverLink.ps1'
if (-not (Test-Path -LiteralPath $tool -PathType Leaf) -or (Get-FileHash -Algorithm SHA256 -LiteralPath $tool).Hash -ne '@TOOL@') { throw '중단: Initialize-ObserverLink.ps1이 없거나 검토된 파일과 다릅니다' }
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tool $do -Copy $copy
if ($LASTEXITCODE) { throw '중단: 위의 까닭을 보세요' }
}
