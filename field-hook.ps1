# Install copies with the documented filenames next to field-actions.py and field-actions.json.
$ErrorActionPreference='Stop'
$mode=@{'owner-alert'='owner-alert';'recovery-probe'='recovery';'normal-probe'='normal';'target-publication'='target'}[[IO.Path]::GetFileNameWithoutExtension($MyInvocation.MyCommand.Path)]
if(!$mode){throw 'Unknown installed hook filename'}
$setup=Get-Content -Raw (Join-Path $PSScriptRoot 'field-runtime.json')|ConvertFrom-Json
foreach($item in @(@($setup.python,$setup.python_sha),@("$PSScriptRoot\field-actions.py",$setup.actions_sha),@("$PSScriptRoot\field-actions.json",$setup.config_sha))){
 if((Get-FileHash -LiteralPath $item[0]).Hash -ne $item[1]){throw 'Field runner configuration differs'}
}
& $setup.python -I -B "$PSScriptRoot\field-actions.py" "$PSScriptRoot\field-actions.json" $mode @args
exit $LASTEXITCODE
