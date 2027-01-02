& {
$ErrorActionPreference = 'Stop'
$key = '<A0의 ReadKey 절대 경로>'
function Read-ClockStatus {
  if ((Get-Service W32Time).Status -ne 'Running') { throw 'Windows Time 꺼짐' }
  $base = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time'
  $policy = 'HKLM:\SOFTWARE\Policies\Microsoft\W32Time'
  foreach ($item in 'Parameters\Type','TimeProviders\NtpClient\Enabled') {
    $path = Split-Path $item
    $name = Split-Path $item -Leaf
    $value = (Get-ItemProperty -LiteralPath "$base\$path" -Name $name).$name
    if (Test-Path -LiteralPath "$policy\$path") {
      $p = Get-ItemProperty -LiteralPath "$policy\$path"
      if ($null -ne $p.$name) { $value = $p.$name }
    }
    if (($name -eq 'Type' -and $value -notin 'NTP','NT5DS','AllSync') -or ($name -eq 'Enabled' -and $value -ne 1)) { throw '자동 시각 맞춤 꺼짐' }
  }
  $rows = @(& "$env:SystemRoot\System32\w32tm.exe" /query /status /verbose)
  if ($LASTEXITCODE -ne 0) { throw 'w32tm 읽기 실패' }
  $rows
}
function Check-ClockStatus {
  $r = @(Read-ClockStatus | Where-Object { $_ -match '\S' })
  if ($r.Count -ne 16 -or $r[0] -notmatch '^[^:]+:\s*[012]\s*\(' -or $r[1] -notmatch '^[^:]+:\s*([1-9]|1[0-5])\s*\(' -or
      $r[11] -notmatch '^[^:]+:\s*2\s*\(' -or $r[14] -notmatch '^[^:]+:\s*0\s*\(' -or $r[7] -notmatch '^[^:]+:\s*\S' -or
      $r[7] -match 'Local CMOS Clock|Free.running System Clock') { throw '시각 맞춤 상태 또는 마지막 동기화 성공을 확인할 수 없음' }
}
function Read-ClockHost($ip,$slot,$pin) {
  $data = @(& "$env:SystemRoot\System32\OpenSSH\ssh.exe" -F none -i $key -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o PreferredAuthentications=publickey -o ConnectTimeout=4 -o ServerAliveInterval=2 -o ServerAliveCountMax=1 -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o HostKeyAlgorithms=ssh-ed25519 -o "HostKeyAlias=$slot" -o ('UserKnownHostsFile="' + $pin.Replace('\','/') + '"') -o GlobalKnownHostsFile=none "sv-read@$ip" host)
  if ($LASTEXITCODE -ne 0) { throw '조회 실패' }
  $data
}
function Get-ClockDigest([string]$text) {
  $sha = [Security.Cryptography.SHA256]::Create()
  try { ([BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::ASCII.GetBytes($text)))).Replace('-','').ToLowerInvariant().Substring(0,32) }
  finally { $sha.Dispose() }
}
function Get-ClockNow { [DateTimeOffset]::UtcNow }
$pc = 'PC5'
try {
  Check-ClockStatus
  if ($key -match '[<>]' -or -not [IO.Path]::IsPathRooted($key) -or -not (Test-Path -LiteralPath $key -PathType Leaf)) { throw 'A0 조회 열쇠 확인 필요' }
  $root = Join-Path $env:USERPROFILE 'SaintVisionIssuance'
  $table = (Get-Content -LiteralPath "$root\relay-hosts.json" -Raw -Encoding UTF8 | ConvertFrom-Json).hosts
  $cfg = Get-Content -LiteralPath "$root\relay.json" -Raw -Encoding UTF8 | ConvertFrom-Json
  $ticket = Read-Host '지금 PC3 화면의 CLOCK_ROSTER 한 줄 전체'
  if ($ticket -cnotmatch '^CLOCK_ROSTER (node[1-5]) (nod_[0-9A-HJKMNP-TV-Z]{26}) ([0-9a-f]{32}) ([0-9a-f]{32})\z') { throw 'PC3 명단 형식 오류' }
  $gone,$id,$nonce,$token = $Matches[1],$Matches[2],$Matches[3],$Matches[4]
  $names = @($cfg.nodes.PSObject.Properties.Name | Sort-Object)
  if (($names -join ' ') -cne 'node1 node2 node3 node4 node5' -or $cfg.nodes.$gone -cne $id) { throw '이탈 자리와 노드 ID 불일치' }
  $ids = @()
  foreach ($name in $names) {
    $value = $cfg.nodes.$name
    if ($value -isnot [string] -or $value -cnotmatch '^nod_[0-9A-HJKMNP-TV-Z]{26}\z' -or $ids -ccontains $value) { throw '다섯 자리 명단 오류' }
    $ids += $value
  }
  $text = "$gone $id $nonce " + ($ids -join ' ')
  if ((Get-ClockDigest $text) -cne $token) { throw 'PC3과 PC5 명단 또는 확인값 불일치' }
  $active = @($names | Where-Object { $_ -cne $gone })
  "이탈 $gone $id / 갱신 대상 $($active -join ' ') / PC2 발급, PC3 제어, PC5 서명과 중계도 확인"
  $bounds = @([pscustomobject]@{PC='PC5'; Low=0.0; High=0.0})
  $ips = @()
  $pins = @()
  $start = Get-ClockNow
  $watch = [Diagnostics.Stopwatch]::StartNew()
  foreach ($i in 1..4) {
    $pc = "PC$i"
    $slot = "node$i"
    if ($slot -ceq $gone -and $i -in 1,4) { continue }
    $ip = [string]$table.$slot.host
    if ($cfg.hosts.$slot.host -cne $ip -or $cfg.hosts.$slot.alias -cne $slot) { throw 'A0와 창설 접속표 불일치' }
    $pin = Join-Path $root "$slot.known"
    $line = [IO.File]::ReadAllText($pin).Trim()
    if ($ip -notmatch '^([0-9]{1,3}\.){3}[0-9]{1,3}$' -or ([ipaddress]$ip).ToString() -ne $ip -or $ips -contains $ip -or
        $line -cnotmatch "^$slot ssh-ed25519 ([A-Za-z0-9+/]+={0,2})$" -or $pins -ccontains $Matches[1]) { throw '주소 또는 지문 중복·오류' }
    $ips += $ip
    $pins += $Matches[1]
    $before = Get-ClockNow
    $rows = @(Read-ClockHost $ip $slot $pin)
    $after = Get-ClockNow
    $seconds = ($after - $before).TotalSeconds
    if ($seconds -lt 0 -or [Math]::Abs(($after - $start).TotalSeconds - $watch.Elapsed.TotalSeconds) -gt 0.25) { throw 'PC5 시각이 읽는 도중 바뀜' }
    if ($rows.Count -ne 5 -or $rows[0] -cnotmatch '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$') { throw '시각 읽기 실패' }
    $stamp = [DateTimeOffset]::ParseExact($rows[0],"yyyy-MM-dd'T'HH:mm:ss'Z'",[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::AssumeUniversal)
    $lo = ($stamp - $after).TotalSeconds
    $hi = ($stamp - $before).TotalSeconds + 1
    "$pc PC5 기준 차이 $lo ~ $hi 초, 조회 $seconds 초, $($rows[4])"
    if ($rows[4] -cne 'NTPSynchronized=yes') { throw '시각 맞춤 확인 실패' }
    if ($seconds -gt 4) { throw "조회에 $seconds 초 걸림" }
    $bounds += [pscustomobject]@{PC=$pc; Low=$lo; High=$hi}
  }
  $pc = 'PC5'
  Check-ClockStatus
  $bad = $false
  foreach ($a in $bounds) {
    foreach ($b in $bounds) {
      $gap = $a.High - $b.Low
      if ($a.PC -ne $b.PC -and $gap -gt 4) {
        "$($a.PC)와 $($b.PC) 차이 상한 $gap 초"
        $bad = $true
      }
    }
  }
  if ($bad) { $pc = '위 PC 쌍'; throw '4초 이내로 확인되지 않음' }
  'PC3에서 아래 줄을 확인해야 끝납니다.'
  'CLOCK_RETURN ' + (Get-ClockDigest ("checked " + $text))
} catch {
  throw "중단 $pc 확인 필요. $($_.Exception.Message) 표시되지 않은 시각 차이는 알 수 없습니다. 발급과 갱신을 멈추고 접속표와 자동 시각 맞춤을 관리자에게 확인한 뒤 PC3의 명단 조회부터 다시 하세요."
}
}
