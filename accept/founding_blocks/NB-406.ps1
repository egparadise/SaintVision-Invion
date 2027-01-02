& {
$ErrorActionPreference = 'Stop'
$step = '<before 또는 wait>'
$key = '<A0의 ReadKey 절대 경로>'
$sshLimit = 900; $nodeLimit = 300
if ($step -cnotin 'before', 'wait' -or $key -match '[<>]' -or -not [IO.Path]::IsPathRooted($key) -or -not (Test-Path -LiteralPath $key -PathType Leaf)) { throw '중단: 빈칸과 조회 열쇠의 경로를 확인하세요' }
$root = Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $keep = Join-Path $root 'restart'; $pin = Join-Path $root 'node1.known'
$node = [string](Get-Content -LiteralPath "$root\relay.json" -Raw -Encoding UTF8 | ConvertFrom-Json).nodes.node1
$ip = [string](Get-Content -LiteralPath "$root\relay-hosts.json" -Raw -Encoding UTF8 | ConvertFrom-Json).hosts.node1.host
if ($node -cnotmatch '^nod_[0-9A-HJKMNP-TV-Z]{26}$' -or $ip -cnotmatch '^([0-9]{1,3}\.){3}[0-9]{1,3}$' -or [IO.File]::ReadAllText($pin).Trim() -cnotmatch '^node1 ssh-ed25519 [A-Za-z0-9+/]+={0,2}$') { throw '중단: PC1의 번호, 주소, 지문 파일 가운데 이상한 것이 있습니다' }
function Get-Now { [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ') }
function Get-Time($text) { [DateTimeOffset]::Parse($text, [Globalization.CultureInfo]::InvariantCulture) }
function Write-Whole($path, $text) { $bytes = (New-Object Text.UTF8Encoding $false).GetBytes($text); $out = [IO.File]::Open($path, 'CreateNew'); try { $out.Write($bytes, 0, $bytes.Length); $out.Flush($true) } finally { $out.Dispose() } }
function Get-Pc1 { # down: 이어지지 않음, up: 이어졌으나 노드의 상태가 나오지 않음, row: 상태가 나옴
  $ErrorActionPreference = 'Continue'
  $all = @(& "$env:SystemRoot\System32\OpenSSH\ssh.exe" -F none -n -i $key -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o PreferredAuthentications=publickey -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o HostKeyAlgorithms=ssh-ed25519 -o HostKeyAlias=node1 -o ('UserKnownHostsFile="' + $pin.Replace('\', '/') + '"') -o GlobalKnownHostsFile=none "sv-read@$ip" boundary 2>&1)
  $code = $LASTEXITCODE; $ErrorActionPreference = 'Stop'; $said = ($all | ForEach-Object { "$_" }) -join "`n"
  if ($code -eq 255) {
    if ($said -match 'Host key verification failed|IDENTIFICATION HAS CHANGED') { throw "중단: PC1의 접속 지문이 다릅니다. 다른 PC가 답했을 수 있습니다. 아무것도 지우거나 믿지 말고 알립니다. 본시각 $(Get-Now)" }
    return @{ state = 'down'; why = $(if ($said -match 'Permission denied') { '조회 열쇠를 거절함' } else { '답이 없거나 끊김' }) }
  }
  $out = @($all | Where-Object { $_ -isnot [Management.Automation.ErrorRecord] })
  if ($code -or $out.Count -ne 1) { return @{ state = 'up'; why = '이어졌으나 노드의 상태가 나오지 않음' } }
  $row = $out[0] | ConvertFrom-Json
  if ((@($row.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ' ') -cne 'at boot certificate container epoch node policy started tenant' -or $row.node -cne $node) { throw '중단: PC1이 낸 상태가 그 자리의 노드 것이 아닙니다' }
  @{ state = 'row'; row = $row; text = [string]$out[0] }
}
$null = New-Item -ItemType Directory -Path $keep -Force
if ($step -ceq 'before') {
  $seen = Get-Pc1; if ($seen.state -cne 'row') { throw "중단: PC1의 상태를 읽지 못했습니다($($seen.why)). 다시 시작하지 않습니다" }
  Write-Whole (Join-Path $keep "before-$([DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')).json") ($seen.text + "`n")
  "PC1_BEFORE 본시각 $(Get-Now). 30분 안에 wait를 붙이고 PC1을 다시 시작합니다"; return
}
$last = Get-ChildItem -LiteralPath $keep -File | Where-Object { $_.Name -cmatch '^before-\d{8}T\d{6}Z\.json$' } | Sort-Object Name | Select-Object -Last 1
if (-not $last) { throw '중단: before를 먼저 붙입니다' }
$took = [DateTime]::ParseExact($last.Name.Substring(7, 16), "yyyyMMdd'T'HHmmss'Z'", [Globalization.CultureInfo]::InvariantCulture, 'AssumeUniversal, AdjustToUniversal')
if ([Math]::Abs(([DateTime]::UtcNow - $took).TotalMinutes) -gt 30) { throw '중단: before가 30분보다 오래됐습니다. before부터 다시 붙입니다' }
$after = Join-Path $keep $last.Name.Replace('before-', 'after-'); if (Test-Path -LiteralPath $after) { throw '중단: 이미 확인을 마친 기록입니다. 다시 시작을 되풀이하지 않습니다' }
$old = [IO.File]::ReadAllText($last.FullName) | ConvertFrom-Json
'기다리는 중. 이제 PC1에서 다시 시작합니다. 이 창은 닫지 않습니다'
$clock = [Diagnostics.Stopwatch]::StartNew(); $away = $false; $back = $null
while ($true) {
  $seen = Get-Pc1; $new = $seen.state -ceq 'row' -and $seen.row.boot -cne $old.boot
  if ($seen.state -ceq 'down') { $away = $true } elseif ($seen.state -ceq 'row' -and -not $new) { $away = $false }
  if ($null -eq $back -and ($new -or ($away -and $seen.state -ceq 'up'))) { $back = $clock.Elapsed.TotalSeconds; "CHECK1_SSH_BACK 본시각 $(Get-Now) wait를 붙이고 $([int]$back)초" }
  if ($new) { break }
  if ($null -eq $back -and $clock.Elapsed.TotalSeconds -gt $sshLimit) {
    if ($seen.state -ceq 'down') { "CHECK1_SSH_NOT_BACK 본시각 $(Get-Now) $($seen.why)"; throw '중단: SSH가 정한 시간 안에 이어지지 않았습니다. 되풀이하지 말고 알립니다' }
    "PC1_NOT_RESTARTED 본시각 $(Get-Now)"; throw '중단: PC1이 다시 시작한 것을 보지 못했습니다'
  }
  if ($null -ne $back -and $clock.Elapsed.TotalSeconds - $back -gt $nodeLimit) { "CHECK2_NODE_NOT_BACK 본시각 $(Get-Now)"; throw '중단: 노드가 정한 시간 안에 스스로 켜지지 않았습니다. 손으로 켜지 말고 알립니다' }
  Start-Sleep -Seconds 5
}
foreach ($k in 'tenant', 'epoch', 'container', 'certificate', 'policy') { if ($seen.row.$k -cne $old.$k) { throw "중단: 다시 시작한 뒤의 노드가 앞과 다릅니다: $k" } }
if ((Get-Time $seen.row.started) -le (Get-Time $old.at)) { throw '중단: 노드가 다시 시작한 뒤에 켜진 것이 아닙니다' }
Write-Whole $after ($seen.text + "`n")
"CHECK2_NODE_BACK 켜진시각 $((Get-Time $seen.row.started).UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ')) 본시각 $(Get-Now)"
'PC1_RESTART_SEEN. 이제 PC3에서 NB-379에 PC1의 노드만 적어 붙입니다'
}
