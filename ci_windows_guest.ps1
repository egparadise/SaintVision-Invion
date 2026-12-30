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
New-NetFirewallRule -Name SaintVisionIdP-Isolation -DisplayName FixtureBlock -Action Block -Direction Inbound -Protocol TCP -LocalPort 443 | Out-Null
New-NetFirewallRule -Name SaintVisionIdP-LAN443 -DisplayName FixtureAllow -Action Allow -Direction Inbound -Enabled False -Protocol TCP -LocalPort 443 | Out-Null
'@ | Set-Content $temp -Encoding ascii
    foreach($pair in @(@($temp,'C:\setup.ps1'),@("$PSScriptRoot\verify-windows-boot.ps1",'C:\boot.ps1'))){
        $payload=[Convert]::ToBase64String([IO.File]::ReadAllBytes($pair[0]))
        $cmd="[IO.File]::WriteAllBytes('$($pair[1])',[Convert]::FromBase64String('$payload'))"
        $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
        Native @('exec',$n,'powershell','-NoProfile','-EncodedCommand',$encoded)
    }
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\setup.ps1')
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','Before','C:\boot.json')
    Native @('stop','-t','5',$n)
    Native @('start',$n)
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','After','C:\boot.json')
}finally{Native @('rm','-f',$n)}

