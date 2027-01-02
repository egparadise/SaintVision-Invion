# 읽기 전용. PC5에서 키나 승인 화면을 열기 전에 에이전트, 예약 작업, 동기화, 원격 조작이 멈췄는지 본다. 아무것도 끄거나 바꾸지 않는다.
# 평소 계정에서 Orca 밖에 새로 연 Windows PowerShell 5.1 창 하나에서 쓴다.
# 종료 코드: 0 켜진 것을 찾지 못함, 1 아직 켜져 있음, 2 확인하지 못함. 1과 2에서는 키를 쓰지 않는다.
# 한계: 이름을 바꾼 프로그램, 관리자 권한으로 숨은 프로그램, 이미 복사해 간 키 파일은 찾지 못한다.
#       같은 계정의 프로그램을 계정으로 막는 것이 아니라 켜져 있지 않은지만 본다.
param([switch]$SelfTest)
$ErrorActionPreference = 'Stop'

# 켜져 있으면 안 되는 것: 에이전트, 개발 도구와 해석기, 동기화, 원격 조작, 화면 녹화
$Deny = '^(orca.*|claude.*|codex.*|chatgpt.*|agy|antigravity.*|gemini.*|cursor.*|code|cowork.*|node|node_repl|npm|bun|deno|python[0-9.w]*|py|' +
    'bash|sh|git|git-remote.*|gh|ssh|sshd.*|sftp|scp|plink|pscp|putty|pageant|ollama.*|esbuild|' +
    'onedrive.*|filesyncher|filesynchelper|googledrive.*|dropbox.*|syncthing.*|icloud.*|' +
    'seetrol.*|remoting_.*|teamviewer.*|anydesk.*|rustdesk.*|rdpclip|ocam|mousewithoutborders.*|autohotkey.*)$'
$Shell = '^(powershell|powershell_ise|pwsh|cmd|windowsterminal|openconsole)$'
$Wsl = '^(wsl|wslhost|wslrelay|vmmemwsl)$'
$Logon = '^(csrss|winlogon|dwm|fontdrvhost|logonui|wudfhost)$'
# 늘 켜져 있는 사용자 프로그램의 작업과 제조사의 업데이트. 알리기만 한다
$UserTask = '^\\(SaintGateAutoRun|PowerDirectorStyleAgent|oCamTask)$'
$VendorTask = '^\\(CLToast.*|GPU Tweak.*|MicrosoftEdgeUpdate.*|Nv.*|NVIDIA.*|GoogleUserPEH\\.*|GoogleUpdater.*|Mozilla\\.*)$'

function Get-Verdict($Facts) {
    $fail = @(); $note = @()
    $docker = @($Facts.Processes | Where-Object { $_.Name -match '^(docker desktop|com\.docker\..*)$' }).Count -gt 0
    foreach ($p in $Facts.Processes) {
        $n = $p.Name; $where = "$n (번호 $($p.Id))"
        if ($n -match $Deny) {
            if ($Facts.OwnTree -contains $p.Id) { $fail += "이 창이 $n 안에서 열렸습니다. 그 밖에서 새 창을 여세요" } else { $fail += "켜져 있음: $where" }
            continue
        }
        if ($n -match $Wsl) { if (!$docker) { $fail += "Docker Desktop 없이 WSL이 켜져 있음: $where" }; continue }
        if ($n -match '^synergy') { $note += 'Synergy가 켜져 있습니다. 암호는 PC5에 직접 꽂은 키보드로만 입력하세요'; continue }
        if ($n -match $Shell) { if ($Facts.OwnTree -notcontains $p.Id) { $fail += "다른 명령 창: $where" }; continue }
        if ($p.Session -ne 0 -and $p.Session -ne $Facts.MySession -and $n -notmatch $Logon) { $fail += '다른 사용자가 로그인해 있습니다' }
    }
    foreach ($c in $Facts.Ssh) { $fail += "열린 SSH나 원격 화면 연결: $c" }
    foreach ($t in $Facts.Tasks) {
        if ($t.Name -match $UserTask) { if ($t.State -eq 'Running') { $note += "늘 켜져 있는 프로그램: $($t.Name)" } }
        elseif ($t.Name -match $VendorTask) { if ($t.State -eq 'Running' -or $t.Soon) { $note += "제조사 업데이트: $($t.Name)" } }
        elseif ($t.State -eq 'Running') { $fail += "실행 중인 예약 작업: $($t.Name)" }
        elseif ($t.Soon) { $fail += "4시간 안에 시작할 예약 작업: $($t.Name)" }
    }
    $node = '^saintvision-nod_[0-9a-hjkmnp-tv-z]{26}$'
    foreach ($c in @($Facts.Containers | Where-Object { $_ -notmatch $node })) { $fail += "노드 5가 아닌 컨테이너: $c" }
    if (@($Facts.Containers | Where-Object { $_ -match $node }).Count -gt 1) { $fail += '노드 컨테이너가 둘 이상입니다' }
    [pscustomobject]@{ Code = [int]($fail.Count -gt 0); Fail = $fail; Note = $note }
}

