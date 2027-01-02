<#
S16 관측 수신부. 사용자가 PC5 관리자 PowerShell에서 직접 실행한다. PC5의 127.0.0.1:18444만 열고, 전용 SSH 통로로 PC3의 127.0.0.1:8080에 노드 목록 조회 하나만 넘긴다.
  Prepare  폴더, 전용 SSH 열쇠, 127.0.0.1용 인증서를 만든다. 아무 데도 접속하지 않는다. 개인 열쇠는 화면에 나오지 않는다
  Secret   PC3의 NB-306이 이 창의 임시 열쇠로 잠근 조회 계정의 비밀값을 받아 관측 계정만 읽는 파일에 둔다. 비밀값은 화면에 나오지 않는다
  Files    창설 원문과 위에서 받은 값으로 관측의 대상, 조회 설정, CA 파일을 만들어 배포 사본에 놓고 사전 등록에 적을 해시를 보여 준다
  Start    수신부를 켜고, 제품의 조회기로 다섯 노드를 한 번 읽어 본다. 관측은 시작하지 않는다
  Check    지금 상태와 끊긴 시간을 보여 준다
  Stop     수신부를 끄고 끊긴 시간을 보여 준다. 기록은 남긴다
  Remove   예약 작업, 개인 열쇠, 받은 비밀값을 지운다. 기록은 남긴다
