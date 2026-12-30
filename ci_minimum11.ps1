$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true'){throw 'Runner only'}
. "$PSScriptRoot\minimum-guard.ps1"
. "$PSScriptRoot\publication.ps1"
$d=New-Item -ItemType Directory (Join-Path $env:TEMP ([guid]::NewGuid()))
$c=@{hosts=@('src','arc');machines=@{src='s';arc='a'};ssh_config="$d\ssh";generation='g';lock="$d\lock";latch="$d\latch";since="$d\since";pulse="$d\pulse";isolation='fixture-isolation';allow='fixture-allow';gateway='fixture-gateway';backend='fixture-backend'}
'x'|Set-Content $c.ssh_config
$c.ssh_hash=(Get-FileHash $c.ssh_config).Hash
$global:mode='unknown'
function ssh.exe{$global:LASTEXITCODE=0;$alias=$args[-2];@{machine=$c.machines[$alias];writer=$global:mode}|ConvertTo-Json -Compress}
function Notify-Minimum($config,$reason){Add-Content "$d\alerts" $reason}
function Enable-NetFirewallRule {Add-Content "$d\ops" block}
function Disable-NetFirewallRule {Add-Content "$d\ops" close}
function Set-Service {Add-Content "$d\ops" disable}
function Stop-Service {Add-Content "$d\ops" stop}
foreach($bad in @('{','{"generation":"wrong","state":"published"}')){
 $s=@{journal="$d\journal";generation='g';lock="$d\lock"}
 [IO.File]::WriteAllText($s.journal,$bad)
 try{Test-PublicationGuard $s;throw 'Unexpected accept'}catch{if($_.Exception.Message -eq 'Unexpected accept'){throw};$state=Minimum-Tick $c $true}
 if($state -ne 'unknown' -or (Test-Path "$d\ops")){throw 'Unknown interrupted login'}
}
$global:mode='active';$state=Minimum-Tick $c $true
if($state -ne 'active' -or !(Test-Path $c.latch) -or @(Get-Content "$d\ops").Count -lt 6){throw 'Confirmed active not fenced'}
$global:mode='closed';[void](Minimum-Tick $c $false)
if(!(Test-Path $c.latch)){throw 'Latch lost'}
'CORRUPT_OR_WRONG_JOURNAL_INDEPENDENT_ALERT_AND_FENCE_PASS'
