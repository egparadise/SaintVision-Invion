$ErrorActionPreference='Stop'
if($PSVersionTable.PSVersion.ToString() -notlike '5.1.*'){throw 'PowerShell 5.1 required'}
$k=Join-Path $PSScriptRoot 'Test-AgentsStopped.ps1'
if((Get-FileHash $k).Hash -ne 'e5a1f1f20c7d14bc34bdea5c2745c10ded6e8117d300fc68a55f0edd12b3f623'){throw 'pin'}
$engine="$PSHOME\powershell.exe"
Write-Host "PS $($PSVersionTable.PSVersion) OS $([Environment]::OSVersion.VersionString)"
function Measure-Check($tag,$expected,$fake='') {
    $watch=[Diagnostics.Stopwatch]::StartNew()
    if($fake){
        $result=& $engine -NoProfile -File "$PSScriptRoot\fault.ps1" $fake
        $rc=$LASTEXITCODE
    }else{
        $result=& $engine -NoProfile -File $k
        $rc=$LASTEXITCODE
    }
    $watch.Stop()
    Write-Host "K1 $tag exit=$rc ms=$($watch.ElapsedMilliseconds)"
    $result | ForEach-Object { Write-Host ($_ -replace '[^ -~]','.') }
    if($rc -ne $expected){throw "unexpected verdict $tag"}
    if($expected -eq 0 -and !($result -match '^AGENTS STOPPED')){throw 'missing success'}
    if($expected -eq 1 -and (!($result -match '^NOT STOPPED') -or !($result -match "번호 $PID\)?" ))){throw 'missing socket owner'}
    if($expected -eq 2 -and !($result -match "probe-$fake")){throw 'wrong error'}
}
& $engine -NoProfile -File $k -SelfTest
$rc=$LASTEXITCODE
if($rc){throw 'selftest'}
if(@(Get-NetTCPConnection | Where-Object State -eq Established).Count){throw 'expected no connections'}
1..4 | ForEach-Object { Measure-Check "empty-$_" 0 }
function Test-Pair([int]$port){
    $listener=[Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,$port)
    $client=[Net.Sockets.TcpClient]::new()
    $peer=$null
    try {
        $listener.Start()
        if($port -eq 22){Measure-Check 'listen-only' 0}
        $client.Connect('127.0.0.1',$listener.LocalEndpoint.Port)
        $peer=$listener.AcceptTcpClient()
        if(!@(Get-NetTCPConnection | Where-Object { $_.State -eq 'Established' -and $_.LocalPort -eq $listener.LocalEndpoint.Port }).Count){throw 'no pair'}
        if($port){Measure-Check "blocked-$port" 1}else{Measure-Check 'unrelated' 0}
    }finally{
        if($peer){$peer.Dispose()}
        $client.Dispose()
        $listener.Stop()
    }
}
foreach($port in 0,22,3389,5900){Test-Pair $port}
foreach($kind in 'query','denied','partial'){Measure-Check $kind 2 $kind}
$original=[IO.File]::ReadAllLines($k)[56]
foreach($row in @(@(22,1,1),@(3389,1,1),@(1,22,1),@(1,3389,1),@(1,5900,1),@(5900,1,0))){
    $rp,$lp,$want=$row
    function Get-NetTCPConnection {
        [CmdletBinding()]param()
        [pscustomobject]@{State='Listen';LocalPort=22;RemotePort=0;OwningProcess=8}
        [pscustomobject]@{State='Established';LocalPort=40000;RemotePort=40001;OwningProcess=7}
        [pscustomobject]@{State='Established';LocalPort=$lp;RemotePort=$rp;OwningProcess=9}
    }
    . ([scriptblock]::Create($original))
    if($ssh.Count -ne $want -or ($want -and $ssh[0] -ne '번호 9')){throw 'mixed filter'}
    Write-Host "MIXED PASS remote=$rp local=$lp count=$want"
}
Write-Host 'K1 NETWORK PASS'
