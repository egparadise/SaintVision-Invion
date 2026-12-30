$ErrorActionPreference='Stop'
$base=Join-Path $env:ProgramFiles 'SaintVisionIdP'
switch -CaseSensitive ($env:SSH_ORIGINAL_COMMAND) {
    'pulse' {
        $cfg=Get-Content -Raw -LiteralPath "$base\minimum.json"|ConvertFrom-Json
        [Console]::WriteLine([IO.File]::ReadAllText($cfg.pulse))
    }
    'fence' {
        & "$base\target-fence.ps1" -Config "$base\target-fence.json"
        exit $LASTEXITCODE
    }
    default {exit 2}
}
