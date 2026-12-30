# Byte-position crash tests using the real journal and audited Reopen.
# Only the external machines, firewall, audit response and SCM are simulated.
$ErrorActionPreference='Stop'
. "$PSScriptRoot/publication.ps1"
$d=Join-Path ([IO.Path]::GetTempPath()) ('journal14-'+[guid]::NewGuid())
$null=[IO.Directory]::CreateDirectory($d)
$s=@{generation='fixture';journal="$d/journal";lock="$d/lock";recovery_probe="$d/audit.ps1";active_config="$d/config";backend='b';gateway='g'}
'param($g,$n);@{generation=$g;nonce=$n;completeSincePublication=$true;allThreeAccountLedgersUnchanged=$true;freezeConfigurationVerified=$true;ownerApproved=$true}|ConvertTo-Json -Compress;exit 0'|Set-Content $s.recovery_probe
'freeze'|Set-Content $s.active_config
$s.recovery_probe_hash=(Get-FileHash $s.recovery_probe).Hash
$s.active_config_hash=(Get-FileHash $s.active_config).Hash
function Enter-PublicationFence($site){$script:public=$false}
function Assert-RecoveryFence($site){if($script:public){throw 'target still open'}}
function Assert-PublicationMemory{}
function Invoke-Witness($site,$action){
    if($action -eq 'watch'){if($script:source){return 'active'};return 'closed'}
    if($action -ne 'reconcile'){throw 'unexpected witness operation'}
    if($script:source){throw 'source still open'}
}
function Set-Service {}
function Start-Service {if($script:public -or $script:source){throw 'unsafe service start'}}
function Enable-NetFirewallRule {}
function Disable-NetFirewallRule {
    $script:openings++
    if($script:source){throw 'DUAL WRITER'}
    $script:public=$true
}
function Frame([string]$state){
    $path=Join-Path $d 'frame'
    if([IO.File]::Exists($path)){[IO.File]::Delete($path)}
    Write-PublicationEvent $path $state fixture
    return ,([IO.File]::ReadAllBytes($path))
}
function Slice([byte[]]$bytes,[int]$length){
    $part=New-Object byte[] $length
    [Array]::Copy($bytes,$part,$length)
    return ,$part
}
function Check-Reopen([byte[]]$image,[bool]$allowed){
    foreach($live in $true,$false){
        [IO.File]::WriteAllBytes($s.journal,$image)
        $script:source=$live
        $script:public=$false
        $script:openings=0
        $failure=$null
        try{Resume-Publication $s}catch{$failure=$_}
        $expect=$allowed -and !$live
        if($script:public -ne $expect -or $script:openings -ne [int]$expect -or ($null -eq $failure) -ne $expect){
            throw "Unexpected recovery state ($scenario byte $pos, source=$live, expected=$expect): $failure"
        }
        if($expect){
            $events=@(Read-RecoveryEvent $s -All)
            if($events[-1].state -ne 'published'){throw 'Recovery produced unreadable history'}
        }
    }
}
try{
    $count=0
    # Actual predecessors in Publish, Guard, Abort, Reopen, and Normal.
    $paths=[ordered]@{
        attempting='';opening='attempting';published='attempting,opening';failed='attempting,opening';
        fencing='published';'guard-fenced'='published,fencing';reopening='published,fencing,guard-fenced';
        'normal-changing'='published';'normal-failed'='published,normal-changing'
    }
    foreach($scenario in $paths.Keys){
        [byte[]]$prefix=@()
        if($paths[$scenario]){foreach($name in $paths[$scenario].Split(',')){$prefix+=Frame $name}}
        $frame=Frame $scenario
        for($pos=0;$pos -le $frame.Length;$pos++){
            Check-Reopen ([byte[]]($prefix+(Slice $frame $pos))) $true
            $count++
        }
    }
    # Second interruption immediately after a one-fault recovery is recorded.
    # Cover every byte of every possible next recovery/publication record.
    [byte[]]$broken=(Frame 'attempting')+[byte]123
    [IO.File]::WriteAllBytes($s.journal,$broken)
    $null=Read-RecoveryEvent $s
    $repaired=[IO.File]::ReadAllBytes($s.journal)
    foreach($scenario in $paths.Keys){
        $frame=Frame $scenario
        $complete=$frame.Length-[Environment]::NewLine.Length
        for($pos=0;$pos -le $frame.Length;$pos++){
            Check-Reopen ([byte[]]($repaired+(Slice $frame $pos))) ($pos -eq 0 -or $pos -ge $complete)
            $count++
        }
    }
    # Interrupt the repair marker itself, including its inserted LF, CR and LF.
    $scenario='repair marker'
    $marker=Slice $repaired $repaired.Length
    $end=$marker.Length-[Environment]::NewLine.Length
    for($pos=$broken.Length;$pos -le $marker.Length;$pos++){
        Check-Reopen (Slice $marker $pos) ($pos -le $broken.Length+1 -or $pos -ge $end)
        $count++
    }
    # Abort from a complete attempting record missing CRLF or missing LF.
    $scenario='Abort separator'
    $frame=Frame 'attempting'
    function Invoke-Witness($site,$action){if($action -ne 'abandon'){throw 'unexpected operation'}}
    foreach($pos in ($frame.Length-2),($frame.Length-1)){
        [IO.File]::WriteAllBytes($s.journal,(Slice $frame $pos))
        $script:source=$false;$script:public=$false
        Stop-UnopenedPublication $s
        $events=@(Read-RecoveryEvent $s -All)
        if($events.Count -ne 2 -or $events[1].state -ne 'failed' -or $script:public){throw 'Abort joined records'}
    }
    "R14_ALL_BYTE_CUTS_AND_SECOND_FAILURE_PASS cases=$count source_open_and_closed"
}finally{
    foreach($file in [IO.Directory]::GetFiles($d)){[IO.File]::Delete($file)}
    [IO.Directory]::Delete($d)
}
