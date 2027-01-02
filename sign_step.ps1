$ErrorActionPreference='Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REF -ne 'refs/heads/ci/codex/field-linkage') {throw 'runner'}
$python=(Get-Command python).Source
& $python -m pip install -q pywinpty==2.0.15 cryptography==46.0.3
if ($LASTEXITCODE) {throw 'install'}
icacls (Split-Path $python) /grant '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
if ($LASTEXITCODE) {throw 'python permissions'}
$name='svsynthetic'
$pw=ConvertTo-SecureString ('Aa9!'+[guid]::NewGuid()) -AsPlainText -Force
$user=New-LocalUser -Name $name -Password $pw
$cred=[PSCredential]::new("$env:COMPUTERNAME\$name",$pw)
$folder='C:\synthetic'
New-Item -Type Directory $folder | Out-Null
Copy-Item public145,scope-147b.ps1,public_keys.py,tools,input,outgoing,public_release.py,bridge.py,mode.ps1,key.ps1,sign.ps1 $folder -Recurse
New-Item -Type Directory "$folder\deploy\lan" -Force | Out-Null
Copy-Item deploy/lan/peer_policy_phase.py "$folder\deploy\lan"
Set-Content "$folder\identity.txt" $user.SID.Value -Encoding ascii
Set-Content "$folder\grant.txt" $env:REQUEST_PIN -Encoding ascii
Set-Content "$folder\pin.txt" $env:INPUT_PIN -Encoding ascii
icacls $folder /grant ("*"+$user.SID.Value+":(OI)(CI)M") | Out-Null
if ($LASTEXITCODE) {throw 'user permissions'}
@"
import os,runpy,sys
from pathlib import Path
os.environ.update(GITHUB_ACTIONS='$env:GITHUB_ACTIONS',RUNNER_ENVIRONMENT='$env:RUNNER_ENVIRONMENT',GITHUB_REF='$env:GITHUB_REF')
sys.argv=['bridge.py','windows']
try:
    runpy.run_path('bridge.py',run_name='__main__')
except Exception as exc:
    import traceback
    frames=[str(f.lineno) for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).name=='bridge.py']
    Path('failure.txt').write_text(type(exc).__name__+' '+','.join(frames),encoding='ascii')
    raise SystemExit(1)
"@ | Set-Content "$folder\runner.py" -Encoding ascii
$p=Start-Process -Credential $cred -LoadUserProfile -FilePath $python -WorkingDirectory $folder -ArgumentList '-B runner.py' -Wait -PassThru -WindowStyle Hidden
if ($p.ExitCode -ne 0) {
  if (Test-Path "$folder\stage.txt") {
    $stage=Get-Content "$folder\stage.txt" -Raw
    if ($stage -in @('key.ps1','sign.ps1','mode.ps1','scope-147b.ps1','release.ps1')) {Write-Output $stage}
  }
  if (Test-Path "$folder\failure.txt") {
    $kind=Get-Content "$folder\failure.txt" -Raw
    if ($kind -cmatch '^[a-zA-Z]{1,36} [0-9,]{0,50}$') {Write-Output $kind}
  }
  if (Test-Path "$folder\diag.txt") {
    $diag=Get-Content "$folder\diag.txt" -Raw
    if ($diag -cmatch '\A(?:PROMPT [0-9] FLAGS [01]{9}|CHECK [0-8] AT [0-8] LINE [0-9]{1,3})\z') {Write-Output $diag}
  }
  throw 'signing failed'
}
$pin=(Get-Content "$folder\outpin.txt" -Raw).Trim()
if ($pin -cnotmatch '^[0-9a-f]{64}$') {throw 'bad pin'}
