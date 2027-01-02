param([string]$Python,[string]$Phase,[string]$Card,[string]$Pin,[string]$State)
if(-not [IO.Path]::IsPathRooted($Python) -or [Console]::IsInputRedirected -or [Console]::IsOutputRedirected -or [Console]::IsErrorRedirected){throw 'STOP terminal'}
$svArgs=@('-IB','-X','utf8',(Join-Path $PSScriptRoot 'human.py'))
$svLane=@('5',$Phase,$Card,$Pin,$State)
$svIds=& $Python @svArgs open @svLane '-' '-'
$svRC=$LASTEXITCODE
if($svRC -ne 0){throw 'STOP open'}
if(Test-Path Env:SV_COMPARE){throw "STOP env"}
if(Test-Path Env:SV_OTHERS){throw "STOP env"}
$svOthers=$null
$svMemo=$null
try {
foreach($svId in $svIds.Split(' ')){
    try {
        $env:SV_COMPARE=$svMemo
        $env:SV_OTHERS=$svOthers
        $svPacket=& $Python @svArgs prepare @svLane $svId '-'
        $svRC=$LASTEXITCODE
    } finally { $env:SV_COMPARE=$null; $env:SV_OTHERS=$null }
    if($svRC -ne 0){throw "STOP #$svId"}
    $svNext,$svPacket=$svPacket.Split("|",2)
    if($svPacket -ceq 'SKIP'){continue}
    $svBody=[Text.UTF8Encoding]::new($false,$true).GetString([Convert]::FromBase64String($svPacket))
    $svRC=0
    try {
        if($svBody -cne 'MANUAL'){
            $global:LASTEXITCODE=0
            . ([scriptblock]::Create($svBody))
            $svSuccess=$?
            $svRC=$LASTEXITCODE
            if(-not $svSuccess -and $svRC -eq 0){$svRC=1}
        }
    } catch { [Console]::Error.WriteLine($_.Exception.Message); $svRC=1 }
    finally { $svBody=$null; $svPacket=$null }
    $svFirst=& $Python @svArgs finish @svLane $svId $svRC
    $svRC=$LASTEXITCODE
    if($svRC -ne 0){throw "STOP #$svId"}
    if($svFirst){$svOthers=$svFirst}
    if($svNext -ne '-'){$svMemo=$svNext}
}
} finally {$svOthers=$null; $svFirst=$null; $svMemo=$null; $svNext=$null; $svPacket=$null}
'STAGE END'
