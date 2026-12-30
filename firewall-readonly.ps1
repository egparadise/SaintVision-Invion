param([ValidateSet('Published','Fenced')][string]$Mode='Published',
 [Parameter(Mandatory)][string]$LocalAddress,[Parameter(Mandatory)][string]$Lan,
 [Parameter(Mandatory)][string[]]$Outside,[Parameter(Mandatory)][string]$GatewayExe,
 [Parameter(Mandatory)][datetimeoffset]$BeforeBootUtc)
$ErrorActionPreference='Stop'
function Same($actual,$expected){
    $a=@($actual|ForEach-Object {([string]$_).ToLowerInvariant()}|Sort-Object)
    $b=@($expected|ForEach-Object {([string]$_).ToLowerInvariant()}|Sort-Object)
    return ($a.Count -eq $b.Count -and ($a -join '|') -ceq ($b -join '|'))
}
function Require($ok,$field){if(!$ok){throw "FIREWALL_UNVERIFIED $field"}}
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
Require ($boot -gt $BeforeBootUtc.UtcDateTime -and $boot -le [datetime]::UtcNow) 'new boot'
$profiles=@(Get-NetFirewallProfile -PolicyStore ActiveStore)
Require ($profiles.Count -eq 3 -and !@($profiles|Where-Object Enabled -ne 'True').Count) 'active profiles'
$published=$Mode -eq 'Published'
$specs=@(
 @{name='SaintVisionIdP-Isolation';enabled=!$published;action='Block';port='443';remote=@('Any');program='Any'},
 @{name='SaintVisionIdP-LAN443';enabled=$published;action='Allow';port='443';remote=@($Lan);program=$GatewayExe},
 @{name='SaintVisionIdP-Outside443';enabled=$true;action='Block';port='443';remote=$Outside;program='Any'},
 @{name='SaintVisionIdP-Backend9443';enabled=$true;action='Block';port='9443';remote=@('Any');program='Any'}
)
foreach($s in $specs){
    $r=@(Get-NetFirewallRule -PolicyStore ActiveStore -Name $s.name)
    Require ($r.Count -eq 1 -and $r[0].Direction -eq 'Inbound' -and $r[0].Action -eq $s.action -and $r[0].Profile -eq 'Any' -and $r[0].Enabled.ToString() -eq $s.enabled.ToString()) $s.name
    $p=@($r|Get-NetFirewallPortFilter)
    $a=@($r|Get-NetFirewallAddressFilter)
    $app=@($r|Get-NetFirewallApplicationFilter)
    Require ($p.Count -eq 1 -and $p[0].Protocol -in 'TCP','6' -and (Same $p[0].LocalPort $s.port) -and (Same $p[0].RemotePort 'Any')) "$($s.name) port"
    Require ($a.Count -eq 1 -and (Same $a[0].LocalAddress $LocalAddress) -and (Same $a[0].RemoteAddress $s.remote)) "$($s.name) address"
    Require ($app.Count -eq 1 -and (Same $app[0].Program $s.program)) "$($s.name) executable"
}
"PC5_ACTIVE_FIREWALL_VERIFIED mode=$Mode bootUTC=$($boot.ToString('o'))"

