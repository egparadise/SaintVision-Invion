# Boot and periodic guard, installed in the admin-only service control directory.
$ErrorActionPreference='Stop'
$base=Join-Path $env:ProgramFiles 'SaintVisionIdP'
try{
    $admission=Get-Content (Join-Path $base 'guard-admission.json') -Raw | ConvertFrom-Json
    if((Get-FileHash "$base\service.ps1").Hash -ne $admission.serviceSHA256){throw 'Unexpected service runner'}
    & "$base\service.ps1" -Action Guard -ApprovedWrapperSHA256 $admission.wrapperSHA256 -SiteSHA256 $admission.siteSHA256
}catch{
    & eventcreate.exe /T ERROR /ID 911 /L APPLICATION /D 'PUBLICATION_GUARD_UNVERIFIED_CHECK_OWNER' | Out-Null
    exit 2
}
