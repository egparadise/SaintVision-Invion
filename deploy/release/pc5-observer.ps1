#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Register','Status','Start','Stop','Remove')] [string]$Action,
    [string]$Python,
    [string]$Candidate,
    [switch]$ApproveStart,
    [ValidatePattern('^[A-Za-z0-9._-]{1,64}$')] [string]$ApprovedSelfAlias
)
$ErrorActionPreference = 'Stop'
$name = 'SaintVisionObserver'
$root = Join-Path $env:ProgramData $name
$request = Join-Path $root 'request.json'
$windows = Join-Path $root 'windows'
$runner = Join-Path $root 'pc5_observer_task.py'
$arguments = '-I -B "' + $runner + '"'
$marker = 'SaintVision PC5 external-monotonic-v1 managed task'
function Find-ObserverTask {
    Get-ScheduledTask -TaskPath '\' -ErrorAction Stop | Where-Object TaskName -eq $name
}
function Set-ObserverAcl($Path, $Rights) {
    & icacls.exe $Path /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' "*S-1-5-19:(OI)(CI)$Rights" | Out-Null
    $rc = $LASTEXITCODE
    if ($rc -ne 0) { throw 'Observer directory permissions failed' }
}
function Read-ObserverState {
    if (!(Test-Path -LiteralPath $request)) { return 'Idle' }
    $script:ticket = Get-Content -LiteralPath $request -Raw | ConvertFrom-Json
    if ($ticket.id -cnotmatch '^[a-f0-9]{32}$') { throw 'Invalid observation id' }
    $script:folder = Join-Path $windows $ticket.id
    $script:statusPath = Join-Path $folder 'status.json'
    if (!(Test-Path -LiteralPath $statusPath)) { return 'Pending' }
    (Get-Content -LiteralPath $statusPath -Raw | ConvertFrom-Json).state
}
function Confirm-ObserverRoot {
    $item = Get-Item -LiteralPath $root -Force
    $acl = Get-Acl -LiteralPath $root
    $allowed = @('S-1-5-18','S-1-5-32-544')
    if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        !$acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin
            ($allowed + [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)) {
        throw 'Untrusted observer root'
    }
    foreach ($entry in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($entry.AccessControlType -ne 'Allow' -or $entry.IdentityReference.Value -in $allowed) { continue }
        if ($entry.IdentityReference.Value -ne 'S-1-5-19' -or
            ($entry.FileSystemRights -band [Security.AccessControl.FileSystemRights]'Write,Delete,ChangePermissions,TakeOwnership')) {
            throw 'Unexpected observer directory access'
        }
    }
}
$mutex = [Threading.Mutex]::new($false,'Global\SaintVisionObserverManagement')
$locked = $mutex.WaitOne(0)
if (!$locked) { throw 'Observer management busy' }
try {
    if (Test-Path -LiteralPath $root) { Confirm-ObserverRoot }
    $task = Find-ObserverTask
    if ($Action -eq 'Register') {
        if ($task -or (Get-Service -Name $name -ErrorAction SilentlyContinue)) { throw 'Observer already installed' }
        if (!$Python -or ![IO.Path]::IsPathRooted($Python) -or !(Test-Path -LiteralPath $Python -PathType Leaf)) {
            throw 'Specify an absolute machine Python path'
        }
        if (!(Test-Path -LiteralPath $root)) {
            New-Item -ItemType Directory -Path $root | Out-Null
            Set-ObserverAcl $root 'RX'
            Confirm-ObserverRoot
            New-Item -ItemType Directory -Path $windows | Out-Null
            Set-ObserverAcl $windows 'M'
            Set-Content -LiteralPath "$root\managed" -Value $marker -Encoding Ascii
        } elseif ((Get-Content -LiteralPath "$root\managed" -Raw).Trim() -ne $marker) {
            throw 'Unmanaged observer directory'
        }
        foreach ($file in 'pc5_observer_task.py','external_monotonic_observer.py') {
            Copy-Item -LiteralPath "$PSScriptRoot\..\..\tools\$file" -Destination $root -Force
        }
        $principal = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
        $exec = New-ScheduledTaskAction -Execute $Python -Argument $arguments
        $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 26) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        $trigger = New-ScheduledTaskTrigger -AtStartup
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Description $marker -Action $exec -Principal $principal -Settings $settings -Trigger $trigger | Out-Null
        'Registered. No observation started.'
        return
    }
    if (!$task -or $task.Description -ne $marker -or $task.Actions.Count -ne 1 -or
        $task.Actions[0].Arguments -cne $arguments) { throw 'Managed observer task required' }
    $state = Read-ObserverState
    $active = $task.State -in 'Running','Queued'
    if ($Action -eq 'Status') {
        [ordered]@{ task=$task.State.ToString(); window=$state; candidate=$ticket.candidate; id=$ticket.id
            active=($active -and $state -eq 'Running'); operationalAcceptance=$false } | ConvertTo-Json -Compress
        return
    }
    if ($Action -eq 'Stop') {
        if ($active) {
            Stop-ScheduledTask -TaskName $name -TaskPath '\'
            for ($i=0; $i -lt 40 -and (Find-ObserverTask).State -in 'Running','Queued'; $i++) { Start-Sleep -Milliseconds 250 }
            if ((Find-ObserverTask).State -in 'Running','Queued') { throw 'Stop unconfirmed' }
        }
        $state = Read-ObserverState
        if ($state -in 'Running','Pending') {
            if (!(Test-Path -LiteralPath $folder)) { New-Item -ItemType Directory -Path $folder | Out-Null }
            Copy-Item -LiteralPath $request -Destination "$folder\request.json" -Force
            Set-Content -LiteralPath $statusPath -Value '{"state":"Stopped"}' -Encoding Ascii
        }
        return
    }
    if ($active -or $state -in 'Pending','Running') { throw 'Active or unresolved observation. Check Status first.' }
    if ($Action -eq 'Remove') {
        $hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')
        try { if ($ticket) { $hive.DeleteSubKey("SOFTWARE\SaintVisionObserverBoot-$($ticket.id)", $false) } }
        finally { $hive.Dispose() }
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
        return
    }
    if (!$ApproveStart -or $Candidate -cnotmatch '^[a-f0-9]{40}$') { throw 'Explicit approval and full candidate SHA required' }
    foreach ($file in 'targets.json','reader.json') {
        if (!(Test-Path -LiteralPath "$root\$file" -PathType Leaf)) { throw 'Private observer configuration missing' }
    }
    $power = & $task.Actions[0].Execute -I -B "$PSScriptRoot\..\..\tools\pc5_observer_task.py" --check
    $rc = $LASTEXITCODE
    if ($rc -ne 0 -or $power -cne 'PowerReady') { throw 'Check AC/DC sleep and hibernation policies' }
    # Never reuse a pre-existing nonvolatile key. The request is published last.
    $hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine','Registry64')
    $id = [guid]::NewGuid().ToString('N')
    $subkey = "SOFTWARE\SaintVisionObserverBoot-$id"
    $boot = [guid]::NewGuid().ToString('N')
    try {
        if ($ticket) { $hive.DeleteSubKey("SOFTWARE\SaintVisionObserverBoot-$($ticket.id)", $false) }
        $volatile = $hive.CreateSubKey($subkey, $true, [Microsoft.Win32.RegistryOptions]::Volatile)
        try { $volatile.SetValue('Approval', $boot, [Microsoft.Win32.RegistryValueKind]::String) }
        finally { $volatile.Dispose() }
    } finally { $hive.Dispose() }
    $new = "$root\$id.tmp"
    @{ id=$id; candidate=$Candidate; approved=$true; boot=$boot; selfAlias=$ApprovedSelfAlias } |
        ConvertTo-Json -Compress | Set-Content -LiteralPath $new -Encoding UTF8
    Move-Item -LiteralPath $new -Destination $request -Force
    Start-ScheduledTask -TaskName $name -TaskPath '\'
    for ($i=0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 250
        $state = Read-ObserverState
        if ($state -eq 'Running' -and (Find-ObserverTask).State -eq 'Running' -and
            (Test-Path -LiteralPath "$folder\$Candidate.samples.jsonl" -PathType Leaf) -and
            (Get-Item -LiteralPath "$folder\$Candidate.samples.jsonl").Length -gt 0) { "Running $id"; return }
        if ($state -ne 'Pending' -and $state -ne 'Running') { break }
    }
    throw "Start not confirmed ($state). Check Status and local configuration."
} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
