<#
S16 관측 수신부. 사용자가 PC5 관리자 PowerShell에서 직접 실행한다. PC5의 127.0.0.1:18444만 열고, 전용 SSH 통로로 PC3의 127.0.0.1:8080에 노드 목록 조회 하나만 넘긴다.
  Prepare  폴더, 전용 SSH 열쇠, 127.0.0.1용 인증서를 만든다. 아무 데도 접속하지 않는다. 개인 열쇠는 화면에 나오지 않는다
  Start    수신부를 켜고, 통로와 인증서와 PC3의 API까지 닿는지 본다. 관측은 시작하지 않는다
  Check    지금 상태와 끊긴 시간을 보여 준다
  Stop     수신부를 끄고 끊긴 시간을 보여 준다. 기록은 남긴다
  Remove   예약 작업과 개인 열쇠를 지운다. 기록은 남긴다
이미 있는 것이 다르면 덮어쓰거나 지우지 않고 멈춘다.
#>
#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory)][ValidateSet('Prepare', 'Start', 'Check', 'Stop', 'Remove')][string]$Action,
    [Parameter(Mandatory)][string]$Copy,
    [string]$Screen = (Join-Path $env:LOCALAPPDATA 'SaintVisionScreen')
)
$ErrorActionPreference = 'Stop'
$program = '13ff72b1158b82ef76fb6ffa5d2c24115e88688d9241219fd61d6dd8037ef83b'
$name = 'SaintVisionObserverLink'
$root = Join-Path $env:ProgramData $name
$state = Join-Path $root 'state'
$observer = Join-Path $env:ProgramData 'SaintVisionObserver'
$runner = Join-Path $root 'observer_link.py'
$arguments = '-I -B "' + $runner + '"'
$marker = 'SaintVision S16 observation link'
$origin = 'https://127.0.0.1:18444'
function Stop-Here($Text) { throw "중단: $Text" }
function Get-Sha($Path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower() }
function New-Private($Read) { # 관리자와 SYSTEM은 모두, 수신부 계정(Local Service)은 정한 만큼만. 상위 폴더의 권한은 물려받지 않는다
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
    foreach ($who in @(('S-1-5-18', 'FullControl'), ('S-1-5-32-544', 'FullControl'), ('S-1-5-19', $Read))) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule (New-Object Security.Principal.SecurityIdentifier $who[0]), $who[1], 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    }
    , $acl
}
function Get-Rules($Acl) { (@($Acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | ForEach-Object { "$($_.IdentityReference.Value) $($_.AccessControlType) $($_.PropagationFlags) $([int]$_.FileSystemRights)" }) | Sort-Object) -join ';' }
function Test-Private($Path, $Read) { # 폴더와 파일의 소유자와 권한이 만든 그대로인지
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Here "연결된 경로입니다: $Path" }
    $acl = $item.GetAccessControl()
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -cne 'S-1-5-32-544' -or ($item.PSIsContainer -and -not $acl.AreAccessRulesProtected) -or (Get-Rules $acl) -cne (Get-Rules (New-Private $Read))) {
        Stop-Here "소유자나 권한이 정한 것과 다릅니다. 바꾸지 않았습니다: $Path"
    }
}
function New-Folder($Path, $Read) {
    if (-not (Test-Path -LiteralPath $Path)) { $null = [IO.Directory]::CreateDirectory($Path, (New-Private $Read)) }
    if (-not (Get-Item -LiteralPath $Path -Force).PSIsContainer) { Stop-Here "폴더가 아닙니다: $Path" }
    Test-Private $Path $Read
}
function Write-New($Path, [byte[]]$Bytes) { # 같은 내용이면 그대로, 다르면 거절
    if (-not (Test-Path -LiteralPath $Path)) {
        $part = "$Path.new-" + [guid]::NewGuid().ToString('N')
        $stream = [IO.File]::Open($part, 'CreateNew'); try { $stream.Write($Bytes, 0, $Bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
        Set-Owner $part
        [IO.File]::Move($part, $Path)
    } elseif ([Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) -cne [Convert]::ToBase64String($Bytes)) { Stop-Here "다른 내용이 이미 있습니다: $Path" }
}
function Set-Owner($Path) {
    $acl = [IO.File]::GetAccessControl($Path); $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544')); [IO.File]::SetAccessControl($Path, $acl)
}
function Get-Pem($Kind, [byte[]]$Der) {
    $text = [Convert]::ToBase64String($Der) -replace '(.{64})', "`$1`n"
    [Text.Encoding]::ASCII.GetBytes("-----BEGIN $Kind-----`n" + $text.TrimEnd("`n") + "`n-----END $Kind-----`n")
}
function Find-Task($Which) { Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq $Which }
function Test-Busy($Which) { $one = Find-Task $Which; $one -and $one.State -in 'Running', 'Queued' }
function Get-Line($Path) { # 공유해서 연다. 수신부가 쓰는 중에도 읽는다
    $stream = [IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite'); $reader = New-Object IO.StreamReader $stream
    try { $reader.ReadToEnd() -split "`n" | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json } } finally { $reader.Dispose() }
}
function Get-When($Text) { [DateTimeOffset]::ParseExact($Text, "yyyy-MM-dd'T'HH:mm:ss'Z'", [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::AssumeUniversal) }
function Show-Log($Path) { # 끊긴 때와 다시 이은 때. 판정은 관측기가 한다
    $rows = @(Get-Line $Path); $from = $null; $lost = 0; $sum = 0.0; $seen = $false
    "기록: $Path"
    foreach ($row in $rows) {
        if ($row.event -ceq 'up') {
            if ($from -and $seen) { $gap = ((Get-When $row.utc) - (Get-When $from.utc)).TotalSeconds; $lost++; $sum += $gap; "  끊김 $($from.utc)  다시 이음 $($row.utc)  $gap 초" }
            $from = $null; $seen = $true
        } elseif ($row.event -ceq 'down' -and -not $from) { $from = $row }
        elseif ($row.event -ceq 'stop') { "  끝 $($row.utc)  $($row.why)" }
    }
    if ($from) { "  끊김 $($from.utc)  아직 이어지지 않음 ($(@($rows | Where-Object event -ceq 'down')[-1].why))" }
    "LINK LOG 처음 이은 뒤 끊겼다 이어진 횟수 $lost, 그 시간의 합 $sum 초"
}
function Get-Latest { Get-ChildItem -LiteralPath $state -Filter '*.jsonl' | Sort-Object Name | Select-Object -Last 1 }
function Test-Ready { # 켜기 전에 놓은 것이 모두 그대로인지
    Test-Private $root 'ReadAndExecute'; Test-Private $state 'Modify'
    foreach ($one in 'observer_link.py', 'pc3', 'known_hosts', 'link.identity', 'link.identity.pub', 'gate.key', 'gate.pem') {
        if (-not (Test-Path -LiteralPath (Join-Path $root $one) -PathType Leaf)) { Stop-Here "준비되지 않았습니다. Prepare를 먼저 합니다: $one" }
        Test-PrivateFile (Join-Path $root $one)
    }
    if ((Get-Sha $runner) -cne $program) { Stop-Here 'observer_link.py가 검토된 파일과 다릅니다' }
}
function Test-PrivateFile($Path) {
    $item = Get-Item -LiteralPath $Path -Force; $acl = $item.GetAccessControl()
    $want = (Get-Rules (New-Private 'ReadAndExecute'))
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -cne 'S-1-5-32-544' -or (Get-Rules $acl) -cne $want) { Stop-Here "소유자나 권한이 정한 것과 다릅니다. 바꾸지 않았습니다: $Path" }
}
function Get-Managed { # 이 도구가 만든 예약 작업만 다룬다
    $task = Find-Task $name
    if ($task -and ($task.Description -cne $marker -or $task.Actions.Count -ne 1 -or $task.Actions[0].Arguments -cne $arguments -or $task.Principal.UserId -notin 'LOCAL SERVICE', 'S-1-5-19', 'NT AUTHORITY\LOCAL SERVICE')) { Stop-Here "이 도구가 만들지 않은 예약 작업입니다. 바꾸지 않았습니다: $name" }
    $task
}

if ($Action -eq 'Prepare') {
    $source = Join-Path $Copy 'fieldtrial\observer_link.py'
    if (-not (Test-Path -LiteralPath $source -PathType Leaf) -or (Get-Sha $source) -cne $program) { Stop-Here "observer_link.py가 없거나 검토된 파일과 다릅니다: $source" }
    # 주소와 PC3의 서버 열쇠는 화면(NB-199)이 이미 대조해 쓰는 것을 그대로 가져온다
    $site = Join-Path $Screen 'screen.json'; $known = Join-Path $Screen 'known_hosts'
    foreach ($one in $site, $known) { if (-not (Test-Path -LiteralPath $one -PathType Leaf)) { Stop-Here "화면 설정이 없습니다. NB-199c를 마친 계정의 관리자 창인지 봅니다: $one" } }
    $given = Get-Content -LiteralPath $site -Raw | ConvertFrom-Json
    if ((Get-Sha $known) -cne $given.pins.known_hosts) { Stop-Here 'PC3의 서버 열쇠 기록이 화면의 봉인과 다릅니다' }
    $line = [IO.File]::ReadAllText($known).Trim()
    if ($line -cnotmatch '^sv-screen-pc3 ssh-ed25519 [A-Za-z0-9+/=]+$' -or $given.pc3 -cnotmatch '^\d{1,3}(\.\d{1,3}){3}$') { Stop-Here '화면 설정의 모양이 이상합니다' }
    New-Folder $root 'ReadAndExecute'; New-Folder $state 'Modify'
    Write-New $runner ([IO.File]::ReadAllBytes($source))
    Write-New (Join-Path $root 'pc3') ([Text.Encoding]::ASCII.GetBytes($given.pc3))
    Write-New (Join-Path $root 'known_hosts') ([Text.Encoding]::ASCII.GetBytes("$line`n"))
    $identity = Join-Path $root 'link.identity'
    if (-not (Test-Path -LiteralPath $identity)) {
        $fresh = Join-Path $root ('identity-' + [guid]::NewGuid().ToString('N'))
        & "$env:SystemRoot\System32\OpenSSH\ssh-keygen.exe" -q -t ed25519 -N '""' -C sv-observe -f $fresh
        if ($LASTEXITCODE) { Stop-Here 'SSH 열쇠를 만들지 못했습니다' }
        # 공개 열쇠를 먼저 놓는다. 그 사이에 끊기면 다음에 새 짝으로 다시 만든다
        if (Test-Path -LiteralPath "$identity.pub") { [IO.File]::Move("$identity.pub", "$identity.pub.unused-" + [guid]::NewGuid().ToString('N')) }
        # ssh-keygen은 만든 계정만 읽게 권한을 좁힌다. 수신부 계정도 읽도록 폴더의 권한을 물려받는 새 파일로 옮긴다
        Write-New "$identity.pub" ([IO.File]::ReadAllBytes("$fresh.pub")); Write-New $identity ([IO.File]::ReadAllBytes($fresh))
        [IO.File]::Delete($fresh); [IO.File]::Delete("$fresh.pub")
    }
    $key = Join-Path $root 'gate.key'; $pem = Join-Path $root 'gate.pem'
    if (-not (Test-Path -LiteralPath $pem)) {
        if (Test-Path -LiteralPath $key) { [IO.File]::Move($key, "$key.unused-" + [guid]::NewGuid().ToString('N')) }   # 인증서를 놓기 전에 끊긴 것. 쓰인 적이 없다
        $how = New-Object Security.Cryptography.CngKeyCreationParameters; $how.ExportPolicy = 'AllowPlaintextExport'
        $raw = [Security.Cryptography.CngKey]::Create([Security.Cryptography.CngAlgorithm]::ECDsaP256, $null, $how)
        $ec = New-Object Security.Cryptography.ECDsaCng $raw
        $ask = New-Object Security.Cryptography.X509Certificates.CertificateRequest 'CN=PC5 observation link', $ec, ([Security.Cryptography.HashAlgorithmName]::SHA256)
        $ask.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509BasicConstraintsExtension $false, $false, 0, $true))
        $ask.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509KeyUsageExtension 'DigitalSignature', $true))
        $use = New-Object Security.Cryptography.OidCollection; $null = $use.Add((New-Object Security.Cryptography.Oid '1.3.6.1.5.5.7.3.1'))
        $ask.CertificateExtensions.Add((New-Object Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension $use, $false))
        $san = New-Object Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder; $san.AddIpAddress([Net.IPAddress]::Loopback)
        $ask.CertificateExtensions.Add($san.Build($false))
        $now = [DateTimeOffset]::UtcNow
        $made = $ask.CreateSelfSigned($now.AddMinutes(-5), $now.AddDays(30))
        Write-New $key (Get-Pem 'PRIVATE KEY' $raw.Export([Security.Cryptography.CngKeyBlobFormat]::Pkcs8PrivateBlob))
        Write-New $pem (Get-Pem 'CERTIFICATE' $made.RawData)
        $ec.Dispose(); $raw.Dispose(); $made.Dispose()
    }
    Test-Ready
    $cert = New-Object Security.Cryptography.X509Certificates.X509Certificate2 $pem
    if ($cert.NotAfter.ToUniversalTime() -lt [DateTime]::UtcNow.AddDays(3)) { Stop-Here "인증서가 사흘 안에 끝납니다. Remove를 한 뒤 다시 준비합니다: $($cert.NotAfter.ToUniversalTime().ToString('u'))" }
    if ([IO.File]::ReadAllText("$identity.pub") -cnotmatch '^(ssh-ed25519 [A-Za-z0-9+/=]+) sv-observe\s*$') { Stop-Here 'SSH 공개 열쇠를 읽지 못했습니다' }
    $pub = $Matches[1]
    $sha = [Security.Cryptography.SHA256]::Create()
    "PC3: $($given.pc3)"
    "GATE $(([BitConverter]::ToString($sha.ComputeHash($cert.RawData)) -replace '-').ToLower()) 만료 $($cert.NotAfter.ToUniversalTime().ToString('u'))"
    "지문 SHA256:$([Convert]::ToBase64String($sha.ComputeHash([Convert]::FromBase64String($pub.Split(' ')[1]))).TrimEnd('='))"
    'PC3의 NB-335에 붙일 공개 열쇠(비밀이 아님):'
    $pub
    'LINK PREPARED. 아직 아무것도 켜지지 않았습니다'
    return
}

