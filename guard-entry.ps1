# Boot and periodic guard, installed in the admin-only service control directory.
$ErrorActionPreference='Stop'
$base=Join-Path $env:ProgramFiles 'SaintVisionIdP'
$failed=$false
try{
    $a=Get-Content "$base\minimum-admission.json" -Raw|ConvertFrom-Json
    if((Get-FileHash "$base\minimum-guard.ps1").Hash -ne $a.script -or (Get-FileHash "$base\minimum.json").Hash -ne $a.config){throw 'Independent config'}
    . "$base\minimum-guard.ps1"
    $c=Get-Content "$base\minimum.json" -Raw|ConvertFrom-Json
    $initial=Minimum-Tick $c $false
    if($initial -ne 'active' -and !((Test-Path -LiteralPath $c.latch) -and [IO.File]::ReadAllText($c.latch) -ceq $c.generation)){
        try{
            $admission=Get-Content "$base\guard-admission.json" -Raw|ConvertFrom-Json
            if((Get-FileHash "$base\service.ps1").Hash -ne $admission.serviceSHA256){throw 'Wrapper hash'}
            & "$base\service.ps1" -Action Guard -ApprovedWrapperSHA256 $admission.wrapperSHA256 -SiteSHA256 $admission.siteSHA256
        }catch{$failed=$true;$initial=Minimum-Tick $c $true}
    }
    if(($initial -eq 'unknown' -or $failed) -and (Test-Path $c.since)){
        $age=[datetimeoffset]::UtcNow-[datetimeoffset]::Parse([IO.File]::ReadAllText($c.since))
        if($age.TotalMinutes -ge 3){
            foreach($i in 1..3){Start-Sleep -Seconds 12;$state=Minimum-Tick $c $failed;if($state -ne 'unknown' -and !$failed){break}}
        }
    }
}catch{
    & eventcreate.exe /T ERROR /ID 911 /L APPLICATION /D 'GUARD_CHECK_FAILED: inspect both source writer probes now'|Out-Null
    & msg.exe '*' /TIME:30 'Guard failed: check both source writer probes now'|Out-Null
    exit 2
}
