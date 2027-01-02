param([string]$Python, [string]$Repo, [int]$Part = 0, [int]$Of = 1)  # the cases do not depend on each other
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5) { throw 'Windows PowerShell 5.1 required' }
"PowerShell $($PSVersionTable.PSVersion)"
$here = $PSScriptRoot; $real = [Environment]::GetFolderPath('UserProfile')
$env:TEMP = $env:TMP = Join-Path $real 'AppData\Local\Temp'
$source = [IO.File]::ReadAllText((Join-Path $here 'NB-321.ps1'), [Text.Encoding]::UTF8)
$hold = ([regex]::Matches($source, "'(<[^'\r\n]+>)'") | ForEach-Object { $_.Groups[1].Value })
if ($hold.Count -ne 3) { throw 'inputs of the block changed' }
$away = $source.IndexOf("'", $source.IndexOf('$from = ')); $word = $source.Substring($away, $source.IndexOf("'", $away + 1) - $away + 1)
$script:count = 0; $script:turn = -1
function Invoke-Case($name, $want, [scriptblock]$prepare, [scriptblock]$after, $sha) {
  $script:turn++; if ($script:turn % $Of -ne $Part) { return }
  $top = Join-Path $real ("nb321 " + [guid]::NewGuid().ToString('N').Substring(0, 8)); New-Item -ItemType Directory $top | Out-Null
  try {
    $env:USERPROFILE = $top; $trust = "$top\SaintVisionIssuance"; $down = "$top\Downloads"; $home5 = "$trust\handover\plan-full"
    $pin = & $Python -B "$here\make321.py" $Repo $trust $down; if ($LASTEXITCODE) { throw 'fixture' }
    . $prepare
    $run = $source.Replace($hold[0], $Python).Replace($hold[1], $Repo).Replace($hold[2], $(if ($sha) { $sha } else { $pin }))
    $at = $run.IndexOf($word, $run.IndexOf('$from = ')); $run = $run.Substring(0, $at) + "'$down'" + $run.Substring($at + $word.Length)
    $before = @(Get-ChildItem $home5 -Force | Get-FileHash | ForEach-Object { $_.Path + $_.Hash })
    $loads = @(Get-ChildItem $down -Force -File | Get-FileHash | ForEach-Object { $_.Path + $_.Hash })
    $times = 1; if ($name -eq 'again') { $times = 2 }
    foreach ($n in 1..$times) {
      # A window of its own: a redirection inside PowerShell 5.1 would turn the STOP line into an error record.
      [IO.File]::WriteAllText("$top\run.ps1", $run, (New-Object Text.UTF8Encoding $true))
      & cmd.exe /d /c "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ""$top\run.ps1"" >""$top\out.txt"" 2>&1"
      $failed = $LASTEXITCODE -ne 0; $text = [IO.File]::ReadAllText("$top\out.txt", [Text.Encoding]::Default)
      $flat = $text -replace '\s+', ' '
      if ($flat -notlike "*$want*") { throw "$name : $text" }
      if ($failed -ne ($want -cnotlike '*PROOF_READY*')) { throw "$name status: $text" }
    }
    if (-not $failed) { foreach ($line in "PLAN=$home5\plan.json", "PROOF=$home5\proof.json", "OUTPUT=$home5\plan-signatures.json") { if (($text -split "`r?`n") -cnotcontains $line) { throw "$name lacks $line : $text" } } }
    if ($failed) { $now = @(Get-ChildItem $home5 -Force | Get-FileHash | ForEach-Object { $_.Path + $_.Hash }); if (Compare-Object $before $now) { throw "$name changed files" } }
    if (Compare-Object $loads @(Get-ChildItem $down -Force -File | Get-FileHash | ForEach-Object { $_.Path + $_.Hash })) { throw "$name changed downloads" }
    if ($after) { . $after }
    $script:count++; "PASS $name"
  } finally { $env:USERPROFILE = $real; Remove-Item -LiteralPath $top -Recurse -Force }
}
function Copy-Made($name, $to) { [IO.File]::Copy("$top\made\$name", $to) }
$sign = { & $Python -B "$here\sign321.py" $Repo; if ($LASTEXITCODE) { throw 'transfer' } }
Invoke-Case 'ok' 'PROOF_READY node5' { Copy-Made good "$down\proof.json" } $sign
Invoke-Case 'again' 'PROOF_READY node5' { Copy-Made good "$down\proof.json" } $sign
Invoke-Case 'numbered-among-others' 'PROOF_READY node5' { Copy-Made other "$down\proof.json"; Copy-Made expired "$down\proof (1).json"; Copy-Made good "$down\proof (2).json"; Copy-Made good "$down\proof(3).json" } $sign
Invoke-Case 'already-placed' 'PROOF_READY node5' { Copy-Made good "$home5\proof.json" } $sign
Invoke-Case 'cut-off-part' 'PROOF_READY node5' { Copy-Made good "$down\proof.json"; [IO.File]::WriteAllBytes("$trust\handover\.proof.json.aaaaaaaaaaaa.part", [IO.File]::ReadAllBytes("$top\made\good")[0..99]) } { . $sign; if ((Get-Item -Force "$trust\handover\.proof.json.aaaaaaaaaaaa.part").Length -ne 100 -or @(Get-ChildItem -Force "$trust\handover").Count -ne 2) { throw 'part' } }
Invoke-Case 'not-the-full-plan' 'STOP plan.json is not the full' { Copy-Made good "$down\proof.json"; [IO.File]::Copy("$top\made\temporary", "$home5\plan.json", $true); $pin = (Get-FileHash "$home5\plan.json").Hash.ToLowerInvariant() }
Invoke-Case 'different-there' 'STOP two different proofs' { Copy-Made good "$down\proof.json"; Copy-Made second "$home5\proof.json" }
Invoke-Case 'junk-there' 'STOP proof.json is already there but' { Copy-Made good "$down\proof.json"; Copy-Made other "$home5\proof.json" }
Invoke-Case 'two-fit' 'STOP two different proofs' { Copy-Made good "$down\proof.json"; Copy-Made second "$down\proof (1).json" }
Invoke-Case 'other-plan' 'skipped: belongs to another plan' { Copy-Made other "$down\proof.json" }
Invoke-Case 'expired' 'skipped: expired' { Copy-Made expired "$down\proof.json" }
Invoke-Case 'early' 'skipped: used later than the clock' { Copy-Made early "$down\proof.json" }
Invoke-Case 'forged' 'skipped: receipt or product signature' { Copy-Made forged "$down\proof.json" }
Invoke-Case 'reformatted' 'skipped: noncanonical evidence' { Copy-Made spaced "$down\proof.json" }
Invoke-Case 'big' 'skipped: larger than the product reads' { Copy-Made big "$down\proof.json" }
Invoke-Case 'none' 'STOP no download fits' { }
Invoke-Case 'wrong-plan-hash' 'STOP plan.json differs' { Copy-Made good "$down\proof.json" } $null ('ab' * 32)
Invoke-Case 'open-folder' 'STOP ValueError' { Copy-Made good "$down\proof.json"; & icacls.exe $home5 /grant '*S-1-5-32-545:(OI)(CI)M' | Out-Null }
Invoke-Case 'already-signed' 'ALREADY_SIGNED do not sign again PROOF_READY node5' { Copy-Made good "$home5\proof.json"; Copy-Made signed "$home5\plan-signatures.json" }
# Succession: the folder of the first plan was kept elsewhere, NB-285 brought the new plan, the old download is still there.
Invoke-Case 'succession' 'PROOF_READY node5' { New-Item -ItemType Directory "$top\kept" | Out-Null; Copy-Made beforeplan "$top\kept\plan.json"; Copy-Made before "$top\kept\proof.json"; Copy-Made before "$down\proof.json"; Copy-Made good "$down\proof (1).json" } $sign
Invoke-Case 'succession-old-proof-left' 'STOP proof.json is already there but belongs to another plan' { Copy-Made before "$home5\proof.json"; Copy-Made good "$down\proof (1).json" }
Invoke-Case 'succession-old-signatures-left' 'STOP plan-signatures.json is already there but does not fit' { Copy-Made beforesigned "$home5\plan-signatures.json"; Copy-Made good "$down\proof.json" }
$known = (New-Object -ComObject Shell.Application).NameSpace('shell:Downloads').Self.Path
if (-not (Test-Path -LiteralPath $known -PathType Container)) { throw 'known folder' }
if (Get-ChildItem $Repo -Recurse -Directory -Filter __pycache__ -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match 'tools|founding' } | Select-Object -First 1) { throw 'pycache' }
"NB321_PASS $Part/$Of $script:count"
