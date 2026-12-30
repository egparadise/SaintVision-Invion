$ErrorActionPreference='Stop'
if($env:GITHUB_ACTIONS -ne 'true'){throw 'Disposable runner required'}
$local='127.0.0.2'
$lan='10.44.0.0/24'
$outside=@('0.0.0.0-10.43.255.255','10.44.1.0-255.255.255.255')
$exe="$env:SystemRoot\System32\notepad.exe"
$boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
foreach($x in @(@('Isolation','Block',443),@('LAN443','Allow',443),@('Outside443','Block',443),@('Backend9443','Block',9443))){
    $opt=@{Name=('SaintVisionIdP-'+$x[0]);DisplayName=('Fixture '+$x[0]);Direction='Inbound';Action=$x[1];LocalPort=$x[2];Protocol='TCP';LocalAddress=$local;Profile='Any'}
    if($x[0] -eq 'Outside443'){$opt.RemoteAddress=$outside}
    if($x[0] -eq 'LAN443'){$opt.RemoteAddress=$lan;$opt.Program=$exe;$opt.Enabled='False'}
    New-NetFirewallRule @opt|Out-Null
}
$cfg=@{LocalAddress=$local;Lan=$lan;Outside=$outside;GatewayExe=$exe;BeforeBootUtc=$boot.AddSeconds(-1)}
.\firewall-readonly.ps1 -Mode Fenced @cfg
Enable-NetFirewallRule -Name SaintVisionIdP-LAN443
Disable-NetFirewallRule -Name SaintVisionIdP-Isolation
.\firewall-readonly.ps1 -Mode Published @cfg
Disable-NetFirewallRule -Name SaintVisionIdP-Backend9443
$refused=$false
try{.\firewall-readonly.ps1 -Mode Published @cfg}catch{$refused=$true}
if(!$refused){throw 'Disabled backend block accepted'}
'ACTIVESTORE_PUBLISHED_FENCED_AND_MISSING_BLOCK_REFUSAL_PASS'

