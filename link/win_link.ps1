# 일회용 Windows에서 Initialize-ObserverLink.ps1을 진짜 예약 작업, Local Service, ssh.exe와 sshd로 본다. 화면 설정과 PC3의 API는 대역이다.
$ErrorActionPreference = 'Stop'; $bad = 0
function Check($Name, $Ok, $Seen = '') { if ($Ok) { "ok   $Name" } else { "FAIL $Name"; "     $(("$Seen" -replace '\s+', ' '))"; $script:bad++ } }
$tool = "$PSScriptRoot\Initialize-ObserverLink.ps1"; $copy = 'C:\copy'; $screen = 'C:\screen'; $root = "$env:ProgramData\SaintVisionObserverLink"; $obs = "$env:ProgramData\SaintVisionObserver"
function Run($Action) { $was = $ErrorActionPreference; $ErrorActionPreference = 'Continue'; $o = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tool $Action -Copy $copy -Screen $screen 2>&1 | Out-String; $ErrorActionPreference = $was; $script:code = $LASTEXITCODE; $o }
$python = 'C:\Py\python.exe'; $me = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(10|172|192)\.' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1).IPAddress; "address $me"
# PC3 대역: sshd와 8080의 API
if (-not (Test-Path "$env:SystemRoot\System32\OpenSSH\sshd.exe")) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }
$null = New-Item -ItemType Directory C:\keys, $copy\fieldtrial, $screen, $obs, "$env:ProgramData\ssh" -Force
New-LocalUser 'sv-screen' -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null
function Set-Way([bool]$Open) { if ($Open) { Copy-Item C:\keys\kept C:\keys\sv-screen -Force } else { [IO.File]::WriteAllText('C:\keys\sv-screen', "# closed`n") } }
[IO.File]::WriteAllText("$env:ProgramData\ssh\sshd_config", "AuthorizedKeysFile C:/keys/%u`nStrictModes no`nPasswordAuthentication no`nAllowTcpForwarding local`nPermitOpen 127.0.0.1:8080`nLogLevel VERBOSE`n")
Restart-Service sshd -Force   # 2025 runs it from the start with its own settings
[IO.File]::WriteAllText('C:\api.py', @'
from http.server import *
class H(BaseHTTPRequestHandler):
    def do_GET(s):
        good = s.headers.get('Authorization') == 'Bearer GOODTOKEN'; b = b'{"items":[],"observedAt":"x"}' if good else b'{"detail":"no"}'
        s.send_response(200 if good else 401); s.send_header('Content-Length', str(len(b))); s.end_headers(); s.wfile.write(b)
ThreadingHTTPServer(('127.0.0.1', 8080), H).serve_forever()
'@)
$api = Start-Process $python '-I C:\api.py' -PassThru -WindowStyle Hidden
# 화면 설정과 관측 준비의 대역
$host1 = ([IO.File]::ReadAllText("$env:ProgramData\ssh\ssh_host_ed25519_key.pub") -split ' ')[0..1] -join ' '
[IO.File]::WriteAllText("$screen\known_hosts", "sv-screen-pc3 $host1`n")
$site = { param($ip) [IO.File]::WriteAllText("$screen\screen.json", (@{ pc3 = $ip; pins = @{ known_hosts = (Get-FileHash "$screen\known_hosts").Hash.ToLower() } } | ConvertTo-Json)) }
& $site $me
Copy-Item "$PSScriptRoot\observer_link.py" "$copy\fieldtrial\"
$o = Run Start; Check '준비 전 Start 거절' ($code -and $o -match '준비되지 않았습니다') $o
Add-Content "$copy\fieldtrial\observer_link.py" '#'; $o = Run Prepare; Check '바뀐 프로그램 거절' ($code -and $o -match '검토된 파일과 다릅니다' -and -not (Test-Path $root)) $o
Copy-Item "$PSScriptRoot\observer_link.py" "$copy\fieldtrial\" -Force
$o = Run Prepare; Check 'Prepare' (-not $code -and $o -match 'LINK PREPARED') $o; $o
Check '개인 열쇠가 화면에 없음' ($o -notmatch 'PRIVATE')
$pub = [regex]::Match($o, 'ssh-ed25519 [A-Za-z0-9+/=]+').Value; [IO.File]::WriteAllText('C:\keys\kept', "$pub`n"); Set-Way $false
[IO.File]::WriteAllText('C:\pub', "$pub`n"); Check '지문이 ssh-keygen과 같음' ($o.Contains((& ssh-keygen.exe -lf C:\pub).Split(' ')[1])) $o
$sums = { (Get-ChildItem $root -File | Get-FileHash | ForEach-Object { $_.Hash }) -join '' }; $was = & $sums
$o2 = Run Prepare; Check '다시 붙여도 그대로' (-not $code -and (& $sums) -ceq $was -and $o2 -ceq $o) $o2
& $site '10.9.9.9'; $o = Run Prepare; Check '다른 주소는 덮지 않음' ($code -and $o -match '다른 내용이 이미' -and (& $sums) -ceq $was) $o; & $site $me
Check '수신부 폴더를 보통 사용자가 읽지 못함' (-not ((Get-Acl "$root\gate.key").Access | Where-Object { $_.IdentityReference -match 'Users|Everyone|Authenticated' }))
$o = Run Start; Check '관측 준비 전 Start 거절' ($code -and $o -match 'NB-201을 먼저') $o
$act = New-ScheduledTaskAction -Execute $python -Argument '-I -c "import time; time.sleep(600)"'; $null = Register-ScheduledTask -TaskName SaintVisionObserver -TaskPath '\' -Action $act -Principal (New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount)
$project = 'prj_' + '0' * 25 + '1'
[IO.File]::WriteAllText("$obs\reader.json", (@{ apiBaseUrl = 'https://127.0.0.1:18444'; projectId = $project } | ConvertTo-Json))
[IO.File]::WriteAllText("$obs\ca.pem", "-----BEGIN CERTIFICATE-----`nAAAA`n-----END CERTIFICATE-----`n")
$o = Run Start; Check '인증서가 관측기의 CA에 없으면 거절' ($code -and $o -match 'ca.pem에 이 수신부') $o
Copy-Item "$root\gate.pem" "$obs\ca.pem" -Force
icacls "$root\gate.key" /grant '*S-1-5-32-545:R' | Out-Null; $o = Run Start; Check '권한이 바뀌면 거절' ($code -and $o -match '권한이 정한 것과') $o; icacls "$root\gate.key" /reset | Out-Null
$o = Run Start; Check 'PC3가 닫혀 있으면 끄고 알림' ($code -and $o -match 'PC3가 거절' -and -not (Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq 18444)) $o
Set-Way $true
$hold = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 18082); $hold.Start(); $o = Run Start; Check '통로 포트를 남이 쓰면 거절' ($code -and $o -match '다른 프로그램') $o; $hold.Stop()
$hold = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 18443); $hold.Start(); $o = Run Start; Check '화면이 열려 있으면 거절' ($code -and $o -match 'NB-199e') $o; $hold.Stop()
$curl = { param($port) $ErrorActionPreference = 'Continue'; & curl.exe -s -m 8 -o NUL -w '%{http_code} %{errormsg}' -H 'Authorization: Bearer GOODTOKEN' "http://127.0.0.1:$port/v1/projects/$project/nodes" }
$o = & $curl 8080; Check 'PC3 API의 대역이 답함' ($o -match '^200') "$o $($api.HasExited)"
$null = New-Item -ItemType Directory C:\diag; & ssh-keygen.exe -q -t ed25519 -N '""' -f C:\diag\id; Add-Content C:\keys\sv-screen ([IO.File]::ReadAllText('C:\diag\id.pub'))
& $python -B "$PSScriptRoot\win_diag.py" $me
$o = Run Start; Check 'Start' (-not $code -and $o -match 'LINK READY') $o; $o
if ($code) { Start-ScheduledTask SaintVisionObserverLink; Start-Sleep 6; & $python -B "$PSScriptRoot\win_diag.py" $me receiver; exit 1 }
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
print(send('GET', 'https://127.0.0.1:18444/v1/projects/' + sys.argv[3] + '/nodes', {'Authorization': 'Bearer GOODTOKEN', 'Accept': 'application/json'}, None, 2.5))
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
$o = Run Remove; Check 'Remove' (-not $code -and -not (Test-Path "$root\gate.key") -and -not (Test-Path "$root\link.identity") -and (Get-ChildItem "$root\state") -and -not (Get-ScheduledTask | Where-Object TaskName -eq SaintVisionObserverLink)) $o
$o = Run Prepare; Check '다시 준비하면 새 열쇠' (-not $code -and $o -match 'LINK PREPARED' -and -not $o.Contains($pub)) $o
$null = Register-ScheduledTask -TaskName SaintVisionObserverLink -TaskPath '\' -Action $act; $o = Run Start; Check '남의 예약 작업은 건드리지 않음' ($code -and $o -match '만들지 않은 예약 작업') $o
Stop-Process $api.Id
"RESULT $(if ($bad) { 'FAIL' } else { 'PASS' }) $bad"; exit [int][bool]$bad
