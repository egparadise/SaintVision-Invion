# The end of Test-NewLogin.ps1 as written: the question order and the tables. SSH answers and typed Enter are stand-ins. Disposable Windows only.
param([Parameter(Mandatory)][string]$Script)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') { throw 'disposable machine only' }
if ("$($PSVersionTable.PSVersion)" -notlike '5.1*') { throw 'wrong shell' }
$text = [IO.File]::ReadAllText($Script, [Text.Encoding]::UTF8)
$e = $null; [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$e) | Out-Null; if ($e) { throw "parse: $e" }
$from = $text.IndexOf('foreach ($s in $order[$order.IndexOf($Start)..3])'); if ($from -lt 0) { throw 'loop not found' }
$order = [regex]::Match($text, "(?m)^\`$order = (.+?)\r?$").Groups[1].Value
function Connect-Host($key, $user, $address, $command, [switch]$Ask) {
  switch ($command) { 'host' { 'NTPSynchronized=yes' } 'hello' { 'refused' } 'echo OWNER-IN' { 'OWNER-IN' } 'echo STILL-IN' { 'Permission denied' } default { throw $command } } }
function Read-Host($Prompt) { $slot = [regex]::Match($Prompt, 'node\d').Value; if ($slot -eq $script:closeAt) { throw 'WINDOW CLOSED' }; [void]$script:asked.Add($slot); '' }
function Invoke-End([string]$Start, [string]$Close, [bool]$Owner, [string]$Root) {
  $script:asked = New-Object Collections.ArrayList; $script:closeAt = $Close; $keys = "$Root\SvSsh"; $known = "$keys\known_hosts"; $trust = "$Root\SaintVisionIssuance"; $ReadKey = 'read'
  $old = @([pscustomobject]@{ FullName = 'old'; Name = 'old' }); $hosts = @{}
  foreach ($i in 1..4) { $hosts["node$i"] = [pscustomobject]@{ slot = "node$i"; host = "203.0.113.$i"; user = "person$i"; owner = $Owner -and $i -ne 2 } }
  & ([scriptblock]::Create('$order = ' + $order + "`n" + $text.Substring($from))) 6>&1 | ForEach-Object { "$_" }
}
function New-Root { $r = Join-Path $env:RUNNER_TEMP ([guid]::NewGuid()); New-Item -ItemType Directory "$r\SvSsh", "$r\SaintVisionIssuance" | Out-Null
  'issue', 'relay', 'owner' | ForEach-Object { [IO.File]::WriteAllText("$r\SvSsh\$_", 'synthetic') }
  $all = ''; foreach ($i in 1..4) { $all += "203.0.113.$i ssh-ed25519 KEY$i`n"; [IO.File]::WriteAllText("$r\SaintVisionIssuance\node$i.known", "node$i ssh-ed25519 KEY$i`n") }
  [IO.File]::WriteAllText("$r\SvSsh\known_hosts", $all); $r }
function Assert($ok, $name) { if (-not $ok) { throw "FAILED $name" } }
$r = New-Root; $closed = $false
try { Invoke-End 'node2' 'node4' $true $r | Out-Null } catch { $closed = "$_" -eq 'WINDOW CLOSED'; if (-not $closed) { throw } }
Assert ($closed -and (($asked | Select-Object -Unique) -join ',') -eq 'node2,node3,node1') 'order'
Assert (-not (Test-Path "$r\SaintVisionIssuance\*.json")) 'no table before the end'; 'RESULT order node2 node3 node1, nothing written before node4'
$out = Invoke-End 'node4' '' $true $r
Assert ((($asked | Select-Object -Unique) -join ',') -eq 'node4' -and $out -contains 'CONNECTION TABLES READY') 'resume'
$t = Get-Content -Raw "$r\SaintVisionIssuance\recovery-owners.json" | ConvertFrom-Json
Assert ((($t.PSObject.Properties.Name) -join ',') -eq 'node1,node4') 'slots'
foreach ($i in 1, 4) { $s = $t."node$i"; Assert ($s.user -ceq "person$i" -and $s.host -eq "203.0.113.$i" -and $s.port -eq 22 -and $s.alias -eq "node$i" -and $s.knownHosts -eq "$r\SaintVisionIssuance\node$i.known" -and $s.identity -eq "$r\SvSsh\owner") "site $i" }
$i = Get-Content -Raw "$r\SaintVisionIssuance\issuance-transfer.json" | ConvertFrom-Json; Assert ($i.node2.user -ceq 'sv-issue' -and $i.node3.user -ceq 'sv-issue' -and $i.node2.identity -eq "$r\SvSsh\issue") 'issue'
$h = Get-Content -Raw "$r\SaintVisionIssuance\hosts.json" | ConvertFrom-Json; Assert ((($h.PSObject.Properties.Value.user | Select-Object -Unique) -join ',') -ceq 'sv-relay') 'relay'; 'RESULT four tables after node4'
$was = (Get-FileHash "$r\SaintVisionIssuance\*.json").Hash -join ','; Invoke-End 'node4' '' $true $r | Out-Null; Assert ($was -eq ((Get-FileHash "$r\SaintVisionIssuance\*.json").Hash -join ',')) 'again'
[IO.File]::WriteAllText("$r\SaintVisionIssuance\recovery-owners.json", '{}'); $no = ''; try { Invoke-End 'node4' '' $true $r | Out-Null } catch { $no = "$_" }; Assert ($no -like '*recovery-owners.json*') 'other content'; 'RESULT again the same, other content refused'
$r = New-Root; $out = Invoke-End 'node4' '' $false $r; Assert (-not (Test-Path "$r\SaintVisionIssuance\recovery-owners.json") -and ($out -join ' ') -like '*CONNECTION TABLES READY*' -and ($out -join ' ') -match 'PC1') 'no owner key'; 'RESULT without the owner key: said so, no recovery table'
$r = New-Root; Invoke-End 'node4' '' $true $r | Out-Null
& python -B "$PSScriptRoot\tables.py" "$r\SaintVisionIssuance"; if ($LASTEXITCODE) { throw 'FAILED product reader' }
'TABLES_TRIAL_DONE 5'
