#Requires -RunAsAdministrator
param([Parameter(Mandatory)][string]$Config,[Parameter(Mandatory)][string]$ApprovedSHA256)
$ErrorActionPreference='Stop'
if((Get-FileHash -LiteralPath $Config).Hash -ne $ApprovedSHA256){throw 'Unsigned rehearsal settings'}
$c=Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json
if($c.service -notmatch '^IsolatedObserver[A-Za-z0-9_-]+$' -or $c.service -eq 'SaintVisionIdP'){throw 'Dedicated rehearsal service required'}
$s=Get-CimInstance Win32_Service -Filter "Name='$($c.service)'"
if($s.State -ne 'Stopped' -or $s.StartMode -ne 'Manual' -or $s.PathName.Trim('"') -ne $c.wrapper){throw 'Staged WinSW required'}
foreach($pair in @(@($c.wrapper,$c.wrapperHash),@($c.xml,$c.xmlHash),@($c.java,$c.javaHash),@($c.h2jar,$c.h2Hash),@($c.python,$c.pythonHash),@($c.source,$c.sourceHash),@($c.candidate,$c.sourceHash))){
    if((Get-FileHash -LiteralPath $pair[0]).Hash -ne $pair[1]){throw 'Rehearsal input digest mismatch'}
}
if($c.xml -ne [IO.Path]::ChangeExtension($c.wrapper,'.xml') -or $c.source -eq $c.candidate -or $c.candidate -notlike '*.mv.db'){throw 'Copy paths'}
foreach($file in $c.source,$c.candidate){
    $item=Get-Item -LiteralPath $file
    while($item){if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Linked path'};if($item -is [IO.FileInfo]){$item=$item.Directory}else{$item=$item.Parent}}
    $links=@(& fsutil.exe hardlink list $file)
    if($LASTEXITCODE -ne 0 -or $links.Count -ne 1){throw 'Hard link or inaccessible copy'}
}
$block=Get-NetFirewallRule -PolicyStore ActiveStore -Name $c.blockRule
if($block.Enabled -ne 'True' -or $block.Direction -ne 'Inbound' -or $block.Action -ne 'Block'){throw 'Inbound isolation'}
& "$PSScriptRoot\secret-dir.ps1" $c.evidence $c.readerSid
$before=Join-Path $c.evidence 'human.before'
$after=Join-Path $c.evidence 'human.after'
$pending=$c.secretFile+'.pending'
if(@($before,$after,$pending,$c.secretFile | Where-Object {Test-Path -LiteralPath $_}).Count){throw 'Fresh protected outputs required'}
$db=$c.candidate.Substring(0,$c.candidate.Length-6)
function Fingerprint($dest) {
    & $c.java --class-path $c.h2jar "$PSScriptRoot\HumanDigest.java" $db $dest
    if($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $dest)){throw 'Offline fingerprint failed'}
}
Fingerprint $before
try{
    Start-Service $c.service
    $deadline=[datetime]::UtcNow.AddSeconds(90)
    do {
        $port=@(Get-NetTCPConnection -State Listen -LocalPort 9443 -ErrorAction SilentlyContinue)
        if($port.Count){break}
        Start-Sleep -Milliseconds 300
    }while([datetime]::UtcNow -lt $deadline)
    if($port.Count -ne 1 -or $port[0].LocalAddress -ne '127.0.0.1' -or (Get-Process -Id $port[0].OwningProcess).Path -ne $c.java){throw 'Isolated native JVM missing'}
    $servicePid=(Get-CimInstance Win32_Service -Filter "Name='$($c.service)'").ProcessId
    $ancestor=$port[0].OwningProcess
    $seen=@{}
    while($ancestor -and !$seen.ContainsKey($ancestor) -and $ancestor -ne $servicePid){
        $seen[$ancestor]=$true
        $ancestor=(Get-CimInstance Win32_Process -Filter "ProcessId=$ancestor" -ErrorAction Stop).ParentProcessId
    }
    if(!$servicePid -or $ancestor -ne $servicePid){throw 'Listener outside isolated service tree'}
    & $c.python -I -B "$PSScriptRoot\observer_client.py" --realm $c.realm --client $c.client --scope $c.scope --audience $c.audience --hostname $c.hostname --ca $c.ca --reader-sid $c.readerSid --output $pending
    if($LASTEXITCODE -ne 0){throw 'Observer provisioning failed'}
}finally{
    Stop-Service $c.service
}
if((Get-Service $c.service).Status -ne 'Stopped' -or (Get-NetTCPConnection -State Listen -LocalPort 9443 -ErrorAction SilentlyContinue)){throw 'Candidate still active'}
Fingerprint $after
if((Get-FileHash $before).Hash -ne (Get-FileHash $after).Hash -or (Get-FileHash $c.source).Hash -ne $c.sourceHash){throw 'Protected data changed. Quarantine candidate and pending secret.'}
[IO.File]::Move($pending,$c.secretFile)
'OBSERVER_HUMAN_DATA_UNCHANGED'

