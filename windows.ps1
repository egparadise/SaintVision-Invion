$ErrorActionPreference = 'Stop'
$dest = Join-Path $env:USERPROFILE SaintVisionIssuance
if ((Get-FileHash -LiteralPath .\SHA256SUMS).Hash -ne 'b788c5a72a764a2b3c8a598eb64a3087dc54e86064277c3830923579d1e27002') { throw 'STOP manifest' }
foreach ($line in Get-Content -LiteralPath .\SHA256SUMS) {
  $hash,$name = $line -split '  '
  $src = (Resolve-Path -LiteralPath $name).Path
  $out = Join-Path $dest $name
  if ((Get-FileHash -LiteralPath $src).Hash -ne $hash) { throw 'STOP source' }
  [IO.File]::Copy($src,$out,$false)
  if ((Get-FileHash -LiteralPath $out).Hash -ne $hash) { throw 'STOP destination' }
  Write-Host "OK $name"
}
