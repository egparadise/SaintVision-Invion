# NB-225b, unchanged, by Windows PowerShell 5.1 and Windows' own ssh.exe. Only marks are printed.
$ErrorActionPreference='Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5) { throw 'Windows PowerShell 5.1 only' }
$here=Split-Path -Parent $MyInvocation.MyCommand.Path
$ssh=Join-Path $env:SystemRoot 'System32\OpenSSH'
"WINDOWS $($PSVersionTable.PSVersion) ssh $((Get-Item "$ssh\ssh.exe").VersionInfo.FileVersion)"
"CONSOLE input $([Console]::InputEncoding.CodePage) marker bytes $([Console]::InputEncoding.GetPreamble().Length)"
[Console]::InputEncoding=New-Object Text.UTF8Encoding $false   # PowerShell 5.1 puts that marker before piped text, which spoils the first line of authorized_keys
function Invoke-Machine { param([string]$Step,[string]$Text)
  Push-Location $here
  try { if ($Text) { $out=$Text | wsl.exe -d pc1 -u root -- bash windows-pc1.sh $Step } else { $out=wsl.exe -d pc1 -u root -- bash windows-pc1.sh $Step } ; if ($LASTEXITCODE) { throw "machine $Step" }; $out } finally { Pop-Location }
}
$null=Start-Process wsl.exe -ArgumentList '-d pc1 -u root -- sleep 1100' -WindowStyle Hidden -PassThru   # the guest stops when nothing of Windows uses it
$w=Join-Path $env:RUNNER_TEMP 'pc5 first'; New-Item -ItemType Directory $w | Out-Null   # a folder name with a space, as a Windows account may have
$key=Join-Path $w 'mine'
& cmd.exe /c "`"$ssh\ssh-keygen.exe`" -q -t ed25519 -N `"`" -C synthetic -f `"$key`""
if ($LASTEXITCODE) { throw 'key' }
Invoke-Machine key ([IO.File]::ReadAllText("$key.pub"))
Invoke-Machine ready
$address=(Invoke-Machine address).Trim()
$public=(Invoke-Machine host).Trim(); $hostFile=Join-Path $w 'host.pub'; [IO.File]::WriteAllText($hostFile,$public+"`n")
$fp=((& "$ssh\ssh-keygen.exe" -lf $hostFile) -split ' ')[1]
$known=Join-Path $w 'known_hosts'; [IO.File]::WriteAllText($known,"$address "+(($public -split ' ')[0..1] -join ' ')+"`n")
$block=([IO.File]::ReadAllText((Join-Path $here 'blocks.json'),[Text.Encoding]::UTF8) | ConvertFrom-Json).blocks.'NB-225b'
$sha=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($block.text))).Replace('-','').ToLower()
if ($sha -ne $block.sha256) { throw 'block' }
# Only after a failure: did ssh.exe offer the key, and why did PC1 refuse it. Addresses, prints and paths are hidden.
function Show-Reason {
  $ErrorActionPreference='Continue'
  $seen=@(& "$ssh\ssh.exe" -v -F none -i $key -l pc1user -T -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o GlobalKnownHostsFile=none -o "UserKnownHostsFile=`"`"`"$known`"`"`"" $address true 2>&1 | ForEach-Object { "$_" })
  $seen | Where-Object { $_ -match 'identity file|Offering|Load key|Authentications|Server accepts|Permission|passphrase|bad perm|Next auth' } | Select-Object -First 12 | ForEach-Object { 'CLIENT '+($_ -replace '(\d{1,3}\.){3}\d{1,3}|SHA256:\S+|[A-Za-z]:\\.*(?=\\)','#') }
  $mine=(& "$ssh\ssh-keygen.exe" -lf "$key.pub") -split ' '
  Invoke-Machine why $mine[1]
}
function Read-First { param([string]$Label,[hashtable]$Want,[string]$Print=$fp,[switch]$Refused,[string]$Check='first')
  $values=@{Address=$address;Account='pc1user';KeyFile=$key;Pinned=$known;HostFp=$Print;Ports='34501,34502';Check=$Check}
  $text=$block.text
  foreach ($n in $values.Keys) { $m=[regex]::Matches($text,"(?m)^\`$$n='<[^'\r\n]+>'"); if ($m.Count -ne 1) { throw "blank $n" }; $text=$text.Replace($m[0].Value,"`$$n='"+$values[$n]+"'") }
  $file=Join-Path $w 'b.ps1'; [IO.File]::WriteAllText($file,"[Console]::OutputEncoding=[Text.Encoding]::UTF8`r`n"+$text,(New-Object Text.UTF8Encoding $true))
  [Console]::OutputEncoding=[Text.Encoding]::UTF8
  $ErrorActionPreference='Continue'
  $out=@(& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $file 2>&1 | ForEach-Object { "$_" }); $code=$LASTEXITCODE
  $ErrorActionPreference='Stop'
  if ($Refused) { if ($code -eq 0 -or $out -contains 'PC1_FIRST_READ_DONE' -or !(($out -join '') -match '접속하지 않았습니다')) { throw "WRONG $Label" }; "REFUSED NB-225b $Label"; return }
  $word=@{'맞음'='OK';'다름'='DIFF';'읽지 못함'='UNREAD';'값만 적음'='VALUE';'설치한 뒤 NB-243으로 다시 확인'='INSTALL';'PC1 앞에서 NB-254로 대조'='PLACED'}
  $full=@{11='OK';12='OK';13='OK';14='OK';15='INSTALL';16='OK';17='OK';18='VALUE';19='OK';20='OK';21='VALUE'}; foreach ($k in $Want.Keys) { $full[$k]=$Want[$k] }
  $got=@{}; foreach ($line in $out) { if ($line -match '^(\d\d)번 (.+)$') { $got[[int]$Matches[1]]=$word[$Matches[2]] } }
  $wrong=@($full.Keys | Sort-Object | Where-Object { $got[$_] -ne $full[$_] } | ForEach-Object { "$_ got $($got[$_]) want $($full[$_])" })
  $bad=@($full.Keys | Sort-Object | Where-Object { $full[$_] -in 'DIFF','UNREAD' -or ($Check -eq 'again' -and $_ -eq 15 -and $full[$_] -eq 'INSTALL') })
  $end=if ($bad.Count) { '22번 다름 또는 읽지 못함: '+($bad -join ', ')+'번.' } elseif ($Check -eq 'again') { '재점검에서 막는 것 없음' } else { '첫 읽기에서 막는 것 없음' }
  if ($code -or $wrong.Count -or !($out -contains 'PC1_FIRST_READ_DONE') -or !(@($out | Where-Object { $_.StartsWith($end) }).Count)) {
    "WRONG NB-225b $Label code $code $($wrong -join '; ')"; $out | Where-Object { $_ -match '중단|rror|denied|refused|verification|UNPROTECTED|timed out|No .* host key' } | Select-Object -First 6 | ForEach-Object { $_ -replace '(\d{1,3}\.){3}\d{1,3}|SHA256:\S+','#' }; Show-Reason; throw 'stop' }
  $kept=@(Get-ChildItem (Join-Path $env:LOCALAPPDATA 'SaintVisionFirstRead') -Filter 'pc1-*.txt' | Sort-Object LastWriteTime)[-1]
  if (@(Get-Content -LiteralPath $kept.FullName -Encoding UTF8)[-1] -cne 'END') { throw 'record' }
  "OK NB-225b $Label"
}
Read-First 'normal' @{}
Read-First 'again, but nothing was placed' @{19='DIFF'} -Check again
wsl.exe -d pc1 -u root -- install -d -m 755 /opt/saintvision
Read-First 'first, but our folder is there' @{19='DIFF'}
Read-First 'again, but programs are missing' @{19='PLACED'} -Check again
Invoke-Machine programs
Read-First 'again, our folder is there' @{15='OK';19='PLACED'} -Check again
wsl.exe -d pc1 -u root -- install -d -m 755 /etc/saintvision
Read-First 'again, and a folder that must not be there yet' @{15='OK';19='DIFF'} -Check again
wsl.exe -d pc1 -u root -- rmdir /etc/saintvision /opt/saintvision
wsl.exe -d pc1 -u root -- systemctl stop docker.socket docker.service
Read-First 'docker does not answer' @{12='UNREAD';13='UNREAD';15='OK';18='UNREAD'}
Read-First 'another host fingerprint' @{} ('SHA256:'+('A'*43)) -Refused
# The preparation day ends here: the same text once more, after PC1 has taken the key out. A PC1 that does not answer must not look like a refusal.
function Read-Gone { param([string]$Label,[bool]$Denied)
  $text=$block.text; $values=@{Address=$address;Account='pc1user';KeyFile=$key;Pinned=$known;HostFp=$fp;Ports='34501,34502';Check='first'}
  foreach ($n in $values.Keys) { $text=$text.Replace([regex]::Match($text,"(?m)^\`$$n='<[^'\r\n]+>'").Value,"`$$n='"+$values[$n]+"'") }
  $file=Join-Path $w 'b.ps1'; [IO.File]::WriteAllText($file,"[Console]::OutputEncoding=[Text.Encoding]::UTF8`r`n"+$text,(New-Object Text.UTF8Encoding $true))
  $ErrorActionPreference='Continue'; $out=(@(& "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File $file 2>&1 | ForEach-Object { "$_" }) -join ''); $code=$LASTEXITCODE; $ErrorActionPreference='Stop'
  $said=[regex]::Match($out,'Permission denied \([a-z,-]+\)').Value
  if ($code -eq 0 -or $out -match 'PC1_FIRST_READ_DONE' -or $out -notmatch 'PC1을 읽지 못했습니다\(종료 255\)' -or [bool]$said -ne $Denied) { throw "WRONG $Label" }
  "REFUSED NB-225b $Label | $said"
}
Invoke-Machine gone
Read-Gone 'after the key was taken out' $true
Invoke-Machine stopped
Read-Gone 'PC1 does not answer, which is not a refusal' $false
'PC1_WINDOWS_READ_PASS'
