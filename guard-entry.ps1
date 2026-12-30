# Boot and periodic guard, installed in the admin-only service control directory.
$ErrorActionPreference='Stop'
$base=Join-Path $env:ProgramFiles 'SaintVisionIdP'
try{
    $admission=Get-Content (Join-Path $base 'guard-admission.json') -Raw | ConvertFrom-Json
    if((Get-FileHash "$base\service.ps1").Hash -ne $admission.serviceSHA256){throw 'Unexpected service runner'}
    & "$base\service.ps1" -Action Guard -ApprovedWrapperSHA256 $admission.wrapperSHA256 -SiteSHA256 $admission.siteSHA256
}catch{
    # Independent containment also works if the review JSON or service wrapper cannot be read.
    $failure=$false
    foreach($op in @(
        {Enable-NetFirewallRule -Name 'SaintVisionIdP-Isolation' | Out-Null},
        {Disable-NetFirewallRule -Name 'SaintVisionIdP-LAN443' | Out-Null},
        {Set-Service SaintVisionIdPGateway -StartupType Disabled},
        {Set-Service SaintVisionIdP -StartupType Disabled},
        {Stop-Service SaintVisionIdPGateway},
        {Stop-Service SaintVisionIdP}
    )){try{& $op}catch{$failure=$true}}
    $text=if($failure){'PUBLICATION_GUARD_CONTAINMENT_INCOMPLETE'}else{'PUBLICATION_GUARD_CLOSED'}
    & eventcreate.exe /T ERROR /ID 911 /L APPLICATION /D $text | Out-Null
    exit 2
}

