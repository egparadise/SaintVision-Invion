# 일회용 Windows에 PC3와 로그인 서버의 대역을 세우고 section.py를 부른다
$ErrorActionPreference = 'Stop'; $python = 'C:\Py\python.exe'; $stand = "$PSScriptRoot\win_stand.py"; $screen = "$env:LOCALAPPDATA\SaintVisionScreen"; $issue = "$env:USERPROFILE\SaintVisionIssuance"
$me = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(10|172|192)\.' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -First 1).IPAddress; $ends = '10.99.0.1', '10.99.0.2', $me, '10.99.0.4', '10.99.0.5'
if (-not (Test-Path "$env:SystemRoot\System32\OpenSSH\sshd.exe")) { Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0 | Out-Null }
$null = New-Item -ItemType Directory C:\keys, C:\copy, $screen, C:\login, "$issue\founding-approved\node5", "$env:ProgramData\ssh" -Force
New-LocalUser 'sv-screen' -Password (ConvertTo-SecureString ('Aa1!' + [guid]::NewGuid()) -AsPlainText -Force) | Out-Null
[IO.File]::WriteAllText("$env:ProgramData\ssh\sshd_config", "AuthorizedKeysFile C:/keys/%u`nStrictModes no`nPasswordAuthentication no`nAllowTcpForwarding local`nPermitOpen 127.0.0.1:8080`n"); Restart-Service sshd -Force
& $python -m pip install -q cryptography pywinpty; $login, $token, $word, $issuer, $project, $nodes = (& $python -I $stand values) -split ' '; & $python -I $stand certs C:\login
& "$PSScriptRoot\win_address.ps1" '10.99.0.1', '10.99.0.2', '10.99.0.4', '10.99.0.5'
$null = Start-Process $python "-I $stand api" -WindowStyle Hidden; $null = Start-Process $python "-I $stand login C:\login $me" -WindowStyle Hidden
[IO.File]::WriteAllText('C:\node.py', "import socketserver`nclass H(socketserver.BaseRequestHandler):`n    def handle(self): pass`nsocketserver.ThreadingTCPServer(('0.0.0.0', 8443), H).serve_forever()`n"); $null = Start-Process $python '-I C:\node.py' -WindowStyle Hidden
Add-Content "$env:SystemRoot\System32\drivers\etc\hosts" "`n$me $login"; $null = Import-Certificate C:\login\ca.cer -CertStoreLocation Cert:\LocalMachine\Root
$host1 = ([IO.File]::ReadAllText("$env:ProgramData\ssh\ssh_host_ed25519_key.pub") -split ' ')[0..1] -join ' '; [IO.File]::WriteAllText("$screen\known_hosts", "sv-screen-pc3 $host1`n")
[IO.File]::WriteAllText("$screen\screen.json", (@{ pc3 = $me; pins = @{ known_hosts = (Get-FileHash "$screen\known_hosts").Hash.ToLower() } } | ConvertTo-Json))
$m = [ordered]@{}; $n = [ordered]@{}; 0..4 | ForEach-Object { $m["node$($_ + 1)"] = @{ id = $nodes[$_]; endpoint = "https://$($ends[$_]):8443" }; $n["node$($_ + 1)"] = $nodes[$_] }
[IO.File]::WriteAllText("$issue\founding-approved\node5\founding.json", (@{ members = $m } | ConvertTo-Json -Depth 5)); [IO.File]::WriteAllText("$issue\relay.json", (@{ nodes = $n } | ConvertTo-Json))
# 관측기는 잠들 수 있는 PC에서 시작하지 않는다
foreach ($one in '29f6c1db-86da-48c5-9fdb-f2b67b1f44da', '9d7815a6-7ee4-497e-8888-515a05f02364') { foreach ($way in '/setacvalueindex', '/setdcvalueindex') { & powercfg.exe $way SCHEME_CURRENT 238c9fa8-0aad-41ed-83f4-97be242c8f20 $one 0 } }; & powercfg.exe /setactive SCHEME_CURRENT
$env:PYTHONUTF8 = '1'; & $python -B "$PSScriptRoot\section.py" C:\copy "$env:GITHUB_WORKSPACE\product" '10.99.0.5'; exit $LASTEXITCODE