이미 있는 것이 다르면 덮어쓰거나 지우지 않고 멈춘다.
#>
#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory)][ValidateSet('Prepare', 'Secret', 'Files', 'Start', 'Check', 'Stop', 'Remove')][string]$Action,
    [Parameter(Mandatory)][string]$Copy,
    [string]$Screen = (Join-Path $env:LOCALAPPDATA 'SaintVisionScreen'),
    [string]$Issuance = (Join-Path $env:USERPROFILE 'SaintVisionIssuance')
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
$service = Join-Path $env:SystemRoot 'ServiceProfiles\LocalService'
$secretFolder = Join-Path $service 'SaintVisionObserver'     # Initialize-Observer.ps1이 쓰는 그 자리와 그 권한이다
$secret = Join-Path $secretFolder 'client-secret'
$login = Join-Path $root 'login.json'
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
function New-SecretAcl { # 비밀값 파일. 관측 계정은 읽기만, 물려받지 않는다
    $acl = New-Object Security.AccessControl.FileSecurity; $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier 'S-1-5-32-544'))
    foreach ($who in @(('S-1-5-18', 'FullControl'), ('S-1-5-32-544', 'FullControl'), ('S-1-5-19', 'Read'))) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule (New-Object Security.Principal.SecurityIdentifier $who[0]), $who[1], 'None', 'None', 'Allow'))
    }
    , $acl
}
function Test-SecretAcl($Acl) { $Acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -in 'S-1-5-18', 'S-1-5-32-544' -and $Acl.AreAccessRulesProtected -and (Get-Rules $Acl) -ceq (Get-Rules (New-SecretAcl)) }
function Get-Secret { # 있는 비밀값. 없거나 비었으면 빈 글자다. 모양이 다르면 멈춘다
    if ((Get-Item -LiteralPath $service -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Here "연결된 경로입니다: $service" }
    if (-not (Test-Path -LiteralPath $secretFolder)) { return '' }
    Test-Private $secretFolder 'ReadAndExecute'
    if (-not (Test-Path -LiteralPath $secret)) { return '' }
    $item = Get-Item -LiteralPath $secret -Force; $names = @(& fsutil.exe hardlink list $secret | Where-Object { $_ })
    if ($LASTEXITCODE -or $names.Count -ne 1 -or $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or -not (Test-SecretAcl $item.GetAccessControl())) { Stop-Here "비밀값 파일의 소유자나 권한이 정한 것과 다릅니다. 바꾸지 않았습니다: $secret" }
    [IO.File]::ReadAllText($secret)
}
function Get-Login { # Secret이 받은 것
    if (-not (Test-Path -LiteralPath $login -PathType Leaf)) { Stop-Here '로그인 서버의 값을 받지 않았습니다. NB-306을 먼저 합니다' }
    Test-PrivateFile $login
    $one = [IO.File]::ReadAllText($login) | ConvertFrom-Json
    if ($one.issuer -cnotmatch $issuerForm -or $one.projectId -cnotmatch '^prj_[0-9A-HJKMNP-TV-Z]{26}$' -or $one.clientId -cne 'inv-node-observer') { Stop-Here "받은 값의 모양이 이상합니다: $login" }
    $one
}
$issuerForm = '^https://(?<host>([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63})/realms/[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'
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
        $raw = [Security.Cryptography.CngKey]::Create([Security.Cryptography.CngAlgorithm]::ECDsaP256, [NullString]::Value, $how)   # $null은 빈 글자가 되어 계정의 열쇠 저장소에 남는다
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

if ($Action -eq 'Secret') {
    Test-Ready
    if (Test-Busy 'SaintVisionObserver') { Stop-Here '관측이 돌고 있습니다. 바꾸지 않았습니다' }
    $null = Get-Secret
    $rsa = New-Object Security.Cryptography.RSACng 3072      # 이 창의 메모리에만 있다. 창을 닫으면 사라진다
    try {
        $mod = $rsa.ExportParameters($false).Modulus; $text = [Convert]::ToBase64String($mod)
        $hash = [Security.Cryptography.SHA256]::Create()
        $seen = ([BitConverter]::ToString($hash.ComputeHash($mod)) -replace '-').ToLower().Substring(0, 12)
        '아래 여덟 줄을 복사해 PC3의 NB-306에 붙입니다. 임시 공개 열쇠라 비밀이 아닙니다. 이 창은 닫지 않습니다'
        for ($i = 0; $i -lt 512; $i += 64) { $text.Substring($i, 64) }
        "열쇠 확인 글자 $seen"
        $got = ''
        for ($i = 0; $i -lt 200 -and $got.Length -lt 512; $i++) { # 여러 줄을 한 번에 붙여도 한 줄씩 받는다. 다른 줄은 버린다
            $line = (Read-Host "PC3가 낸 잠근 줄 여덟 개 ($($got.Length / 64)/8)").Trim()
            if ($line -cmatch '^[A-Za-z0-9+/]{64}$') { $got += $line }
        }
        if ($got.Length -ne 512) { Stop-Here '잠근 줄을 다 받지 못했습니다. 아무것도 적지 않았습니다' }
        try { $plain = $rsa.Decrypt([Convert]::FromBase64String($got), [Security.Cryptography.RSAEncryptionPadding]::OaepSHA256) } catch { Stop-Here '이 창의 열쇠로 잠근 것이 아니거나 줄이 빠졌습니다. 아무것도 적지 않았습니다. 두 블록을 처음부터 다시 합니다' }
    } finally { $rsa.Dispose() }
    $given = [Text.Encoding]::ASCII.GetString($plain) | ConvertFrom-Json; [Array]::Clear($plain, 0, $plain.Length)
    if ((@($given.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ' ') -cne 'c i p s' -or $given.c -cne 'inv-node-observer' -or $given.i -cnotmatch $issuerForm -or $given.p -cnotmatch '^prj_[0-9A-HJKMNP-TV-Z]{26}$' -or $given.s -cnotmatch '^[\x21-\x7E]{16,300}$') { Stop-Here '받은 값의 모양이 이상합니다. 아무것도 적지 않았습니다' }
    $doc = [Text.Encoding]::ASCII.GetBytes("{`"clientId`":`"$($given.c)`",`"issuer`":`"$($given.i)`",`"projectId`":`"$($given.p)`"}`n")
    # 둘 다 견준 뒤에 적는다. 하나라도 다르면 아무것도 적지 않는다
    if ((Test-Path -LiteralPath $login) -and [Convert]::ToBase64String([IO.File]::ReadAllBytes($login)) -cne [Convert]::ToBase64String($doc)) { Stop-Here "전에 받은 로그인 서버나 프로젝트와 다릅니다. 바꾸지 않았습니다: $login" }
    $old = Get-Secret
    if ($old -and $old -cne $given.s) { Stop-Here '다른 비밀값이 이미 있습니다. 바꾸지 않았습니다. 계정을 새로 만든 것이면 Remove를 한 뒤 Prepare부터 다시 합니다' }
    if (-not $old) {
        if (-not (Test-Path -LiteralPath $secretFolder)) { $null = [IO.Directory]::CreateDirectory($secretFolder, (New-Private 'ReadAndExecute')); Test-Private $secretFolder 'ReadAndExecute' }
        $rights = [Security.AccessControl.FileSystemRights]'Read,Write'; $made = -not (Test-Path -LiteralPath $secret); $done = $false
        $stream = if ($made) { New-Object IO.FileStream $secret, 'CreateNew', $rights, 'None', 4096, 'None', (New-SecretAcl) } else { New-Object IO.FileStream $secret, 'Open', $rights, 'None', 4096, 'None' }
        try { # 빈 파일의 실제 권한을 본 다음에만 적는다
            if ($stream.Length -or -not (Test-SecretAcl $stream.GetAccessControl())) { Stop-Here "비밀값 파일의 권한이 정한 것과 다르거나 그사이 내용이 생겼습니다: $secret" }
            $bytes = [Text.Encoding]::ASCII.GetBytes($given.s); $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true); $done = $true
        } finally { $stream.Dispose(); if ($made -and -not $done) { Remove-Item -LiteralPath $secret } }
    }
    Write-New $login $doc
    "로그인 서버 $($given.i)"; "프로젝트 $($given.p)"
    'SECRET PLACED. 비밀값은 화면과 기록에 남기지 않았습니다'
    return
}

if ($Action -eq 'Files') {
    Test-Ready
    if (Test-Busy 'SaintVisionObserver') { Stop-Here '관측이 돌고 있습니다. 바꾸지 않았습니다' }
    $one = Get-Login; if (-not (Get-Secret)) { Stop-Here '조회 계정의 비밀값이 없습니다. NB-306을 먼저 합니다' }
    $null = $one.issuer -cmatch $issuerForm; $site = $Matches['host']
    # 다섯 대는 승인된 창설 원문에서만 읽고, NB-151b가 만든 접속 설정과 견준다
    $source = Join-Path $Issuance 'founding-approved\node5\founding.json'; $relay = Join-Path $Issuance 'relay.json'
    foreach ($file in $source, $relay) { if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { Stop-Here "파일이 없습니다. NB-151b를 마친 계정의 관리자 창인지 봅니다: $file" } }
    $members = ([IO.File]::ReadAllText($source) | ConvertFrom-Json).members; $nodes = ([IO.File]::ReadAllText($relay) | ConvertFrom-Json).nodes
    $slots = 'node1', 'node2', 'node3', 'node4', 'node5'
    if ((@($members.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ' ') -cne ($slots -join ' ') -or (@($nodes.PSObject.Properties | ForEach-Object Name | Sort-Object) -join ' ') -cne ($slots -join ' ')) { Stop-Here '창설 원문이나 접속 설정의 노드가 정확히 다섯이 아닙니다' }
    $targets = @(); $map = [ordered]@{}; $hosts = @()
    foreach ($slot in $slots) {
        $id = $members.$slot.id; $alias = 'NODE-' + $slot.Substring(4)
        if ($id -cnotmatch '^nod_[0-9A-HJKMNP-TV-Z]{26}$' -or $id -cne $nodes.$slot -or $map.Values -ccontains $id) { Stop-Here "$slot 의 노드 번호가 창설 원문과 접속 설정에서 다르거나 겹칩니다" }
        if ($members.$slot.endpoint -cnotmatch '^https://(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})$' -or $hosts -ccontains $Matches[1]) { Stop-Here "$slot 의 주소가 이상하거나 겹칩니다" }
        $hosts += $Matches[1]; $map[$alias] = $id
        $targets += [ordered]@{ alias = $alias; host = $Matches[1]; port = [int]$Matches[2]; measurementEligible = ($slot -cne 'node3'); coLocatedWithControlPlane = ($slot -ceq 'node3') }
    }
    if ($hosts[2] -cne [IO.File]::ReadAllText((Join-Path $root 'pc3'))) { Stop-Here '창설 원문의 node3 주소가 화면 설정의 PC3와 다릅니다' }
    if (-not (Get-NetIPAddress -AddressFamily IPv4 | Where-Object IPAddress -eq $hosts[4])) { Stop-Here '창설 원문의 node5 주소가 이 PC의 것이 아닙니다' }
    # 로그인 서버의 공개 CA는 이 PC가 이미 믿는 저장소로 검증한 실제 접속에서 가져온다
    $tcp = New-Object Net.Sockets.TcpClient
    try {
        if (-not $tcp.ConnectAsync($site, 443).Wait(8000)) { Stop-Here "로그인 서버에 닿지 않습니다: $site" }
        $tls = New-Object Net.Security.SslStream $tcp.GetStream(), $false
        try { $tls.AuthenticateAsClient($site, $null, [Security.Authentication.SslProtocols]::Tls12, $false); $leaf = New-Object Security.Cryptography.X509Certificates.X509Certificate2 $tls.RemoteCertificate } finally { $tls.Dispose() }
    } catch { if ("$_" -match '^중단') { throw }; Stop-Here "이 PC가 로그인 서버의 인증서를 믿지 않거나 닿지 않습니다: $site" } finally { $tcp.Dispose() }
    $chain = New-Object Security.Cryptography.X509Certificates.X509Chain; $chain.ChainPolicy.RevocationMode = 'NoCheck'
    if (-not $chain.Build($leaf)) { Stop-Here '로그인 서버 인증서의 CA를 이 PC에서 찾지 못했습니다' }
    $top = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
    if ($top.Subject -cne $top.Issuer -or $chain.ChainElements.Count -lt 2) { Stop-Here '로그인 서버 인증서를 발급한 CA가 아닙니다' }
    $ca = Join-Path $observer 'ca.pem'
    $json = { param($Value) [Text.Encoding]::ASCII.GetBytes((($Value | ConvertTo-Json -Depth 5) -replace "`r") + "`n") }
    $made = [ordered]@{
        'targets.json' = & $json ([ordered]@{ inventoryRevision = 'sha256:' + (Get-Sha $source); observerHostAlias = 'NODE-5'; targets = $targets; service = [ordered]@{ alias = 'LOGIN'; host = $site; port = 443; caFile = $ca } })
        'reader.json' = & $json ([ordered]@{ tokenUrl = $one.issuer + '/protocol/openid-connect/token'; apiBaseUrl = $origin; projectId = $one.projectId; clientId = $one.clientId; clientSecretFile = $secret; caFile = $ca; nodes = $map })
        'ca.pem' = [byte[]]((Get-Pem 'CERTIFICATE' $top.RawData) + [Text.Encoding]::ASCII.GetBytes(([IO.File]::ReadAllText((Join-Path $root 'gate.pem')).Trim() + "`n")))
    }
    # 셋을 모두 견준 뒤에 놓는다
    $folder = Join-Path $Copy 'fieldtrial'; if (-not (Test-Path -LiteralPath $folder -PathType Container)) { Stop-Here "배포 사본의 폴더가 없습니다: $folder" }
    foreach ($file in $made.Keys) { $path = Join-Path $folder "observer-$file"; if ((Test-Path -LiteralPath $path) -and [Convert]::ToBase64String([IO.File]::ReadAllBytes($path)) -cne [Convert]::ToBase64String($made[$file])) { Stop-Here "다른 내용이 이미 있습니다. 바꾸지 않았습니다: $path" } }
    $book = Join-Path $folder 'observer-registration.md'; $rows = @(); $same = $null
    if (Test-Path -LiteralPath $book -PathType Leaf) { $rows = @([IO.File]::ReadAllText($book, [Text.Encoding]::UTF8) -replace "`r" -split "`n"); $same = $true }
    $lines = foreach ($file in $made.Keys) {
        $hash = ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([byte[]]$made[$file])) -replace '-').ToLower(); $line = "| ${file}의 SHA-256 | ``$hash`` |"; $line
        if ($null -ne $same) { $row = @($rows | Where-Object { $_.StartsWith("| ${file}의 SHA-256 ") }); if ($row.Count -ne 1 -or ($row[0] -split '\|')[2].Trim().Trim('`') -cne $hash) { $same = $false } }
    }
    if ($same) { $row = @($rows | Where-Object { $_.StartsWith('| 자기 관측 별칭') }); if ($row.Count -ne 1 -or ($row[0] -split '\|')[2].Trim().Trim('`') -cne 'NODE-5') { $same = $false } }
    if ($same -eq $false) { Stop-Here "채운 사전 등록 사본의 세 해시나 자기 관측 별칭(NODE-5)이 만든 것과 다릅니다. 아무것도 놓지 않았습니다. 사본을 고치지 말고 알려 주세요: $book" }
    foreach ($file in $made.Keys) { Write-New (Join-Path $folder "observer-$file") $made[$file] }
    foreach ($t in $targets) { "  $($t.alias)  $($map[$t.alias])  $($t.host):$($t.port)$(if ($t.coLocatedWithControlPlane) { '  서버 겸임' })$(if ($t.alias -ceq 'NODE-5') { '  이 PC. 자기 관측' })" }
    "프로젝트 $($one.projectId)"; "로그인 서버 $site"; "로그인 서버의 CA $($top.Subject) 만료 $($top.NotAfter.ToUniversalTime().ToString('u'))"
    '사전 등록의 표 끝에 들어갈 세 줄. 실제 주소는 들어 있지 않습니다'
    $lines
    if ($same) { 'OBSERVER FILES READY. 채운 사전 등록 사본과 같습니다' } else { 'OBSERVER FILES READY. 채운 사전 등록 사본은 아직 없습니다' }
    return
}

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
        for ($i = 0; $i -lt 6; $i++) { # 이은 바로 뒤의 첫 답은 늦을 수 있다. 502만 다시 묻는다
            $seen = & $python -I -B -c $code $observer $reader.projectId
            if ("$seen" -cnotmatch '^502/') { break }; Start-Sleep 3
        }
        if ($LASTEXITCODE -or $seen -cne '401/True 404/False') { $why = "통로는 이어졌지만 PC3의 API가 예상한 답을 하지 않았습니다: $seen" }
    }
    if (-not $why) {
        # 사전 등록 5절의 짧은 연습. 제품의 조회기와 서비스 확인을 관측할 때와 같은 설정으로 한 번씩 부른다. 노드에는 접속하지 않고 기록도 남기지 않는다
        $code = @'
import json, sys
from pathlib import Path
root = Path(sys.argv[1]); sys.path.insert(0, str(root))
import external_monotonic_observer as o
read = lambda n: json.loads((root / n).read_text(encoding='utf-8'))
try:
    plan = o.load_plan(read('targets.json'), local_addresses=o.local_host_addresses(), resolver=o.dns_resolver, self_observed_target='NODE-5')
    names = tuple(t.alias for t in plan.targets); reader = o.ApiHeartbeatReader(o.load_reader_config(read('reader.json'), names))
except o.ObserverInputError as error:
    raise SystemExit('product check: ' + str(error))
for _ in range(3):
    seen = reader.read(names); bad = sorted({r.error or 'none' for r in seen.values() if not r.authenticated})
    if not bad: break
web = o.default_service_check(plan.service, 3); web = {k: v['error'] for k, v in web.items() if not v['ok']}
print('READ', sum(r.authenticated for r in seen.values()), *bad, *(k + ':' + str(v) for k, v in web.items()))
'@
        $was = $env:USERPROFILE
        try { $env:USERPROFILE = $service; $seen = & $python -I -B -c $code $observer } finally { $env:USERPROFILE = $was }
        if ($LASTEXITCODE -or "$seen" -cne 'READ 5') { $why = "제품의 조회기로 다섯 노드를 읽지 못했습니다: $seen" }
    }
    if ($why) {
        Stop-ScheduledTask -TaskName $name -TaskPath '\'
        Stop-Here "$why. 수신부를 껐습니다"
    }
    "기록: $($log.FullName)"
    'LINK READY. 다섯 노드를 읽었습니다. 관측은 아직 시작되지 않았습니다'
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
if ($Action -eq 'Remove') { $null = Get-Secret }      # 정한 모양이 아니면 아무것도 지우기 전에 멈춘다
if ($Action -eq 'Stop') { $log = Get-Latest; if ($log) { Show-Log $log.FullName }; 'LINK STOPPED'; return }
if ($task) { Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false }
foreach ($one in 'link.identity', 'link.identity.pub', 'gate.key', 'gate.pem', 'login.json') { $path = Join-Path $root $one; if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path } }
if (Test-Path -LiteralPath $secret) { Remove-Item -LiteralPath $secret }
# 만들다 끊기면 다른 이름의 개인 열쇠가 남을 수 있다. 무엇인지 모르는 것은 지우지 않고, 다 지웠다고도 하지 않는다
$left = @(Get-ChildItem -LiteralPath $root -Force | Where-Object { $_.Name -cnotin 'observer_link.py', 'pc3', 'known_hosts', 'state' }); if (Test-Path -LiteralPath $secretFolder) { $left += @(Get-ChildItem -LiteralPath $secretFolder -Force) }
if ($left) { $left | ForEach-Object { "  남음 $($_.FullName)" }; Stop-Here '예약 작업과 쓰던 열쇠, 비밀값은 지웠지만 위의 것이 남았습니다. 개인 열쇠일 수 있어 지우지 않았습니다. 알려 주세요' }
"LINK REMOVED. 기록은 남겼습니다: $state"
