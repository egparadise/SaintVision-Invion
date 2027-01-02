& {
$ErrorActionPreference = 'Stop'
$python = '<승인된 Python의 절대 경로>'
$copy = '<fieldtrial이 든 배포 사본 폴더의 절대 경로>'
$step = '<gather, seal, observe, round, first, scope-install, scope-finalize, boot-node1, boot-node2, boot-node3, boot-node4 가운데 하나>'
$batch = '<따로 적어 둔 batch.json의 SHA-256 64자. round, first, scope가 아니면 ->'
$without = '<observe에서 이탈이 마감돼 빠진 자리. 없으면 ->'
if (($python + $copy) -match '[<>]' -or @('gather', 'seal', 'observe', 'round', 'first', 'scope-install', 'scope-finalize', 'boot-node1', 'boot-node2', 'boot-node3', 'boot-node4') -cnotcontains $step) { throw '중단: 빈칸과 STEP을 확인하세요' }
if (Test-Path -LiteralPath (Join-Path $copy '.git')) { throw '중단: Git 저장소가 아니라 배포 사본 폴더를 적으세요' }
$needs = @('round', 'first', 'scope-install', 'scope-finalize') -ccontains $step
if (($needs -and $batch -cnotmatch '^[0-9a-f]{64}$') -or (-not $needs -and $batch -cne '-')) { throw '중단: BATCH를 확인하세요' }
if ($without -cnotmatch '^(-|node[1-5](,node[1-5]){0,2})$' -or ($without -cne '-' -and $step -cne 'observe')) { throw '중단: 빠진 자리를 확인하세요' }
$words = @($step -csplit '-'); if ($needs) { $words += $batch }
if ($without -cne '-') { foreach ($s in $without -csplit ',') { $words += @('--without', $s) } }
$tool = Join-Path $copy 'fieldtrial\sv_round.py'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tool).Hash -ne '81c1ac89112c1382b75a69547ae802b15eb1563ea74a29204798c59e5b007d07') { throw '중단: sv_round.py가 승인된 파일과 다릅니다' }
Push-Location $copy
try { & $python -B $tool @words } finally { Pop-Location }
if ($LASTEXITCODE) { throw '중단: 위의 멈춘 곳을 확인하세요. 다음 단계로 가지 않습니다' }
"ROUND_STEP_OK $step"
}
