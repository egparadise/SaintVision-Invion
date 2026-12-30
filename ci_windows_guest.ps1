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
    Native @('cp',$temp,"${n}:C:\setup.ps1")
    Native @('cp',"$PSScriptRoot\verify-windows-boot.ps1","${n}:C:\boot.ps1")
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\setup.ps1')
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','Before','C:\boot.json')
    Native @('stop','-t','5',$n)
    Native @('start',$n)
    Native @('exec',$n,'powershell','-ExecutionPolicy','Bypass','-File','C:\boot.ps1','After','C:\boot.json')
}finally{Native @('rm','-f',$n)}

