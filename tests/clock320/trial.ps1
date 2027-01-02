$ErrorActionPreference='Stop'
$trialRoot = $PSScriptRoot
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'NB-320.ps1'))
$dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$old = $env:USERPROFILE
try {
  $env:USERPROFILE = $dir
  $root = Join-Path $dir 'SaintVisionIssuance'
  New-Item -ItemType Directory -Path $root | Out-Null
  $hosts = @{}
  foreach ($i in 1..4) {
    $hosts["node$i"]=@{host="192.0.2.$i";alias="node$i"}
    [IO.File]::WriteAllText((Join-Path $root "node$i.known"),"node$i ssh-ed25519 test$i")
  }
  $keyfile=Join-Path $root 'relay-hosts.json'
  [IO.File]::WriteAllText($keyfile,(@{hosts=$hosts}|ConvertTo-Json -Depth 4))
  $mock = @'
function Read-Host { $script:ticket }
function Read-ClockStatus {
  if ($case -eq 'win-off') { throw 'Windows Time disabled' }
  if ($case -eq 'win-read') { throw 'w32tm unavailable' }
  $rows = @('Leap: 0(ok)','Stratum: 4(ok)','Precision: -23','Delay: 0','Dispersion: 0','Ref: 0x1','Time: today','Source: time.test','Poll: 10','Phase: 0','Rate: 0','State: 2 (Sync)','Flags: 0','Role: 0','Last: 0 (ok)','Age: 10')
  if ($case -eq 'win-unsync') { $rows[0]='Leap: 3(alarm)' }
  if ($case -eq 'win-error') { $rows[14]='Last: 2 (error)' }
  if ($case -eq 'win-short') { return $rows[0..8] }
  $rows
}
function Invoke-TestGate {
  $script:seen += $slot
  $delta=0
  if ($case -eq 'pc5-skew') { $delta=-8 }
  if ($case -eq 'split') { if ($slot -eq 'node1') { $delta=2 }; if ($slot -eq 'node2') { $delta=-2 } }
  if ($slot -eq 'node3' -and $case -eq 'skew') { $delta=8 }
  $sync='yes'
  if ($slot -eq 'node2' -and $case -eq 'off') { $sync='no' }
  $fail=0
  if ($slot -eq 'node4' -and $case -eq 'read') { $fail=1 }
  if ($case -eq 'slow' -and $slot -eq 'node1') { Start-Sleep -Milliseconds 4100 }
  $stamp=[DateTimeOffset]::UtcNow.AddSeconds($delta).ToString('yyyy-MM-ddTHH:mm:ssZ')
  if ($case -eq 'bad-date' -and $slot -eq 'node2') { $stamp='invalid' }
  if ($IsLinux) {
    $env:FIX_STAMP=$stamp
    $env:FIX_SYNC=$sync
    $env:FIX_FAIL="$fail"
    $result=@(& /bin/bash (Join-Path $trialRoot 'gate-test.sh'))
    $script:status=$LASTEXITCODE
    $result
  } else {
    $script:status=$fail
    $stamp; $slot; 'Linux'; 'up'; "NTPSynchronized=$sync"
  }
}
'@
  $s=$source.Replace("'<A0의 ReadKey 절대 경로>'",'$keyfile')
  $s=$s.Replace('function Get-ClockNow',($mock+[char]10+'function Get-ClockNow'))
  $s=$s -replace '(?m)^  \$data = @\(& .*ssh.exe".*$', '  $data = @(Invoke-TestGate)'
  $s=$s.Replace('if ($LASTEXITCODE -ne 0) { throw ''조회 실패'' }','if ($script:status -ne 0) { throw ''조회 실패'' }')
  if ($s.Contains('ssh.exe') -or $s.Contains('<A0')) { throw 'unexpected test setup' }
  $block=[scriptblock]::Create($s)
  "PowerShell $($PSVersionTable.PSVersion) OS $([Environment]::OSVersion)"
  $data=Get-Content -Raw (Join-Path $trialRoot 'inputs.json') | ConvertFrom-Json
  $nodes=@{}
  foreach ($i in 1..5) { $nodes["node$i"]='nod_'+("$i"*26) }
  [IO.File]::WriteAllText((Join-Path $root 'relay.json'),(@{hosts=$hosts;nodes=$nodes}|ConvertTo-Json -Depth 4))
  foreach ($missing in 1..5) {
  $which="node$missing"
  foreach ($case in 'ok','mismatch','bad-checksum','bad-ticket','two','skew','pc5-skew','split','off','read','bad-date','win-off','win-read','win-unsync','win-error','win-short','slow') {
    if ($missing -ne 5 -and $case -ne 'ok' -and !($missing -eq 2 -and $case -eq 'off') -and !($missing -eq 3 -and $case -eq 'skew')) {continue}
    $script:seen=@()
    $script:ticket=$data.$which.ticket
    if ($case -eq 'mismatch') { $script:ticket=$script:ticket.Replace('node5','node4') }
    if ($case -eq 'bad-checksum') { $script:ticket=$script:ticket.Substring(0,$script:ticket.Length-32)+('0'*32) }
    if ($case -eq 'bad-ticket') { $script:ticket=$script:ticket.Substring(0,$script:ticket.Length-2)+'zz' }
    if ($case -eq 'two') { $script:ticket+=' node2' }
    $result=New-Object System.Collections.ArrayList
    $err=''
    try { & $block | ForEach-Object { [void]$result.Add($_) } } catch { $err=$_.Exception.Message }
    $report=($result -join ' ')+$err
    $expect=switch ($case) {
      'ok' { [regex]::Escape($data.$which.reply)+'$' }
      'skew' {'PC3와 PC5 차이 상한'}
      'pc5-skew' {'PC5와 PC1 차이 상한'}
      'split' {'PC1와 PC2 차이 상한'}
      'off' {'중단 PC2 확인 필요. 시각 맞춤'}
      'read' {'중단 PC4 확인 필요. 조회 실패'}
      'bad-date' {'중단 PC2 확인 필요. 시각 읽기 실패'}
      'slow' {'중단 PC1 확인 필요. 조회에'}
      default {'중단 PC5 확인 필요'}
    }
    if ($report -notmatch $expect -or ($case -ne 'ok' -and (!$err -or $report.Contains('CLOCK_RETURN')))) { throw "$case unexpected $report" }
    if ($case -eq 'ok') {
      $want = @(1..4 | Where-Object { $_ -ne $missing -or $_ -in 2,3 } | ForEach-Object { "node$_" })
      if (($script:seen -join ',') -cne ($want -join ',')) { throw 'different hosts' }
    }
    "PASS $which $case"
  }
  }
} finally {
  $env:USERPROFILE=$old
  if ([IO.Path]::GetDirectoryName($dir).TrimEnd('\','/') -eq ([IO.Path]::GetTempPath()).TrimEnd('\','/') -and [IO.Path]::GetFileName($dir) -match '^[0-9a-f-]{36}$') { Remove-Item -LiteralPath $dir -Recurse -Force }
}
