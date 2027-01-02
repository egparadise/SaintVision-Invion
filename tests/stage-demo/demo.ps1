# Synthetic reader only. Run in a dedicated Windows PowerShell 5.1 console.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$step = 'DEMO'
$root = $PSScriptRoot
$journal = Join-Path $root '.windows-progress'
function Read-Pinned([string]$Name, [string]$Expected) {
    $path = Join-Path $root $Name
    if ((Get-Item -LiteralPath $path).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'file' }
    $bytes = [IO.File]::ReadAllBytes($path)
    $hash = [Security.Cryptography.SHA256]::Create()
    try { $got = [BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-','').ToLowerInvariant() }
    finally { $hash.Dispose() }
    if ($got -cne $Expected) { throw 'pin' }
    return [Text.UTF8Encoding]::new($false,$true).GetString($bytes)
}
try {
    if (Test-Path -LiteralPath $journal) {
        foreach ($step in 'one','two') {
            if (-not (Test-Path -LiteralPath (Join-Path $journal "$step.ok") -PathType Leaf)) { throw 'not confirmed' }
            Write-Host "DONE $step"
        }
        Write-Host 'ALREADY CHECKED; no replay'
        exit 0
    }
    New-Item -ItemType Directory -Path $journal | Out-Null
    $step='card'
    $card=Read-Pinned 'card.txt' '93f2355bdeb951bb9c2b7600ff2b82bcd56ddd8b21df9c167f9163fb1218ca65'
    if ($card -cne "PC3`n") { throw 'card' }
    $slot=$card.Substring(0,3)
    Write-Host "DEMO ONLY slot=$slot"
    foreach ($step in 'one','two') {
        if ($step -ceq 'one') {
            $pin='b79131355512e49ec4c0f72494d9c7dd86a3536a18c40d20e8d2371d422056a2'
            $expected='READY PC3'
        } else {
            $pin='a61fc28c0bf36835be4e896ec9853767b4c6b181ece4c240d0bddc88d7a9a0fa'
            $expected='CHECKED PC3'
        }
        $body=Read-Pinned "$step.ps1" $pin
        $block=[ScriptBlock]::Create($body)
        New-Item -ItemType File -Path (Join-Path $journal "$step.started") | Out-Null
        $global:LASTEXITCODE=0
        $returned=$false
        try {
            $lines=@(. $block *>&1)
            $ok=$?
            $returned=$true
        } finally {
            if (-not $returned) { [Console]::Error.WriteLine("STOP $step; incomplete"); exit 2 }
        }
        if (-not $ok -or $LASTEXITCODE -ne 0 -or $lines.Count -ne 1 -or
            $lines[0] -isnot [string] -or -not [string]::Equals($lines[0],$expected,[StringComparison]::Ordinal)) { throw 'result' }
        New-Item -ItemType File -Path (Join-Path $journal "$step.ok") | Out-Null
        Write-Host $expected
    }
    Write-Host 'DEMO END; manual comparison required; no authorization'
} catch { [Console]::Error.WriteLine("STOP $step; inspect only"); exit 2 }
