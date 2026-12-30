param([Parameter(Mandatory)][ValidateSet('Before','After')][string]$Phase,[Parameter(Mandatory)][string]$Evidence)
$ErrorActionPreference='Stop'
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().Ticks.ToString()
$machine=(Get-ItemProperty HKLM:\SOFTWARE\Microsoft\Cryptography).MachineGuid
foreach($name in 'SaintVisionIdP','SaintVisionIdPGateway'){
    $s=Get-CimInstance Win32_Service -Filter "Name='$name'"
    if(!$s -or $s.State -ne 'Stopped' -or $s.StartMode -ne 'Disabled' -or $s.ProcessId -ne 0){throw 'Target service fence not persistent'}
}
$block=Get-NetFirewallRule -PolicyStore ActiveStore -Name 'SaintVisionIdP-Isolation'
$allow=Get-NetFirewallRule -PolicyStore ActiveStore -Name 'SaintVisionIdP-LAN443'
if($block.Enabled -ne 'True' -or $block.Action -ne 'Block' -or $allow.Enabled -ne 'False'){throw 'Ingress fence unknown'}
if(@(Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 443,9443).Count){throw 'Target still listening'}
if($Phase -eq 'Before'){
    $bytes=[Text.Encoding]::UTF8.GetBytes((@{machine=$machine;boot=$boot} | ConvertTo-Json -Compress))
    $f=[IO.File]::Open($Evidence,'CreateNew','Write','None')
    try{$f.Write($bytes,0,$bytes.Length);$f.Flush($true)}finally{$f.Dispose()}
    'TARGET_FENCED_BEFORE_REBOOT'
}else{
    $before=Get-Content -LiteralPath $Evidence -Raw | ConvertFrom-Json
    if($before.machine -ne $machine -or $before.boot -eq $boot){throw 'No matching subsequent host boot'}
    'TARGET_FENCED_AFTER_DISTINCT_WINDOWS_BOOT'
}

