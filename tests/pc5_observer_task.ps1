$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or
    $env:RUNNER_OS -ne 'Windows') { throw 'Hosted Windows required' }
$root = "$env:ProgramData\SaintVisionObserver"
if (Test-Path $root) { throw 'Fresh host required' }
$cmd = "$PSScriptRoot\..\deploy\release\pc5-observer.ps1"
$sha = $env:GITHUB_SHA
function Check-Refusal([scriptblock]$Call) {
    $failed = $false
    try { & $Call } catch { $failed = $true }
    if (!$failed) { throw 'Expected refusal' }
}
function Get-Observation { & $cmd Status | ConvertFrom-Json }
function Wait-Idle {
    for ($i=0; $i -lt 90; $i++) {
        if ((Get-Observation).task -eq 'Ready') { return }
        Start-Sleep -Milliseconds 500
    }
    throw 'Task did not finish'
}
& $cmd Register -Python (Get-Command python.exe).Source
try {
    if ((Get-Observation).window -ne 'Idle') { throw 'Registration started observer' }
    Start-ScheduledTask -TaskPath '\' -TaskName SaintVisionObserver
    Start-Sleep -Seconds 2
    Wait-Idle
    if ((Get-Observation).window -ne 'Idle') { throw 'Unapproved launch' }
    $config = Get-Content "$PSScriptRoot\..\tools\external_monotonic_observer.targets.example.json" -Raw | ConvertFrom-Json

    $config | ConvertTo-Json -Depth 6 | Set-Content "$root\targets.json" -Encoding utf8NoBOM
    '{}' | Set-Content "$root\reader.json" -Encoding utf8NoBOM
    Check-Refusal { & $cmd Start -Candidate $sha }
    Check-Refusal { & $cmd Start -ApproveStart }
    $file = "$root\pc5_observer_task.py"
    $code = Get-Content $file -Raw
    # Only this disposable copy has synthetic probes and simulated power settings.
    $hook = @"
real_power = power_check
def power_check():
    if (ROOT / "sleep").exists():
        raise OSError()
original = observer.main
def diagnostic(args):
    import tempfile
    try:
        real_power()
        policy = "timers disabled"
    except OSError:
        policy = "timers enabled or unknown"
    with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
        secret = Path(tmp) / "client.txt"
        sample = os.urandom(32)
        secret.write_bytes(sample)
        assert observer.check_secret_file(secret).read_bytes() == sample
    (ROOT / "windows" / "account-check").write_text(policy)
    if (ROOT / "reject").exists():
        print("observer refused: clientSecretFile is not readable", file=sys.stderr)
        return 2
    args = args[:args.index("--heartbeat-reader")]
    observer.dns_resolver = lambda host: {"192.0.2.15" if host == "portal.example" else host}
    observer.socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(TimeoutError())
    return original(args + ["--duration-seconds",("60" if (ROOT / "long").exists() else "12"),"--cadence-seconds","2","--connect-timeout","1"])
observer.main = diagnostic
"@
    $fixture = $code.Replace('if __name__ == "__main__":', $hook + [Environment]::NewLine + 'if __name__ == "__main__":')
    $fixture | Set-Content $file -Encoding utf8NoBOM
    $copy = Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path "$copy\deploy\release","$copy\tools" | Out-Null
    Copy-Item -LiteralPath $cmd -Destination "$copy\deploy\release"
    Copy-Item -LiteralPath "$root\external_monotonic_observer.py" -Destination "$copy\tools"
    $fixture | Set-Content "$copy\tools\pc5_observer_task.py" -Encoding utf8NoBOM
    $cmd = "$copy\deploy\release\pc5-observer.ps1"
    New-Item "$root\sleep" -ItemType File | Out-Null
    Check-Refusal { & $cmd Start -Candidate $sha -ApproveStart }
    Remove-Item -LiteralPath "$root\sleep"
    New-Item "$root\long" -ItemType File | Out-Null
    & $cmd Start -Candidate $sha -ApproveStart
    $first = Get-Observation
    $identity = (Get-ScheduledTask -TaskName SaintVisionObserver).Principal.UserId
    if ($identity -notin 'LOCAL SERVICE','S-1-5-19','NT AUTHORITY\LOCAL SERVICE','LocalService') { throw 'Wrong task identity' }
    $policy = Get-Content "$root\windows\account-check" -Raw
    Write-Output "Local Service synthetic secret read. Actual power check result $policy"
    $result = & powershell.exe -NoProfile -File "$PSScriptRoot\..\deploy\release\pc5-preflight.ps1" -RequiredServices SaintVisionObserver -CrlBaseUrl http://127.0.0.1:1
    $preflightExit = $LASTEXITCODE
    if ($preflightExit -ne 1 -or ($result | ConvertFrom-Json).services[0].status -ne 'Running') {
        throw 'Preflight did not identify the active window'
    }
    Check-Refusal { & $cmd Start -Candidate $sha -ApproveStart }
    Check-Refusal { & $cmd Remove }
    if (!$first.active -or $first.id -ne (Get-Observation).id) { throw 'Duplicate request' }
    & $cmd Stop
    if ((Get-Observation).window -ne 'Stopped') { throw 'Missing stop' }
    Remove-Item -LiteralPath "$root\long"
    & $cmd Start -Candidate $sha -ApproveStart
    $second = Get-Observation
    Wait-Idle
    $out = "$root\windows\$($second.id)"
    if ($second.id -eq $first.id -or (Get-Observation).window -ne 'Incomplete' -or
        !(Test-Path "$out\$sha.diagnostic.json") -or (Test-Path "$out\$sha.summary.json")) { throw 'Unexpected short window result' }
    $ticket = Get-Content "$root\request.json" -Raw | ConvertFrom-Json
    # Simulate a reboot during a claimed window. Keep the original samples intact.
    $before = (Get-FileHash "$out\$sha.samples.jsonl").Hash
    '{"state":"Running"}' | Set-Content "$out\status.json" -Encoding ascii
    $key = "HKLM:\SOFTWARE\SaintVisionObserverBoot-$($ticket.id)"
    if (!(Test-Path -LiteralPath $key)) { throw 'Missing volatile activation' }
    Remove-Item -LiteralPath $key
    $ticket | ConvertTo-Json | Set-Content "$root\request.json" -Encoding utf8NoBOM
    Start-ScheduledTask -TaskPath '\' -TaskName SaintVisionObserver
    Start-Sleep -Seconds 2
    Wait-Idle
    if ((Get-Observation).window -ne 'InterruptedByReboot' -or
        (Get-FileHash "$out\$sha.samples.jsonl").Hash -ne $before) { throw 'Resumed across boot' }
    # A pending request from a previous boot has no claim directory yet.
    foreach ($case in 'missing','different') {
        $ticket.id = [guid]::NewGuid().ToString('N')
        $ticket | ConvertTo-Json | Set-Content "$root\request.json" -Encoding utf8NoBOM
        if ($case -eq 'different') {
            $key = "HKLM:\SOFTWARE\SaintVisionObserverBoot-$($ticket.id)"
            New-Item -Path $key | Out-Null
            New-ItemProperty -Path $key -Name Approval -Value ([guid]::NewGuid().ToString('N')) | Out-Null
        }
        Start-ScheduledTask -TaskPath '\' -TaskName SaintVisionObserver
        Start-Sleep -Seconds 2
        Wait-Idle
        if ((Get-Observation).window -ne 'InterruptedByReboot' -or
            (Test-Path "$root\windows\$($ticket.id)\progress.jsonl")) { throw 'Started pending request across boot' }
    }
    New-Item "$root\reject" -ItemType File | Out-Null
    Check-Refusal { & $cmd Start -Candidate $sha -ApproveStart }
    $refused = Get-Observation
    if ($refused.window -ne 'Refused' -or
        (Get-Content "$root\windows\$($refused.id)\status.json" -Raw | ConvertFrom-Json).reason -ne 'clientSecretFile is not readable') {
        throw 'Missing safe refusal'
    }
    'Diagnostic only. Task lifecycle and simulated reboot passed.'

} finally {
    & $cmd Stop
    & $cmd Remove
}
if (Get-ScheduledTask -TaskName SaintVisionObserver -ErrorAction SilentlyContinue) { throw 'Removal failed' }
