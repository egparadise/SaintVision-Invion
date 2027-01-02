param($Python,[switch]$Fail)
$ErrorActionPreference='Stop'
if($PSVersionTable.PSVersion.ToString() -notlike '5.1.*'){throw 'version'}
$trial=& $Python -IB -X utf8 "$PSScriptRoot\lab.py"
$rc=$LASTEXITCODE
if($rc -ne 0){throw 'lab'}
$lab=$trial[0]
$hash=$trial[1]
function Get-NetTCPConnection { if($Fail){throw 'DEMO_REFUSAL_VISIBLE'}; return @() }
function Join-Path($Path,$ChildPath) {
    if($ChildPath -eq 'Docker\Docker\resources\bin\docker.exe'){return "$lab\mock.cmd"}
    Microsoft.PowerShell.Management\Join-Path $Path $ChildPath
}
"PS51 CONSOLE $lab"
. "$lab\start.ps1" $Python lab "$lab\card.json" $hash $lab
if(!(Test-Path "$lab\lab-pc5\14.done")){throw 'missing'}
'PS51_OK'
