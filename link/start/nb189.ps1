& {
$ErrorActionPreference = 'Stop'
$do = '<check, start, after 중 하나>'
$python = '<NB-201이 낸 Python의 절대 경로>'
$copy = '<fieldtrial이 든 배포 사본 폴더의 절대 경로>'
$docSha = '<승인 기록에 적힌 채운 사전 등록 사본의 SHA-256 64자>'
$window = '<after에서만. start가 알려 준 창 번호 32자>'
$keys = '<start에서만. NB-202의 LOGIN_KEYS_CHECKED 뒤의 시각. 예: 2027-01-31T05:00:00Z>'
if ($do -cnotin 'check','start','after' -or ($python + $copy) -match '[<>]' -or $docSha -cnotmatch '^[0-9a-f]{64}$') { throw '중단: 빈칸을 확인하세요' }
if ($do -ceq 'after' -and $window -cnotmatch '^[0-9a-f]{32}$') { throw '중단: 창 번호를 확인하세요' }
if ($do -ceq 'start') {
  $when = [DateTimeOffset]::MinValue
  if (-not [DateTimeOffset]::TryParseExact($keys, "yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AssumeUniversal, [ref]$when)) { throw '중단: NB-202의 시각을 확인하세요' }
  $age = ([DateTimeOffset]::UtcNow - $when).TotalMinutes
  if ($age -lt -2 -or $age -gt 60) { throw '중단: 로그인 공개키를 확인한 지 한 시간이 지났습니다. NB-202를 다시 하세요' }
}
$tool = Join-Path $copy 'fieldtrial\observer_start.py'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $tool).Hash -ne 'ea8b3a8020fdf324b80813a94f28d652c7a42905dd954de86684fccdaa248193') { throw '중단: observer_start.py가 검토된 파일과 다릅니다' }
$doc = Join-Path $copy 'fieldtrial\observer-registration.md'
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $doc).Hash -ne $docSha) { throw '중단: 채운 사전 등록 사본이 승인된 것과 다릅니다' }
$row = @([IO.File]::ReadAllLines($doc) | Where-Object { $_.StartsWith('| 위 값을 담은 등록 값 파일의 SHA-256 |') })
if ($row.Count -ne 1 -or $row[0] -cnotmatch '`([0-9a-f]{64})`') { throw '중단: 사전 등록 사본에 등록 값 파일의 해시가 없습니다' }
$pinSha = $Matches[1]
$more = @('--pin', (Join-Path $copy 'fieldtrial\observer-pin.json'), '--pin-sha256', $pinSha, '--copy', $copy)
if ($do -ceq 'after') { $more += @('--window', $window) }
& $python -I -B $tool $do @more
if ($LASTEXITCODE) { throw '중단: 위의 까닭을 보세요. 관측 기준이나 파일을 고쳐서 넘기지 마세요' }
}