function Get-Facts {
    $all = @(Get-Process)
    if ($all.Count -lt 20) { throw '프로그램 목록을 읽지 못했습니다' }
    $parents = @{}; Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId | ForEach-Object { $parents[[int]$_.ProcessId] = [int]$_.ParentProcessId }
    $mine = (Get-Process -Id $PID).SessionId
    $own = @(); $next = $PID
    while ($next -and $own -notcontains $next) { $own += $next; $next = $parents[$next] }
    # 지금 창을 그리는 콘솔 프로그램은 하나일 때만 같은 창으로 본다
    foreach ($n in 'OpenConsole','WindowsTerminal') { $c = @($all | Where-Object Name -eq $n); if ($c.Count -eq 1) { $own += $c[0].Id } }
    $ssh = @(@(Get-NetTCPConnection -ErrorAction Stop) | Where-Object { $_.State -eq 'Established' -and ($_.RemotePort -in 22,3389 -or $_.LocalPort -in 22,3389,5900) } | ForEach-Object { "번호 $($_.OwningProcess)" })
    $limit = (Get-Date).AddHours(4)
    $tasks = @(Get-ScheduledTask | Where-Object { $_.TaskPath -notlike '\Microsoft\*' -and $_.State -ne 'Disabled' } | ForEach-Object {
        $at = (Get-ScheduledTaskInfo -InputObject $_ -ErrorAction SilentlyContinue).NextRunTime
        [pscustomobject]@{ Name = $_.TaskPath + $_.TaskName; State = [string]$_.State; Soon = [bool]($at -and $at -le $limit) } })
    $containers = @()
    # Docker Desktop이 꺼져 있으면 컨테이너도 없다. 켜져 있는데 읽지 못하면 확인하지 못한 것이다
    if (@($all | Where-Object { $_.Name -match '^(docker desktop|com\.docker\..*)$' }).Count) {
        $exe = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
        $containers = @(& $exe --context desktop-linux ps --no-trunc --format '{{.Names}}')
        if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop의 컨테이너를 읽지 못했습니다' }
    }
    [pscustomobject]@{ MySession = $mine; OwnTree = $own; Ssh = $ssh; Tasks = $tasks; Containers = $containers
        Processes = @($all | ForEach-Object { [pscustomobject]@{ Name = $_.Name; Id = $_.Id; Session = $_.SessionId } }) }
}

if ($SelfTest) {
    function P($n, $s = 1, $i = 900) { [pscustomobject]@{ Name = $n; Id = $i; Session = $s } }
    function T($n, $state, $soon) { [pscustomobject]@{ Name = $n; State = $state; Soon = $soon } }
    function F($procs, $more = @{}) {
        $f = @{ MySession = 1; OwnTree = @(10); Ssh = @(); Tasks = @(); Containers = @()
            Processes = @((P 'System' 0), (P 'powershell' 1 10), (P 'explorer'), (P 'KakaoTalk'), (P 'WehagoAgent')) + $procs }
        foreach ($k in $more.Keys) { $f[$k] = $more[$k] }; [pscustomobject]$f }
    $node = @('saintvision-nod_01arz3ndektsv4rrffq69g5fav'); $dd = @((P 'Docker Desktop'), (P 'com.docker.backend'), (P 'vmmemWSL' 0), (P 'wsl'))
    $cases = @(
        @('깨끗함', 0, (F @())),
        @('노드 5만 켜짐', 0, (F $dd @{ Containers = $node })),
        @('Orca', 1, (F @((P 'Orca')))),
        @('이 창이 Orca 안', 1, (F @((P 'Orca' 1 20)) @{ OwnTree = @(10, 20) })),
        @('서비스로 도는 에이전트', 1, (F @((P 'codex-windows-sandbox-service' 0)))),
        @('원격 조작 서비스', 1, (F @((P 'remoting_host' 0)))),
        @('Seetrol', 1, (F @((P 'Seetrol_Clt' 0)))),
        @('동기화', 1, (F @((P 'GoogleDriveFS')))),
        @('해석기', 1, (F @((P 'python')))),
        @('다른 창', 1, (F @((P 'cmd' 1 77)))),
        @('Docker 없는 WSL', 1, (F @((P 'vmmemWSL' 0)))),
        @('다른 사용자', 1, (F @((P 'explorer' 2)))),
        @('로그인 화면만', 0, (F @((P 'LogonUI' 2), (P 'winlogon' 2)))),
        @('열린 SSH', 1, (F @() @{ Ssh = @('번호 5') })),
        @('모르는 작업 실행 중', 1, (F @() @{ Tasks = @((T '\backup' 'Running' $false)) })),
        @('모르는 작업이 곧 시작', 1, (F @() @{ Tasks = @((T '\backup' 'Ready' $true)) })),
        @('OneDrive 작업이 곧 시작', 1, (F @() @{ Tasks = @((T '\OneDrive Reporting Task' 'Ready' $true)) })),
        @('제조사 업데이트와 늘 켜진 작업', 0, (F @() @{ Tasks = @((T '\NvTmRep_1' 'Ready' $true), (T '\SaintGateAutoRun' 'Running' $false)) })),
        @('Synergy는 알림', 0, (F @((P 'synergy-service' 0)))),
        @('다른 컨테이너', 1, (F $dd @{ Containers = $node + 'dev-db' })),
        @('노드 둘', 1, (F $dd @{ Containers = $node + 'saintvision-nod_01arz3ndektsv4rrffq69g5faw' }))
    )
    $bad = 0
    foreach ($c in $cases) { $r = Get-Verdict $c[2]; if ($r.Code -ne $c[1]) { $bad++; "FAIL $($c[0]): $($r.Code), 기대 $($c[1])" } }
    "SELFTEST $($cases.Count - $bad)/$($cases.Count)"; exit [int]($bad -gt 0)
}
try { $r = Get-Verdict (Get-Facts) } catch { Write-Host "확인하지 못함: $($_.Exception.Message). 키를 쓰지 마세요"; exit 2 }
"확인 시각: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')"
$r.Note | Sort-Object -Unique | ForEach-Object { "참고      $_" }
$r.Fail | Sort-Object -Unique | ForEach-Object { "멈추세요  $_" }
if ($r.Code) { 'NOT STOPPED. 키를 쓰지 마세요' } else { 'AGENTS STOPPED. 켜진 에이전트와 동기화를 찾지 못했습니다' }
exit $r.Code
