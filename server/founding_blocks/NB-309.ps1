& {
$ErrorActionPreference = 'Stop'
$step = '<before, after, report 중 하나>'
$window = '<NB-189의 start가 낸 창 번호 32자. before면 ->'
$key = '<A0의 ReadKey 절대 경로. report면 ->'
$python = '<NB-02b를 마친 PC5 도구 Python의 절대 경로>'
$repo = '<PC5의 후보 저장소 폴더>'
if ($step -cnotin 'before', 'after', 'report' -or ($key + $python + $repo) -match '[<>]') { throw '중단: 빈칸을 확인하세요' }
if (($step -ceq 'before' -and $window -cne '-') -or ($step -cne 'before' -and $window -cnotmatch '^[0-9a-f]{32}$')) { throw '중단: 창 번호를 확인하세요. before에는 -를 적습니다' }
foreach ($file in $python, (Join-Path $repo 'tools\pc5_manager.py'), (Join-Path $repo 'tools\founding_observation_report.py')) { if (-not [IO.Path]::IsPathRooted($file) -or -not (Test-Path -LiteralPath $file -PathType Leaf)) { throw "중단: 파일이 없습니다: $file" } }
$root = Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $keep = Join-Path $root 'observation'
$nodes = (Get-Content -LiteralPath "$root\relay.json" -Raw -Encoding UTF8 | ConvertFrom-Json).nodes
$slots = 'node1', 'node2', 'node3', 'node4', 'node5'
if (@($nodes.PSObject.Properties).Count -ne 5 -or @($slots | ForEach-Object { $nodes.$_ } | Sort-Object -Unique).Count -ne 5) { throw '중단: 접속 설정의 노드가 정확히 다섯이 아닙니다' }
$busy = Get-ScheduledTask -TaskPath '\' | Where-Object { $_.TaskName -eq 'SaintVisionObserver' -and $_.State -in 'Running', 'Queued' }
if ($busy) { throw '중단: 관측이 돌고 있습니다. 상태는 시작하기 전과 끝난 뒤에만 뜹니다' }
if ($step -cne 'before') {
  $folder = Join-Path $env:ProgramData "SaintVisionObserver\windows\$window"
  $samples = @(if (Test-Path -LiteralPath $folder) { Get-ChildItem -LiteralPath $folder -Filter '*.samples.jsonl' }); $progress = Join-Path $folder 'progress.jsonl'
  if ($samples.Count -ne 1 -or -not (Test-Path -LiteralPath $progress)) { throw '중단: 그 창의 관측 기록이 없거나 하나가 아닙니다' }
  $state = (Get-Content -LiteralPath (Join-Path $folder 'status.json') -Raw | ConvertFrom-Json).state
  if ($state -cnotin 'Passed', 'Failed', 'Incomplete') { throw "중단: 관측이 끝나지 않았습니다: $state" }
  "관측 결과 $state"
}
function Write-Whole($path, $text) { # 디스크까지 적은 뒤에 닫는다. 있는 파일은 열지 않는다
  $bytes = (New-Object Text.UTF8Encoding $false).GetBytes($text); $out = [IO.File]::Open($path, 'CreateNew'); try { $out.Write($bytes, 0, $bytes.Length); $out.Flush($true) } finally { $out.Dispose() }
}
function Get-Row($slot) { # 그 PC의 제품 도구가 낸 한 줄
  if ($slot -ceq 'node5') {
    Push-Location $repo; try { $out = @(& $python -B tools/pc5_manager.py capture) } finally { Pop-Location }
  } else {
    $table = (Get-Content -LiteralPath "$root\relay-hosts.json" -Raw -Encoding UTF8 | ConvertFrom-Json).hosts; $ip = [string]$table.$slot.host; $pin = Join-Path $root "$slot.known"
    if ($ip -cnotmatch '^([0-9]{1,3}\.){3}[0-9]{1,3}$' -or [IO.File]::ReadAllText($pin).Trim() -cnotmatch "^$slot ssh-ed25519 [A-Za-z0-9+/]+={0,2}$") { throw "중단: $slot 의 주소나 지문 파일이 이상합니다" }
    $out = @(& "$env:SystemRoot\System32\OpenSSH\ssh.exe" -F none -n -i $key -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o PreferredAuthentications=publickey -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=12 -o StrictHostKeyChecking=yes -o UpdateHostKeys=no -o HostKeyAlgorithms=ssh-ed25519 -o "HostKeyAlias=$slot" -o ('UserKnownHostsFile="' + $pin.Replace('\', '/') + '"') -o GlobalKnownHostsFile=none "sv-read@$ip" boundary)
  }
  if ($LASTEXITCODE -or $out.Count -ne 1) { throw "중단: $slot 의 상태를 읽지 못했습니다. 아무것도 저장하지 않았습니다" }
  $row = $out[0] | ConvertFrom-Json
  if ((@($row.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ' ') -cne 'at boot certificate container epoch node policy started tenant' -or $row.node -cne $nodes.$slot) { throw "중단: $slot 가 낸 상태가 그 자리의 노드 것이 아닙니다. 아무것도 저장하지 않았습니다" }
  $out[0]
}
if ($step -cne 'report') {
  if (-not [IO.Path]::IsPathRooted($key) -or -not (Test-Path -LiteralPath $key -PathType Leaf)) { throw '중단: 조회 열쇠의 경로를 확인하세요' }
  $place = Join-Path $keep $(if ($step -ceq 'before') { 'before-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') } else { "$window-after" })
  if (Test-Path -LiteralPath $place) { "이미 있습니다. 바꾸지 않았습니다: $place"; return }
  $rows = [ordered]@{}; foreach ($slot in $slots) { $rows[$slot] = Get-Row $slot; "  $slot  $($nodes.$slot)  확인" }
  $null = New-Item -ItemType Directory -Path $keep -Force; $part = "$place.new-" + [guid]::NewGuid().ToString('N'); $null = New-Item -ItemType Directory -Path $part
  foreach ($slot in $slots) { Write-Whole (Join-Path $part "$slot.json") ($rows[$slot] + "`n") }
  [IO.Directory]::Move($part, $place)
  "BOUNDARY SAVED 5 $step $place"; return
}
$after = Join-Path $keep "$window-after"; if (-not (Test-Path -LiteralPath $after)) { throw '중단: after를 먼저 합니다' }
# 관측이 시작되기 전에 뜬 것 가운데 가장 늦은 것을 쓴다. 시각이 맞는지는 제품의 보고서가 다시 본다
$open = New-Object IO.StreamReader $samples[0].FullName; try { $began = ($open.ReadLine() | ConvertFrom-Json).header.startedAt } finally { $open.Dispose() }
if ($began -isnot [string] -or $began -cnotmatch '^(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)') { throw '중단: 관측의 시작 시각을 읽지 못했습니다' }
$mark = 'before-' + $Matches[1] + $Matches[2] + $Matches[3] + 'T' + $Matches[4] + $Matches[5] + $Matches[6] + 'Z'
$before = Get-ChildItem -LiteralPath $keep -Directory | Where-Object { $_.Name -cmatch '^before-\d{8}T\d{6}Z$' -and [string]::CompareOrdinal($_.Name, $mark) -le 0 } | Sort-Object Name | Select-Object -Last 1
if (-not $before) { throw '중단: 관측을 시작하기 전에 뜬 상태가 없습니다. 나중에 뜬 것으로 대신하지 않습니다' }
"앞 $($before.FullName)"; "뒤 $after"
$list = { param($at) $slots | ForEach-Object { Join-Path $at "$_.json" } }
$out = @(& $python -B (Join-Path $repo 'tools\founding_observation_report.py') report --samples $samples[0].FullName --progress $progress --reader (Join-Path $env:ProgramData 'SaintVisionObserver\reader.json') --before @(& $list $before.FullName) --after @(& $list $after))
if ($LASTEXITCODE -or $out.Count -ne 1) { throw '중단: 제품이 보고서를 내지 않았습니다. 파일을 고치거나 다른 창의 것을 섞지 말고 알려 주세요' }
$file = Join-Path $keep "$window-report.json"; $text = $out[0] + "`n"
if (Test-Path -LiteralPath $file) {
  if ([IO.File]::ReadAllText($file) -cne $text) { throw "중단: 다른 내용의 보고서가 이미 있습니다. 바꾸지 않았습니다: $file" }
  '같은 보고서가 이미 있습니다. 바꾸지 않았습니다'
} else { $part = "$file.new-" + [guid]::NewGuid().ToString('N'); Write-Whole $part $text; [IO.File]::Move($part, $file) }
$doc = $text | ConvertFrom-Json
foreach ($one in $doc.devices.PSObject.Properties) { $d = $one.Value; "  $($one.Name)  비정상 표본 $($d.abnormalCount)  재부팅 $($d.hostReboot)  컨테이너 바뀜 $($d.containerChanged)  다시 켜짐 $($d.startedAgain)  인증서 바뀜 $($d.certificateChanged)" }
"관측기의 종료 코드 $($doc.observerExit)  독립 외부 관측 $($doc.independent)"
"REPORT SAVED $file $((Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLower())"
}
