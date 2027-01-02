& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$repo = '<후보 저장소 폴더의 절대 경로>'
$step = '<inspect-install, finalize, export-finalize, attest-finalized 가운데 하나>'
$batch = '<승인한 batch.json의 SHA-256 64자>'
$nonce = '<inspect-install일 때 PC3가 준 공통 nonce 64자. 다른 단계는 ->'
if (($python + $repo) -match '[<>]' -or $batch -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 빈칸을 확인하세요' }
if (@('inspect-install', 'finalize', 'export-finalize', 'attest-finalized') -cnotcontains $step) { throw '중단: STEP을 확인하세요' }
$more = @()
if ($step -ceq 'inspect-install') { if ($nonce -cnotmatch '^[0-9a-f]{64}$') { throw '중단: nonce를 확인하세요' }; $more = @('--nonce', $nonce) } elseif ($nonce -cne '-') { throw '중단: 이 단계의 nonce는 - 입니다' }
$round = Join-Path $env:USERPROFILE "SaintVisionIssuance\renewal-node5\$batch"
if (Test-Path -LiteralPath (Join-Path $round "$($step -creplace '^export-', '')\scope.json")) { throw '중단: 둘째 갱신용 자료입니다. 이 블록으로 하지 않습니다' }
Push-Location $repo
try { & $python -B tools/pc5_manager.py renew $step $batch @more } finally { Pop-Location }
if ($LASTEXITCODE) { throw '중단: 이 단계를 확인하지 못했습니다. 다음 단계로 가지 않습니다' }
$name = if ($step -ceq 'inspect-install') { "$step-$nonce.json" } else { "$($step -creplace '^export-', '').json" }
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $round "results\$name") | Format-List Hash, Path
"PC5_RENEWAL_STEP_OK $step"
}
