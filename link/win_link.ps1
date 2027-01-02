# 일회용 Windows에서 Initialize-ObserverLink.ps1을 진짜 예약 작업, Local Service, ssh.exe와 sshd로 본다. 화면 설정과 PC3의 API는 대역이다.
$ErrorActionPreference = 'Stop'; $bad = 0
function Check($Name, $Ok, $Seen = '') { if ($Ok) { "ok   $Name" } else { "FAIL $Name"; "     $(("$Seen" -replace '\s+', ' '))"; $script:bad++ } }
$tool = "$PSScriptRoot\Initialize-ObserverLink.ps1"; $copy = 'C:\copy'; $screen = 'C:\screen'; $issue = 'C:\issue'; $root = "$env:ProgramData\SaintVisionObserverLink"; $obs = "$env:ProgramData\SaintVisionObserver"
function Run($Action) { $was = $ErrorActionPreference; $ErrorActionPreference = 'Continue'; $o = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tool $Action -Copy $copy -Screen $screen -Issuance $issue 2>&1 | Out-String; $ErrorActionPreference = $was; $script:code = $LASTEXITCODE; $o }
$python = 'C:\Py\python.exe'; $me = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(10|172|192)\.' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1).IPAddress; "address $me"
# PC3 대역: sshd와 8080의 API
if (-not (Test-Path "$env:SystemRoot\System32\OpenSSH\sshd.exe")) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }
$null = New-Item -ItemType Directory C:\keys, $copy\fieldtrial, $screen, $obs, "$env:ProgramData\ssh" -Force
New-LocalUser 'sv-screen' -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null
function Set-Way([bool]$Open) { if ($Open) { Copy-Item C:\keys\kept C:\keys\sv-screen -Force } else { [IO.File]::WriteAllText('C:\keys\sv-screen', "# closed`n") } }
[IO.File]::WriteAllText("$env:ProgramData\ssh\sshd_config", "AuthorizedKeysFile C:/keys/%u`nStrictModes no`nPasswordAuthentication no`nAllowTcpForwarding local`nPermitOpen 127.0.0.1:8080`nLogLevel VERBOSE`n")
Restart-Service sshd -Force   # 2025 runs it from the start with its own settings
$stand = "$PSScriptRoot\win_stand.py"; & $python -m pip install -q cryptography; $login, $token, $word, $issuer, $project, $nodes = (& $python -I $stand values) -split ' '
$null = New-Item -ItemType Directory C:\login, "$issue\founding-approved\node5" -Force; & $python -I $stand certs C:\login
$api = Start-Process $python "-I $stand api" -PassThru -WindowStyle Hidden; $idp = Start-Process $python "-I $stand login C:\login $me" -PassThru -WindowStyle Hidden
Add-Content "$env:SystemRoot\System32\drivers\etc\hosts" "`n$me $login"; $own5 = '10.99.0.5'; & "$PSScriptRoot\win_address.ps1" $own5
# 화면 설정과 관측 준비의 대역
$host1 = ([IO.File]::ReadAllText("$env:ProgramData\ssh\ssh_host_ed25519_key.pub") -split ' ')[0..1] -join ' '
[IO.File]::WriteAllText("$screen\known_hosts", "sv-screen-pc3 $host1`n")
$site = { param($ip) [IO.File]::WriteAllText("$screen\screen.json", (@{ pc3 = $ip; pins = @{ known_hosts = (Get-FileHash "$screen\known_hosts").Hash.ToLower() } } | ConvertTo-Json)) }
& $site $me
Copy-Item $tool "$copy\fieldtrial\"
Copy-Item "$PSScriptRoot\observer_link.py" "$copy\fieldtrial\"
$o = Run Start; Check '준비 전 Start 거절' ($code -and $o -match '준비되지 않았습니다') $o
Add-Content "$copy\fieldtrial\observer_link.py" '#'; $o = Run Prepare; Check '바뀐 프로그램 거절' ($code -and $o -match '검토된 파일과 다릅니다' -and -not (Test-Path $root)) $o
Copy-Item "$PSScriptRoot\observer_link.py" "$copy\fieldtrial\" -Force
$keys = { @(Get-ChildItem "$env:APPDATA\Microsoft\Crypto", "$env:ProgramData\Microsoft\Crypto" -Recurse -Force -File -ErrorAction SilentlyContinue).Count }; $held = & $keys
$o = Run Prepare; Check 'Prepare' (-not $code -and $o -match 'LINK PREPARED') $o; $o
Check '인증서의 열쇠가 계정의 저장소에 남지 않음' ((& $keys) -eq $held) "$held $(& $keys)"
Check '개인 열쇠가 화면에 없음' ($o -notmatch 'PRIVATE')
$pub = [regex]::Match($o, 'ssh-ed25519 [A-Za-z0-9+/=]+').Value; [IO.File]::WriteAllText('C:\keys\kept', "$pub`n"); Set-Way $false
[IO.File]::WriteAllText('C:\pub', "$pub`n"); Check '지문이 ssh-keygen과 같음' ($o.Contains((& ssh-keygen.exe -lf C:\pub).Split(' ')[1])) $o
$sums = { (Get-ChildItem $root -File | Get-FileHash | ForEach-Object { $_.Hash }) -join '' }; $was = & $sums
$o2 = Run Prepare; Check '다시 붙여도 그대로' (-not $code -and (& $sums) -ceq $was -and $o2 -ceq $o) $o2
& $site '10.9.9.9'; $o = Run Prepare; Check '다른 주소는 덮지 않음' ($code -and $o -match '다른 내용이 이미' -and (& $sums) -ceq $was) $o; & $site $me
Check '수신부 폴더를 보통 사용자가 읽지 못함' (-not ((Get-Acl "$root\gate.key").Access | Where-Object { $_.IdentityReference -match 'Users|Everyone|Authenticated' }))
$o = Run Start; Check '관측 준비 전 Start 거절' ($code -and $o -match 'NB-201을 먼저') $o
$act = New-ScheduledTaskAction -Execute $python -Argument '-I -c "import time; time.sleep(600)"'; $null = Register-ScheduledTask -TaskName SaintVisionObserver -TaskPath '\' -Action $act -Principal (New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount)
# 비밀값. PC3 쪽 줄은 win_stand.py가 NB-306과 같은 방법으로 잠근다
$secret = "$env:SystemRoot\ServiceProfiles\LocalService\SaintVisionObserver\client-secret"; $paper = "$root\login.json"
function Secret($How) { $was = $ErrorActionPreference; $ErrorActionPreference = 'Continue'; $o = & $python -I $stand secret $How $tool Secret -Copy $copy -Screen $screen -Issuance $issue 2>&1 | Out-String; $ErrorActionPreference = $was; $script:code = $LASTEXITCODE; $o }
$o = Run Files; Check '비밀값 전에는 Files 거절' ($code -and $o -match 'NB-306을 먼저') $o
foreach ($how in 'key', 'order', 'short', 'shape') { $o = Secret $how; Check "잘못된 값 거절: $how" ($code -and $o -notmatch 'SECRET PLACED' -and -not (Test-Path $secret) -and -not (Test-Path $paper)) $o }
$o = Secret good; Check 'Secret' (-not $code -and $o -match 'SECRET PLACED' -and [IO.File]::ReadAllText($secret) -ceq $word) $o
Check '비밀값이 화면에 없음' (-not $o.Contains($word) -and -not [IO.File]::ReadAllText($paper).Contains($word))
$rules = { param($p) ((Get-Acl $p).Access | ForEach-Object { "$($_.IdentityReference) $($_.FileSystemRights) $($_.AccessControlType) $($_.IsInherited)" } | Sort-Object) -join ';' }; $want = 'BUILTIN\Administrators FullControl Allow False;NT AUTHORITY\LOCAL SERVICE Read, Synchronize Allow False;NT AUTHORITY\SYSTEM FullControl Allow False'
Check '비밀값 파일의 권한' ((& $rules $secret) -ceq $want) (& $rules $secret)
$was = (Get-Item $secret).LastWriteTimeUtc; $o = Secret good; Check '같은 비밀값을 다시 받아도 그대로' (-not $code -and (Get-Item $secret).LastWriteTimeUtc -eq $was) $o
foreach ($how in 'secret', 'project') { $o = Secret $how; Check "다른 값은 덮지 않음: $how" ($code -and [IO.File]::ReadAllText($secret) -ceq $word -and [IO.File]::ReadAllText($paper).Contains($project)) $o }
icacls $secret /grant '*S-1-5-32-545:R' | Out-Null; $o = Secret good; Check '남이 읽을 수 있는 비밀값 파일은 거절' ($code -and $o -notmatch 'SECRET PLACED') $o; icacls $secret /remove '*S-1-5-32-545' | Out-Null
# 설정 파일
$ends = "10.99.0.1", "10.99.0.2", $me, "10.99.0.4", $own5
$found = { param($Ends, $Ids) $m = [ordered]@{}; $n = [ordered]@{}; 0..($Ids.Count - 1) | ForEach-Object { $m["node$($_ + 1)"] = @{ id = $Ids[$_]; endpoint = "https://$($Ends[$_]):8443" }; $n["node$($_ + 1)"] = $nodes[$_] }; [IO.File]::WriteAllText("$issue\founding-approved\node5\founding.json", (@{ members = $m } | ConvertTo-Json -Depth 5)); [IO.File]::WriteAllText("$issue\relay.json", (@{ nodes = $n } | ConvertTo-Json)) }
$no = { param($Name, $Why) $o = Run Files; Check "Files 거절: $Name" ($code -and $o -match $Why -and -not (Get-ChildItem "$copy\fieldtrial\observer-*.json", "$copy\fieldtrial\observer-ca.pem" -ErrorAction SilentlyContinue)) $o }
& $no '창설 원문이 없음' '파일이 없습니다'
& $found $ends[0..3] $nodes[0..3]; & $no '네 대' '정확히 다섯이 아닙니다'
& $found $ends ($nodes[1], $nodes[0] + $nodes[2..4]); & $no '접속 설정과 자리가 다름' '다르거나 겹칩니다'
& $found ($ends[0], $ends[0] + $ends[2..4]) $nodes; & $no '같은 주소' '이상하거나 겹칩니다'
& $found ($ends[0..1] + '10.99.0.3' + $ends[3..4]) $nodes; & $no '화면의 PC3와 다름' 'PC3와 다릅니다'
& $found ($ends[0..3] + '10.99.0.9') $nodes; & $no '이 PC가 node5가 아님' '이 PC의 것이 아닙니다'
& $found $ends $nodes; & $no '이 PC가 믿지 않는 로그인 서버' '믿지 않거나'
$null = Import-Certificate C:\login\ca.cer -CertStoreLocation Cert:\LocalMachine\Root
$book = "$copy\fieldtrial\observer-registration.md"; [IO.File]::WriteAllText($book, "| 자기 관측 별칭 | ``NODE-5`` |`n| targets.json의 SHA-256 | ``$('0' * 64)`` |`n| reader.json의 SHA-256 | ``$('0' * 64)`` |`n| ca.pem의 SHA-256 | ``$('0' * 64)`` |`n")
& $no '채운 사전 등록과 다름' '다릅니다'; Remove-Item $book
$o = Run Files; Check 'Files' (-not $code -and $o -match 'OBSERVER FILES READY' -and $o -match '아직 없습니다') $o; $o
$rows = [regex]::Matches($o, '(?m)^\| (targets\.json|reader\.json|ca\.pem)의 SHA-256 \| `([0-9a-f]{64})` \|'); Check '보여 준 해시가 놓은 파일의 것' ($rows.Count -eq 3 -and -not ($rows | Where-Object { (Get-FileHash "$copy\fieldtrial\observer-$($_.Groups[1].Value)").Hash.ToLower() -cne $_.Groups[2].Value })) $o
[IO.File]::WriteAllText($book, "| 자기 관측 별칭 | ``NODE-5`` |`n" + (($rows | ForEach-Object Value) -join "`n") + "`n"); $o = Run Files; Check '채운 사전 등록과 같음' (-not $code -and $o -match '사본과 같습니다') $o
[IO.File]::WriteAllText($book, [IO.File]::ReadAllText($book).Replace('NODE-5', '없음')); $o = Run Files; Check '자기 관측 별칭이 다르면 거절' ($code -and $o -match 'NODE-5') $o; Remove-Item $book
Add-Content "$copy\fieldtrial\observer-targets.json" ' '; $o = Run Files; Check '다른 파일은 덮지 않음' ($code -and $o -match '다른 내용이 이미') $o; Remove-Item "$copy\fieldtrial\observer-targets.json"; $o = Run Files; Check '빠진 것만 다시 놓음' (-not $code) $o
# NB-201이 놓는 것과 같은 파일. 이 PC가 PC3를 겸하므로, 제품 파일의 사본에서 자기 주소를 묻는 함수만 PC3 주소를 빼게 한다
foreach ($one in 'targets.json', 'reader.json', 'ca.pem') { Copy-Item "$copy\fieldtrial\observer-$one" "$obs\$one" }; $tested = "$obs\external_monotonic_observer.py"; Copy-Item "$env:GITHUB_WORKSPACE\product\tools\external_monotonic_observer.py" $tested
[IO.File]::WriteAllText("$obs\ca.pem", [IO.File]::ReadAllText('C:\login\ca.cer'))
$o = Run Start; Check '인증서가 관측기의 CA에 없으면 거절' ($code -and $o -match 'ca.pem에 이 수신부') $o
Copy-Item "$copy\fieldtrial\observer-ca.pem" "$obs\ca.pem" -Force
icacls "$root\gate.key" /grant '*S-1-5-32-545:R' | Out-Null; $o = Run Start; Check '권한이 바뀌면 거절' ($code -and $o -match '권한이 정한 것과') $o; icacls "$root\gate.key" /reset | Out-Null
$o = Run Start; Check 'PC3가 닫혀 있으면 끄고 알림' ($code -and $o -match 'PC3가 거절' -and -not (Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 18444)) $o
Set-Way $true
$hold = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 18082); $hold.Start(); $o = Run Start; Check '통로 포트를 남이 쓰면 거절' ($code -and $o -match '다른 프로그램') $o; $hold.Stop()
$hold = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 18443); $hold.Start(); $o = Run Start; Check '화면이 열려 있으면 거절' ($code -and $o -match 'NB-199e') $o; $hold.Stop()
$curl = { param($port) $ErrorActionPreference = 'Continue'; & curl.exe -s -m 8 -o NUL -w '%{http_code} %{errormsg}' -H "Authorization: Bearer $token" "http://127.0.0.1:$port/v1/projects/$project/nodes" }
$o = & $curl 8080; Check 'PC3 API의 대역이 답함' ($o -match '^200') "$o $($api.HasExited)"
$o = Run Start; Check '제품의 검사가 이 PC와 겹치는 PC3를 거절하면 끔' ($code -and $o -match '읽지 못했습니다') $o
Add-Content $tested "`n_all = local_host_addresses`ndef local_host_addresses():`n    return frozenset(a for a in _all() if a != '$me') | {'$own5'}"
'' | Set-Content C:\silent; $o = Run Start; Check '한 노드의 신호가 확인되지 않으면 끔' ($code -and $o -match 'READ 4' -and -not (Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 18444)) $o; Remove-Item C:\silent
$o = Run Start; Check 'Start' (-not $code -and $o -match 'LINK READY') $o; $o
Get-ChildItem "$root\state" | ForEach-Object { Get-Content $_.FullName }
$o = Run Start; Check '두 번째 Start 거절' ($code -and $o -match '이미 켜져') $o
Check '루프백에만 열림' (-not (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 -and $_.LocalAddress -ne '127.0.0.1' }))
$own = (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 }).OwningProcess | ForEach-Object { (Invoke-CimMethod -InputObject (Get-CimInstance Win32_Process -Filter "ProcessId=$_") -MethodName GetOwner).User }
Check 'Local Service로 돎' ($own.Count -eq 2 -and -not ($own | Where-Object { $_ -ne 'LOCAL SERVICE' })) $own
# 제품의 관측기가 쓰는 전송을 그대로 쓴다
[IO.File]::WriteAllText('C:\ask.py', @'
import sys; sys.path.insert(0, sys.argv[1])
import external_monotonic_observer as o
send = o.https_transport(sys.argv[2])
print(send('GET', 'https://127.0.0.1:18444/v1/projects/' + sys.argv[3] + '/nodes', {'Authorization': 'Bearer GOODTOKEN-0123456789', 'Accept': 'application/json'}, None, 2.5))
'@)
$ask = { $ErrorActionPreference = 'Continue'; & $python -I -B C:\ask.py "$env:GITHUB_WORKSPACE\product\tools" "$obs\ca.pem" $project 2>&1 | Out-String }
$o = & $ask; Check '제품의 전송으로 읽음' ($o -match "^\(200, b'\{.items") $o
Restart-Service sshd -Force; Get-CimInstance Win32_Process -Filter "Name='sshd-session.exe' OR Name='sshd.exe'" | Where-Object { $_.ProcessId -ne (Get-CimInstance Win32_Service -Filter "Name='sshd'").ProcessId } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep 12; $o = & $ask; Check '끊긴 뒤 스스로 다시 이음' ($o -match '^\(200') $o
$o = Run Check; Check 'Check가 끊긴 시간을 보여 줌' (-not $code -and $o -match 'LINK ON' -and $o -match '횟수 [1-9]') $o; $o
Start-ScheduledTask SaintVisionObserver; Start-Sleep 2
foreach ($a in 'Stop', 'Remove', 'Start') { $o = Run $a; Check "관측 중 $a 거절" ($code -and $o -match '관측이') $o }
$o = & $ask; Check '관측 중 그대로 이어져 있음' ($o -match '^\(200') $o
Stop-ScheduledTask SaintVisionObserver; Start-Sleep 2
$o = Run Stop; Check 'Stop' (-not $code -and $o -match 'LINK STOPPED' -and -not (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 }) -and -not (Get-Process ssh -ErrorAction SilentlyContinue)) $o
$o = Run Stop; Check '다시 Stop' (-not $code -and $o -match 'LINK STOPPED') $o
$text = (Get-ChildItem "$root\state" | ForEach-Object { Get-Content $_.FullName }) -join ' '; Check '기록에 토큰과 주소가 없음' ($text -and $text -notmatch 'GOODTOKEN|Bearer|prj_' -and -not $text.Contains($me))
$o = Run Remove; Check 'Remove' (-not $code -and -not (Test-Path "$root\gate.key") -and -not (Test-Path "$root\link.identity") -and -not (Test-Path $secret) -and -not (Test-Path $paper) -and (Get-ChildItem "$root\state") -and -not (Get-ScheduledTask | Where-Object TaskName -eq SaintVisionObserverLink)) $o
$stray = "$root\gate.key.unused-0123", "$root\identity-4567"; $stray | ForEach-Object { [IO.File]::WriteAllText($_, 'kept') }; $o = Run Remove; Check '남은 열쇠가 있으면 지우지 않고 다 지웠다고도 하지 않음' ($code -and $o -notmatch 'LINK REMOVED' -and $o -match '남음 .*gate\.key\.unused-0123' -and $o -match '남음 .*identity-4567' -and [IO.File]::ReadAllText($stray[0]) -ceq 'kept' -and [IO.File]::ReadAllText($stray[1]) -ceq 'kept') $o
Remove-Item $stray; $o = Run Remove; Check '치운 뒤에는 Remove' (-not $code -and $o -match 'LINK REMOVED') $o
$o = Run Prepare; Check '다시 준비하면 새 열쇠' (-not $code -and $o -match 'LINK PREPARED' -and -not $o.Contains($pub)) $o
# 같은 일을 문서의 블록 그대로 PowerShell 5.1 창에 붙여서 한다
$pub = [regex]::Match($o, 'ssh-ed25519 [A-Za-z0-9+/=]+').Value; [IO.File]::WriteAllText('C:\keys\kept', "$pub`n"); Set-Way $true
Copy-Item $screen "$env:LOCALAPPDATA\SaintVisionScreen" -Recurse; Copy-Item $issue "$env:USERPROFILE\SaintVisionIssuance" -Recurse; Remove-Item "$copy\fieldtrial\observer-*.json", "$copy\fieldtrial\observer-ca.pem"
& $python -m pip install -q pywinpty
function Paste($Block, $Do, $More) { $was = $ErrorActionPreference; $ErrorActionPreference = 'Continue'; $o = & $python -B "$PSScriptRoot\win_paste.py" $Block $copy $Do $More 2>&1 | Out-String; $ErrorActionPreference = $was; $script:code = $LASTEXITCODE; $o }
$o = Paste nb336 -; Check '창에 붙임: NB-336은 같은 열쇠를 다시 보여 줌' (-not $code -and $o -match 'LINK PREPARED' -and $o.Contains($pub)) $o
$o = Paste nb308 -; Check '창에 붙임: NB-308은 비밀값 전에는 거절' ($code -and -not (Test-Path "$copy\fieldtrial\observer-reader.json")) $o
$o = Paste nb306pc5 - seal; Check '창에 붙임: NB-306' (-not $code -and $o -match 'SECRET PLACED' -and -not $o.Contains($word) -and [IO.File]::ReadAllText($secret) -ceq $word) $o
$o = Paste nb308 -; Check '창에 붙임: NB-308' (-not $code -and $o -match 'OBSERVER FILES READY') $o
foreach ($one in 'targets.json', 'reader.json', 'ca.pem') { Copy-Item "$copy\fieldtrial\observer-$one" "$obs\$one" -Force }
foreach ($step in @(('Start', 'LINK READY'), ('Check', 'LINK ON'), ('Stop', 'LINK STOPPED'), ('Remove', 'LINK REMOVED'))) { $o = Paste nb337 $step[0]; Check "창에 붙임: NB-337 $($step[0])" (-not $code -and $o -match $step[1]) $o }
Add-Content "$copy\fieldtrial\Initialize-ObserverLink.ps1" '#'; $o = Paste nb337 Check; Check '창에 붙임: 바뀐 도구는 부르지 않음' ($code -and $o -notmatch 'LINK O') $o
Copy-Item $tool "$copy\fieldtrial\" -Force; $null = Run Prepare
$null = Register-ScheduledTask -TaskName SaintVisionObserverLink -TaskPath '\' -Action $act; $o = Run Start; Check '남의 예약 작업은 건드리지 않음' ($code -and $o -match '만들지 않은 예약 작업') $o
Stop-Process $api.Id, $idp.Id
"RESULT $(if ($bad) { 'FAIL' } else { 'PASS' }) $bad"; exit [int][bool]$bad
