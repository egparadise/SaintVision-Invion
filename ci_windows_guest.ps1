# Run only in a disposable GitHub-hosted Windows runner. Never reboot the runner.
$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true'){throw 'Disposable Actions runner required'}
function Native([string[]]$Argv){& docker.exe @Argv;if($LASTEXITCODE){throw ('Docker failed: '+$Argv[0])}}
$hyper=Get-WindowsFeature -Name Hyper-V
$cpu=Get-CimInstance Win32_Processor | Select-Object -First 1
"Hyper-V installed=$($hyper.Installed); nested VM extensions=$($cpu.VMMonitorModeExtensions)"
if(!$hyper.Installed){throw 'This hosted SKU has no Hyper-V role for an independent Windows kernel reboot'}
$image='mcr.microsoft.com/windows/servercore:ltsc2022'
Native @('pull',$image)
$n='fixture-boot-check'
Native @('create','--isolation=hyperv','--name',$n,$image,'powershell.exe','-NoProfile','-Command','Start-Sleep -Seconds 900')
try{
    Native @('start',$n)
    $temp=Join-Path $env:RUNNER_TEMP 'boot-setup.ps1'
    @'
$ErrorActionPreference='Stop'
foreach($name in 'SaintVisionIdP','SaintVisionIdPGateway'){
    New-Service -Name $name -BinaryPathName "$env:SystemRoot\System32\cmd.exe" -StartupType Disabled | Out-Null
}
try{
    foreach($n in 'BFE','MpsSvc'){
        $service=Get-Service $n -ErrorAction Stop
        if($service.Status -ne 'Running'){Set-Service $n -StartupType Manual;Start-Service $n}
    }
    New-NetFirewallRule -Name SaintVisionIdP-Isolation -DisplayName FixtureBlock -Action Block -Direction Inbound -Protocol TCP -LocalPort 443 | Out-Null
    New-NetFirewallRule -Name SaintVisionIdP-LAN443 -DisplayName FixtureAllow -Action Allow -Direction Inbound -Enabled False -Protocol TCP -LocalPort 443 | Out-Null
    [IO.File]::WriteAllText('C:\mode','full')
}catch{
    [IO.File]::WriteAllText('C:\mode','scm')
    Write-Output 'GUEST_FIREWALL_UNAVAILABLE; measuring SCM and kernel boot separately'
}
'@ | Set-Content $temp -Encoding ascii
    foreach($pair in @(@($temp,'C:\setup.ps1'),@("$PSScriptRoot\verify-windows-boot.ps1",'C:\boot.ps1'))){
        $payload=[Convert]::ToBase64String([IO.File]::ReadAllBytes($pair[0]))
        $cmd="[IO.File]::WriteAllBytes('$($pair[1])',[Convert]::FromBase64String('$payload'))"
        $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
        Native @('exec',$n,'powershell','-NoProfile','-EncodedCommand',$encoded)
    }
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\setup.ps1')
    $mode=(& docker.exe exec $n cmd /c type C:\mode) -join ''
    if($LASTEXITCODE -ne 0 -or $mode -notin 'full','scm'){throw 'Guest feature state unknown'}
    function GuestFacts {
        $probe=@'
$ErrorActionPreference='Stop'
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().Ticks
foreach($name in 'SaintVisionIdP','SaintVisionIdPGateway'){
    $s=Get-CimInstance Win32_Service -Filter "Name='$name'"
    if(!$s -or $s.State -ne 'Stopped' -or $s.StartMode -ne 'Disabled' -or $s.ProcessId -ne 0){throw 'Service fence lost'}
}
"$boot"
'@
        $code=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($probe))
        $result=(& docker.exe exec $n powershell -NoProfile -EncodedCommand $code) -join ''
        if($LASTEXITCODE -ne 0 -or $result -notmatch '^[0-9]+$'){throw 'Guest SCM or boot unknown'}
        return $result
    }
    $before=GuestFacts
    if($mode -eq 'full'){Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','Before','C:\boot.json')}
    Native @('stop','-t','5',$n)
    Native @('start',$n)
    $after=GuestFacts
    if($before -eq $after){throw 'Distinct Windows kernel boot not established'}
    if($mode -eq 'full'){Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','After','C:\boot.json')}
    Write-Output "WINDOWS_DISTINCT_KERNEL_BOOTS_DISABLED_STOPPED_PID_ZERO firewall=$mode"
}finally{Native @('rm','-f',$n)}

