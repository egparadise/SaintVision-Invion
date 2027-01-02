param([string]$kind)
$ErrorActionPreference='Stop'
function Get-NetTCPConnection {
    [CmdletBinding()]param()
    if($kind -eq 'partial'){[pscustomobject]@{State='Established';LocalPort=22;RemotePort=1;OwningProcess=99}}
    if($kind -eq 'denied'){throw [UnauthorizedAccessException]::new('probe-denied')}
    Write-Error "probe-$kind"
}
& "$PSScriptRoot\Test-AgentsStopped.ps1"
$rc=$LASTEXITCODE
exit $rc
