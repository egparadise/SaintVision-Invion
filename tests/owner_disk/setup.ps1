# The disposable Windows: an ordinary account with its own SSH door, and a WSL machine for the Linux side.
$ErrorActionPreference = 'Stop'
python -m pip install -q pywinpty==2.0.15
$d = Split-Path (Get-Command python).Source
icacls $d /grant '*S-1-5-32-545:(OI)(CI)RX' | Out-Null
python -m venv 'C:\Program Files\SV Python'; & 'C:\Program Files\SV Python\Scripts\python.exe' -m pip install -q cryptography==46.0.3 pywinpty==2.0.15 pywin32
New-Item -ItemType Directory C:\trial, C:\trial\repo, C:\trial\usb, C:\bus, C:\bus\pub, C:\bus\private -Force | Out-Null
foreach ($n in 'tools', 'tests', 'deploy', 'contracts') { Copy-Item -Recurse $n "C:\trial\repo\$n" }
New-Item -ItemType Directory C:\trial\repo\services\control-plane | Out-Null; Copy-Item -Recurse services\control-plane\src C:\trial\repo\services\control-plane\src
icacls C:\trial /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null; icacls C:\bus /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null
New-LocalUser pc5 -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null
Add-LocalGroupMember -Group Users -Member pc5 -ErrorAction SilentlyContinue
if (-not (Test-Path "$env:SystemRoot\System32\OpenSSH\sshd.exe")) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }
New-Item -ItemType Directory "$env:ProgramData\ssh", C:\keys -Force | Out-Null
& "$env:SystemRoot\System32\OpenSSH\ssh-keygen.exe" -q -t ed25519 -N '""' -f C:\keys\door
Copy-Item C:\keys\door.pub C:\keys\pc5; icacls C:\keys\door /inheritance:r /grant:r "${env:USERNAME}:F" | Out-Null
New-Item -Path HKLM:\SOFTWARE\OpenSSH -Force | Out-Null
New-ItemProperty -Path HKLM:\SOFTWARE\OpenSSH -Name DefaultShell -Value "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Force | Out-Null
[IO.File]::WriteAllText("$env:ProgramData\ssh\sshd_config", "AuthorizedKeysFile C:/keys/%u`nStrictModes no`nPasswordAuthentication no`n")
Restart-Service sshd
'WINDOWS READY'
