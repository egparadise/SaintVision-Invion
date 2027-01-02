$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REF_NAME -ne 'ci/codex/pc5-ps51-chain' -or $env:RUNNER_OS -ne 'Windows'){throw 'hosted job only'}
if($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1){throw 'Windows 5.1'}
if(!([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole('Administrators')){throw 'admin runner'}
$user='trial'+[guid]::NewGuid().ToString('N').Substring(0,10)
$pw=ConvertTo-SecureString ('T!5a'+[guid]::NewGuid().ToString('N')) -AsPlainText -Force
$python=(Get-Command python.exe).Source
$token=[guid]::NewGuid().ToString('N')
function Ordinary($stage,$id,$digest) {
  $log=Join-Path $env:RUNNER_TEMP "$stage.out"
  $err=Join-Path $env:RUNNER_TEMP "$stage.err"
  $p=Start-Process -FilePath $python -ArgumentList "-B -X utf8 -u tests/ps51synthetic/roles.py $stage $user $id $digest" -WorkingDirectory $PWD.Path -Credential $cred -LoadUserProfile -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $err -Wait -PassThru
  Get-Content $log,$err -Encoding UTF8
  if ($p.ExitCode -ne 0){throw "standard $stage"}
}
  $admin=Join-Path $PSScriptRoot 'real.ps1'
  $readOk=$true
  foreach($stage in 'prep','repeat'){
    & powershell.exe -NoProfile -File $admin $stage
    $rc=$LASTEXITCODE
    if($rc){$readOk=$false; "PREFLIGHT_REFUSED $stage"}
  }
$account=New-LocalUser -Name $user -Password $pw -AccountExpires (Get-Date).AddHours(1)
try {
  $group=Get-LocalGroup -SID 'S-1-5-32-545'
  if(!(Get-LocalGroupMember -Group $group | Where-Object {$_.SID -eq $account.SID})){Add-LocalGroupMember -Group $group -Member $account}
  $cred=[PSCredential]::new("$env:COMPUTERNAME\$user",$pw)
  Ordinary empty ([guid]::NewGuid().ToString('N')) none
  Ordinary make $token none
  $line=@(Get-Content (Join-Path $env:RUNNER_TEMP 'make.out') | Where-Object {$_ -cmatch '^STANDARD_HANDOVER [0-9a-f]{64}$'})
  if($line.Count -ne 1){throw 'handover'}
  $pin=$line[0].Split(' ')[1]
  if($readOk){
    & powershell.exe -NoProfile -File $admin site $token $pin
    $rc=$LASTEXITCODE
    if($rc){$readOk=$false}
  } else {'RECOVERY_ONLY synthetic stop before activation'}
  Ordinary back $token $pin
  if(!$readOk){throw 'role transition was not verified'}
  'WINDOW_TRANSITIONS_OK'
} finally {
  Remove-LocalUser -SID $account.SID
}
