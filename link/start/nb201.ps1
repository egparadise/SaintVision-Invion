& {
$ErrorActionPreference = 'Stop'
$copy = '<fieldtrial이 든 배포 사본 폴더의 절대 경로>'
$docSha = '<승인 기록에 적힌 채운 사전 등록 사본의 SHA-256 64자>'
$installer = '<python.org 꾸러미 세 개가 든 폴더의 절대 경로. 관측용 Python이 이미 있으면 ->'
if (($copy + $installer) -match '[<>]' -or $docSha -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 빈칸을 확인하세요' }
$tool = Join-Path $copy 'fieldtrial\Initialize-Observer.ps1'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tool).Hash -ne '28af99578f02b424714b2a54f84b4314a7c357b685f0f8ac163f8d7dac5302d5') { throw '중단: Initialize-Observer.ps1이 검토된 파일과 다릅니다' }
$more = @('-Registration', (Join-Path $copy 'fieldtrial\observer-registration.md'), '-Sha', $docSha, '-Copy', $copy)
if ($installer -cne '-') { $more += @('-Installer', $installer) }
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tool @more
if ($LASTEXITCODE) { throw '중단: 위의 까닭을 보세요. 준비되지 않았습니다' }
}
