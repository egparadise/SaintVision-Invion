# Pure journal regressions. No services or firewall rules are touched.
$ErrorActionPreference='Stop'
. "$PSScriptRoot/publication.ps1"
$d=Join-Path ([IO.Path]::GetTempPath()) ('torn13-'+[guid]::NewGuid())
$null=[IO.Directory]::CreateDirectory($d)
function Deny($probe){
    $denied=$false
    try{& $probe|Out-Null}catch{$denied=$true}
    if(!$denied){throw 'Unexpected acceptance'}
}
try{
    foreach($label in 'abort','publish','reopen','first'){
        $s=@{journal=(Join-Path $d $label);generation='trial'}
        if($label -ne 'first'){Write-PublicationEvent $s.journal attempting trial}
        if($label -eq 'publish'){Write-PublicationEvent $s.journal opening trial}
        if($label -eq 'reopen'){Write-PublicationEvent $s.journal failed trial}
        $out=[IO.File]::Open($s.journal,'Append','Write','Read')
        try{
            if($label -eq 'publish'){$out.WriteByte(0)}
            elseif($label -eq 'reopen'){$out.WriteByte(255)}
            else{$out.WriteByte(123)}
            $out.Flush($true)
        }finally{$out.Dispose()}
        $original=[IO.File]::ReadAllBytes($s.journal)
        Deny {Read-RecoveryEvent $s -All}
        if((Read-RecoveryEvent $s).state -ne 'repair-pending'){throw 'Audited direction not selected'}
        $tag='torn-tail-r13-'+(Get-RecoveryHash $original)
        $snapshot=$s.journal+'.'+$tag+'.bin'
        if([Convert]::ToBase64String([IO.File]::ReadAllBytes($snapshot)) -cne [Convert]::ToBase64String($original)){throw 'Evidence bytes differ'}
        if((Read-RecoveryEvent $s).state -ne 'repair-pending'){throw 'Cannot resume after marker'}
        Write-PublicationEvent $s.journal reopening trial
        Write-PublicationEvent $s.journal published trial
        if(@(Read-RecoveryEvent $s -All)[-1].state -ne 'published'){throw 'Recovered prefix unreadable'}
        [IO.File]::WriteAllBytes($snapshot,[byte[]](2,3))
        Deny {Read-RecoveryEvent $s}
    }
    foreach($label in 'middle','two'){
        $s=@{journal=(Join-Path $d $label);generation='trial'}
        Write-PublicationEvent $s.journal attempting trial
        [IO.File]::AppendAllText($s.journal,"{`n")
        if($label -eq 'middle'){
            Deny {Write-PublicationEvent $s.journal failed trial}
            [IO.File]::AppendAllText($s.journal,'{"state":"failed","generation":"trial"}'+[Environment]::NewLine)
        }
        else{[IO.File]::AppendAllText($s.journal,'{')}
        $before=Get-RecoveryHash ([IO.File]::ReadAllBytes($s.journal))
        Deny {Read-RecoveryEvent $s}
        if($before -ne (Get-RecoveryHash ([IO.File]::ReadAllBytes($s.journal)))){throw 'Rejected journal changed'}
    }
    'R13_TORN_TAIL_BYTES_MIDDLE_MULTIPLE_AND_SIDECAR_PASS'
}finally{
    # Delete only the flat fixture files created in this unique directory.
    foreach($file in [IO.Directory]::GetFiles($d)){[IO.File]::Delete($file)}
    [IO.Directory]::Delete($d)
}