if (-not (Test-Path -LiteralPath $root)) { Stop-Here '준비되지 않았습니다. Prepare를 먼저 합니다' }
$task = Get-Managed

if ($Action -eq 'Start') {
    Test-Ready
    if (Test-Busy 'SaintVisionObserver') { Stop-Here '관측이 이미 돌고 있습니다. 바꾸지 않았습니다' }
    if (Test-Busy $name) { Stop-Here '수신부가 이미 켜져 있습니다. Check로 봅니다' }
    if (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18081, 18443 }) { Stop-Here 'PC5 화면이 열려 있습니다. NB-199e로 먼저 닫습니다' }
    if (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 }) { Stop-Here '18082나 18444를 다른 프로그램이 쓰고 있습니다' }
    $watch = Find-Task 'SaintVisionObserver'
    if (-not $watch) { Stop-Here '관측이 준비되지 않았습니다. NB-201을 먼저 합니다' }
    $python = $watch.Actions[0].Execute      # NB-201이 이미 본 Python
    $reader = Get-Content -LiteralPath (Join-Path $observer 'reader.json') -Raw | ConvertFrom-Json
    if ($reader.apiBaseUrl -cne $origin) { Stop-Here "reader.json의 apiBaseUrl이 $origin 이 아닙니다" }
    if (-not ([IO.File]::ReadAllText((Join-Path $observer 'ca.pem')) -replace "`r").Contains([IO.File]::ReadAllText((Join-Path $root 'gate.pem')).Trim())) { Stop-Here '관측기의 ca.pem에 이 수신부의 인증서가 없습니다' }
    if (-not $task) {
        $act = New-ScheduledTaskAction -Execute $python -Argument $arguments
        $who = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
        $set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 27) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        $null = Register-ScheduledTask -TaskName $name -TaskPath '\' -Description $marker -Action $act -Principal $who -Settings $set
    } elseif ($task.Actions[0].Execute -cne $python) { Stop-Here '다른 Python으로 등록되어 있습니다. Remove를 한 뒤 다시 준비합니다' }
    $before = @(Get-ChildItem -LiteralPath $state -Filter '*.jsonl' | ForEach-Object Name)
    Start-ScheduledTask -TaskName $name -TaskPath '\'
    $log = $null; $last = $null
    for ($i = 0; $i -lt 90 -and $last -cne 'up'; $i++) {
        Start-Sleep -Milliseconds 500
        $log = Get-ChildItem -LiteralPath $state -Filter '*.jsonl' | Where-Object Name -notin $before | Select-Object -First 1
        if ($log) { $row = @(Get-Line $log.FullName)[-1]; $last = $row.event; if ($last -ceq 'stop') { break } }
    }
    $why = if (-not $log) { '수신부가 시작되지 않았습니다' } elseif ($last -cne 'up') { if ($row.why -ceq 'denied') { 'PC3가 거절했습니다. NB-335의 open과 공개 열쇠를 봅니다' } else { "PC3에 이어지지 않았습니다($($row.why))" } }
    if (-not $why) {
        # 관측기와 같은 CA 파일로, 쓸모없는 토큰을 보내 API 자신의 거절(401과 내용)이 오는지 본다. 다른 경로는 여기서 막혀야 한다
        $code = @'
import http.client, json, ssl, sys
root, project = sys.argv[1:]
def ask(path):
    c = http.client.HTTPSConnection('127.0.0.1', 18444, timeout=10, context=ssl.create_default_context(cafile=root + r'\ca.pem'))
    c.request('GET', path, headers={'Authorization': 'Bearer ' + 'check-only.' * 4, 'Accept': 'application/json'}); r = c.getresponse(); return f'{r.status}/{len(r.read()) > 0}'
print(ask(f'/v1/projects/{project}/nodes'), ask('/readyz'))
'@
        $seen = & $python -I -B -c $code $observer $reader.projectId
        if ($LASTEXITCODE -or $seen -cne '401/True 404/False') { $why = "통로는 이어졌지만 PC3의 API가 예상한 답을 하지 않았습니다: $seen" }
    }
    if ($why) {
        Stop-ScheduledTask -TaskName $name -TaskPath '\'
        Stop-Here "$why. 수신부를 껐습니다"
    }
    "기록: $($log.FullName)"
    'LINK READY. 관측은 아직 시작되지 않았습니다'
    return
}
if ($Action -eq 'Check') {
    $log = Get-Latest; if (-not $log) { Stop-Here '켠 기록이 없습니다' }
    Show-Log $log.FullName
    if (Test-Busy $name) { 'LINK ON' } else { 'LINK OFF' }
    return
}
if (Test-Busy 'SaintVisionObserver') { Stop-Here '관측이 돌고 있습니다. 끝난 뒤에 합니다. 바꾸지 않았습니다' }
if (Test-Busy $name) {
    Stop-ScheduledTask -TaskName $name -TaskPath '\'
    for ($i = 0; $i -lt 60 -and ((Test-Busy $name) -or (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 })); $i++) { Start-Sleep -Milliseconds 500 }
}
if ((Test-Busy $name) -or (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18082, 18444 })) { Stop-Here '수신부가 꺼졌는지 확인하지 못했습니다' }
if ($Action -eq 'Stop') { $log = Get-Latest; if ($log) { Show-Log $log.FullName }; 'LINK STOPPED'; return }
if ($task) { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false }
foreach ($one in 'link.identity', 'link.identity.pub', 'gate.key', 'gate.pem') { $path = Join-Path $root $one; if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path } }
"LINK REMOVED. 기록은 남겼습니다: $state"
