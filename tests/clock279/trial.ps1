$ErrorActionPreference='Stop'
$trialRoot = $PSScriptRoot
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'NB-279.ps1'))
$dir = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
$old = $env:USERPROFILE
try {
  $env:USERPROFILE = $dir
  $root = Join-Path $dir 'SaintVisionIssuance'
  New-Item -ItemType Directory -Path $root | Out-Null
  $hosts = @{}
  foreach ($i in 1..4) {
    $hosts["node$i"]=@{host="192.0.2.$i"}
    [IO.File]::WriteAllText((Join-Path $root "node$i.known"),"node$i ssh-ed25519 test$i")
  }
  $keyfile=Join-Path $root 'relay-hosts.json'
  [IO.File]::WriteAllText($keyfile,(@{hosts=$hosts}|ConvertTo-Json -Depth 4))
  $mock = @'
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
  foreach ($case in 'ok','skew','pc5-skew','split','off','read','bad-date','win-off','win-read','win-unsync','win-error','win-short','slow') {
    $result=New-Object System.Collections.ArrayList
    $err=''
    try { & $block | ForEach-Object { [void]$result.Add($_) } } catch { $err=$_.Exception.Message }
    $report=($result -join ' ')+$err
    $expect=switch ($case) {
      'ok' {'PC1 .*PC2 .*PC3 .*PC4 .*CLOCK_OK 5$'}
      'skew' {'PC3와 PC5 차이 상한'}
      'pc5-skew' {'PC5와 PC1 차이 상한'}
      'split' {'PC1와 PC2 차이 상한'}
      'off' {'중단 PC2 확인 필요. 시각 맞춤'}
      'read' {'중단 PC4 확인 필요. 조회 실패'}
      'bad-date' {'중단 PC2 확인 필요. 시각 읽기 실패'}
      'slow' {'중단 PC1 확인 필요. 조회에'}
      default {'중단 PC5 확인 필요'}
    }
    if ($report -notmatch $expect -or ($case -ne 'ok' -and (!$err -or $report.Contains('CLOCK_OK')))) { throw "$case unexpected $report" }
    "PASS $case"
  }
} finally {
  $env:USERPROFILE=$old
  if ([IO.Path]::GetDirectoryName($dir).TrimEnd('\','/') -eq ([IO.Path]::GetTempPath()).TrimEnd('\','/') -and [IO.Path]::GetFileName($dir) -match '^[0-9a-f-]{36}$') { Remove-Item -LiteralPath $dir -Recurse -Force }
}
