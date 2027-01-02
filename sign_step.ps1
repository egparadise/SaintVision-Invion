$ErrorActionPreference='Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REF -ne 'refs/heads/ci/codex/field-linkage') {throw 'runner'}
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
Copy-Item tools,input,bridge.py,mode.ps1,key.ps1,sign.ps1 $folder -Recurse
Set-Content "$folder\pin.txt" $env:INPUT_PIN -Encoding ascii
icacls $folder /grant ("*"+$user.SID.Value+":(OI)(CI)M") | Out-Null
if ($LASTEXITCODE) {throw 'user permissions'}
$p=Start-Process -Credential $cred -LoadUserProfile -FilePath $python -WorkingDirectory $folder -ArgumentList '-B bridge.py windows' -Wait -PassThru -WindowStyle Hidden
if ($p.ExitCode -ne 0) {
  if (Test-Path "$folder\stage.txt") {
    $stage=Get-Content "$folder\stage.txt" -Raw
    if ($stage -in @('key.ps1','sign.ps1','mode.ps1')) {Write-Output $stage}
  }
  throw 'signing failed'
}
$pin=(Get-Content "$folder\outpin.txt" -Raw).Trim()
if ($pin -cnotmatch '^[0-9a-f]{64}$') {throw 'bad pin'}
