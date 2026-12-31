foreach ($name in 'owner-alert','normal-probe','recovery-probe') {
    Copy-Item -ErrorAction Stop -LiteralPath $Package\field-hook.ps1 -Destination (Join-Path $ReviewDir ($name+'.ps1'))
}
