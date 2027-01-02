# 서명 장비에서 사용자가 실행한다. 네 PC의 처음 설정과 짝을 이룬다. 한 번 띄워 두면 node2, node3, node1, node4 순서로 이어진다.
# 목록 파일은 에이전트가 만든다: [{"slot":"node2","host":"...","user":"...","owner":false}, ...]. 비밀은 없다.
# 창을 닫았으면 -Start node3 처럼 남은 PC부터 다시 한다.
param([Parameter(Mandatory)][string]$List, [Parameter(Mandatory)][string]$ReadKey, [string]$Start = 'node2')
$ErrorActionPreference = 'Stop'
$ssh = "$env:SystemRoot\System32\OpenSSH\ssh.exe"; $keys = Join-Path $env:USERPROFILE 'SvSsh'; $known = "$keys\known_hosts"
# 중계 도구는 이 폴더 안의 지문 파일만 믿는다. 이 PC의 키를 만들 때 생긴다
$trust = Join-Path $env:USERPROFILE 'SaintVisionIssuance'
if (-not (Test-Path -LiteralPath $trust -PathType Container)) { throw '중단: SaintVisionIssuance 폴더가 없습니다. 이 PC의 키부터 만드세요' }
$order = 'node2', 'node3', 'node1', 'node4'
if ($order -cnotcontains $Start) { throw '중단: Start는 node1~node4입니다' }
$hosts = @{}; foreach ($h in (Get-Content -Raw -Encoding UTF8 -LiteralPath $List | ConvertFrom-Json)) { $hosts[$h.slot] = $h }
foreach ($s in $order) {
  $h = $hosts[$s]
  if (-not $h -or $h.host -cnotmatch '^(\d{1,3}\.){3}\d{1,3}$' -or $h.user -cnotmatch '^[a-z_][a-z0-9_-]*$') { throw "중단: 목록의 $s 줄을 고치세요" }
}
$old = @(Get-ChildItem -LiteralPath (Join-Path $env:USERPROFILE '.ssh') -File | Where-Object { $_.Extension -ne '.pub' -and (Select-String -LiteralPath $_.FullName -Pattern 'PRIVATE KEY' -Quiet) })
if (-not $old) { throw '중단: 에이전트가 쓰던 열쇠를 찾지 못해 막힌 것을 확인할 수 없습니다' }
function Connect-Host($key, $user, $address, $command, [switch]$Ask) {
  $batch = if ($Ask) { 'BatchMode=no' } else { 'BatchMode=yes' }
  $opts = '-F', 'none', '-i', $key, '-o', 'IdentitiesOnly=yes', '-o', 'IdentityAgent=none', '-o', $batch, '-o', 'PreferredAuthentications=publickey', '-o', 'ConnectTimeout=10', '-o', 'StrictHostKeyChecking=yes', '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', "UserKnownHostsFile=$known", '-o', 'GlobalKnownHostsFile=none'
  $ErrorActionPreference = 'Continue'
  # 암호를 묻는 글은 화면으로 바로 나온다
  (& $ssh @opts "$user@$address" $command 2>&1 | ForEach-Object { "$_" }) -join "`n"
}
foreach ($s in $order[$order.IndexOf($Start)..3]) {
  $h = $hosts[$s]; $a = $h.host
  Read-Host "`n[$s] 그 PC의 창에 '기다리는 중: 새 열쇠로 들어온 기록'이 보이면 Enter" | Out-Null
  if (-not (Test-Path -LiteralPath $known) -or -not (Select-String -LiteralPath $known -Pattern "^$([regex]::Escape($a)) " -Quiet)) {
    # Windows의 ssh-keyscan은 새 Ubuntu와 말이 통하지 않는다. ssh로 로그인하지 않고 지문만 빈 파일에 받는다
    $scan = "$keys\scan.tmp"; [IO.File]::WriteAllText($scan, '')
    $ErrorActionPreference = 'Continue'
    & $ssh -F none -o BatchMode=yes -o PreferredAuthentications=none -o IdentitiesOnly=yes -o IdentityAgent=none -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new -o HashKnownHosts=no -o HostKeyAlgorithms=ssh-ed25519 -o "UserKnownHostsFile=$scan" -o GlobalKnownHostsFile=none "sv-relay@$a" hello 2>&1 | Out-Null
    $ErrorActionPreference = 'Stop'
    $line = @(Get-Content -LiteralPath $scan | Where-Object { $_ -match "^$([regex]::Escape($a)) ssh-ed25519 \S+$" }); Remove-Item -LiteralPath $scan
    if ($line.Count -ne 1) { throw "중단: $s 의 접속 지문을 읽지 못했습니다" }
    $tmp = [IO.Path]::GetTempFileName(); [IO.File]::WriteAllText($tmp, $line[0] + "`n")
    $print = ((& "$env:SystemRoot\System32\OpenSSH\ssh-keygen.exe" -lf $tmp) -split ' ')[1]; Remove-Item -LiteralPath $tmp
    # 화면에 답을 보여 주지 않고, 그 PC의 화면에서 읽은 값을 적게 한다
    $typed = (Read-Host "[$s] 그 PC의 창에 나온 '접속 지문'의 마지막 8글자").Trim()
    if ($typed -cne $print.Substring($print.Length - 8)) { throw "중단: $s 의 접속 지문이 다릅니다. 다른 PC가 답했을 수 있습니다. 아무것도 믿지 않았습니다" }
    # 중계와 보관 도구는 자리마다 한 줄짜리 파일만 받는다. 확인한 바로 그 지문을 적는다
    $one = "$trust\$s.known"; if (Test-Path -LiteralPath $one) { throw "중단: $one 이 이미 있습니다. 지우지 말고 알려 주세요" }
    [IO.File]::WriteAllText($one, "$s " + (($line[0] -split ' ')[1..2] -join ' ') + "`n")
    [IO.File]::AppendAllText($known, $line[0] + "`n")
  }
  if ((Connect-Host $ReadKey 'sv-read' $a 'host') -notmatch 'NTPSynchronized') { throw "중단: $s 조회 계정" }
  if ((Connect-Host "$keys\relay" 'sv-relay' $a 'hello').Trim() -cne 'refused') { throw "중단: $s 중계 계정" }
  if ($h.owner) { Write-Host "[$s] 사용자 열쇠의 암호를 적으세요."; if ((Connect-Host "$keys\owner" $h.user $a 'echo OWNER-IN' -Ask) -notmatch 'OWNER-IN') { throw "중단: $s 사용자 열쇠" } }
  Write-Host "[$s] NEW LOGIN OK"
  $next = Read-Host "[$s] 그 PC에서 CUT까지 하고 '새로 로그인한 기록'을 기다리면 Enter. CUT을 나중에 하면 LATER"
  if ($next -ceq 'LATER') { continue }
  foreach ($key in $old) {
    if ((Connect-Host $key.FullName $h.user $a 'echo STILL-IN') -notmatch 'Permission denied') { throw "중단: $s 에 옛 열쇠($($key.Name))로 들어갔거나 결과를 알 수 없습니다. 그 PC에 키를 만들지 마세요" }
  }
  Write-Host "[$s] OLD KEYS REFUSED $($old.Count)"
  if ($h.owner) { Write-Host "[$s] 사용자 열쇠의 암호를 한 번 더 적으세요."; if ((Connect-Host "$keys\owner" $h.user $a 'echo OWNER-IN' -Ask) -notmatch 'OWNER-IN') { throw "중단: $s 사용자 열쇠" } }
  Write-Host "[$s] LOGIN CHECK OK. 그 PC의 창에서 SETUP OK를 보세요"
}
# 다음 단계가 읽을 접속표. 위에서 확인한 지문과 그때의 주소로만 만든다. 비밀은 없다
function Get-Table($slots, $user, $key) {
  if (-not (Test-Path -LiteralPath "$keys\$key" -PathType Leaf)) { throw "중단: $key 열쇠가 없어 접속표를 만들지 못했습니다" }
  $table = [ordered]@{}
  foreach ($s in $slots) {
    $pin = "$trust\$s.known"; $line = if (Test-Path -LiteralPath $pin -PathType Leaf) { ([IO.File]::ReadAllText($pin)).Trim() } else { '' }
    if ($line -cnotmatch "^$s ssh-ed25519 (\S+)$") { throw "중단: $s 의 접속 지문을 아직 확인하지 않았습니다. -Start $s 로 다시 하세요" }
    # 이어서 할 때 목록의 주소가 바뀌었으면 확인한 그 PC가 아니다
    if (@(Get-Content -LiteralPath $known) -cnotcontains "$($hosts[$s].host) ssh-ed25519 $($Matches[1])") { throw "중단: $s 의 주소가 접속 지문을 확인한 주소와 다릅니다" }
    $table[$s] = [ordered]@{ alias = $s; host = $hosts[$s].host; identity = "$keys\$key"; knownHosts = $pin; port = 22; user = $(if ($user) { $user } else { $hosts[$s].user }) }
  }
  $table
}
$relay = Get-Table ('node1', 'node2', 'node3', 'node4') 'sv-relay' 'relay'; $issue = Get-Table ('node2', 'node3') 'sv-issue' 'issue'
$tables = [ordered]@{ 'relay-hosts.json' = [ordered]@{ hosts = $relay }; 'hosts.json' = $relay; 'issuance-transfer.json' = $issue }
# 키 보관본을 맡는 두 PC의 표. 사용자 열쇠를 넣은 경우에만 만든다
if ($hosts['node1'].owner -and $hosts['node4'].owner) { $tables['recovery-owners.json'] = Get-Table ('node1', 'node4') '' 'owner' }
else { Write-Host '키 보관용 접속표는 만들지 않았습니다. PC1과 PC4에 사용자 열쇠를 넣어야 합니다' }
# 보관 도구는 이름이 알파벳순이고 끝에 줄바꿈이 없는 JSON만 받는다
foreach ($name in $tables.Keys) {
  $path = "$trust\$name"; $text = ConvertTo-Json $tables[$name] -Compress -Depth 4
  if (Test-Path -LiteralPath $path) { if ([IO.File]::ReadAllText($path) -cne $text) { throw "중단: $path 에 다른 내용이 있습니다. 지우지 말고 알려 주세요" } }
  else { $new = "$path.new"; [IO.File]::WriteAllText($new, $text); [IO.File]::Move($new, $path) }
}
Write-Host 'CONNECTION TABLES READY'
'ALL LOGIN CHECKS DONE'
