& {
$ErrorActionPreference='Stop'
$Step='preflight'
$Server='<PC3 IPv4>'
$Local='<PC5 IPv4>'
$Port=[int]'<PC5 외부 포트>'
if ($Port -lt 1) {throw '포트 오류'}
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw '소유자 계정의 관리자 창이 필요합니다' }
foreach ($V in $Server,$Local) {
  $Ip=[ipaddress]$V
  if ($Ip.AddressFamily -ne 'InterNetwork' -or $Ip.ToString() -cne $V -or $Ip.GetAddressBytes()[0] -in 0,127 -or $Ip.GetAddressBytes()[0] -ge 224) { throw '주소 오류' }
}
if ($Server -eq $Local -or $Port -gt 65535) { throw '주소나 포트 오류' }
if ($Step -ne 'remove') {
  $Addr=@(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Local -AddressState Preferred)
  if ($Addr.Count -ne 1) { throw 'PC5 주소 확인 실패' }
  $SiteProfile=@(Get-NetConnectionProfile -InterfaceIndex $Addr[0].InterfaceIndex)
  if ($SiteProfile.Count -ne 1 -or $SiteProfile[0].NetworkCategory -ne 'Public') { throw '공용 네트워크인지 확인하세요. 바꾸지 않습니다' }
  $Policy=Get-NetFirewallProfile -PolicyStore ActiveStore -Name Public
  if ($Policy.Enabled -ne 'True' -or $Policy.DefaultInboundAction -ne 'Block' -or $Policy.AllowLocalFirewallRules -eq 'False' -or $Policy.AllowInboundRules -eq 'False') { throw '공용 방화벽 정책을 확인하세요' }
}
function TestOtherRules {
  $Count=0
  foreach ($R in @(Get-NetFirewallRule -PolicyStore ActiveStore -Direction Inbound -Enabled True)) {
    if ($Step -ne 'preflight' -and $R.Name -eq "$Name-Allow") { continue }
    if ($R.Action -eq 'Block') {
      if ($Step -in 'show','preflight') { Write-Host "BLOCK $($R.Name) $($R.DisplayName) $($R.Profile)" }
      continue
    }
    if ($R.Action -ne 'Allow' -or [string]$R.Profile -notmatch 'Any|Public') { continue }
    $P=$R | Get-NetFirewallPortFilter
    if ([string]$P.Protocol -notin 'TCP','6','Any','256') { continue }
    $A=$R | Get-NetFirewallAddressFilter
    if (($A.RemoteAddress -join ',') -eq $Server) { continue }
    $Filter=$R | Get-NetFirewallApplicationFilter
    $Program=[string]$Filter.Program
    $Package=[string]$Filter.Package
    if ($Program -eq 'Any' -and $R.PolicyStoreSourceType -eq 'Local' -and $R.Owner) {
      $Raw=(Get-Item -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules').GetValue($R.Name)
      $Parts=@($Raw -split '\|')
      $Families=@($Parts -match '^PFN=')
      $Owners=@($Parts -match '^LUOwn=')
      if ($Families.Count -eq 1 -and $Families[0] -cmatch '^PFN=([A-Za-z0-9.-]{3,50}_[a-z0-9]{13})$' -and $Owners.Count -eq 1 -and $Owners[0] -ceq "LUOwn=$($R.Owner)" -and $Parts -contains 'Active=TRUE' -and $Parts -contains 'Dir=In' -and $Parts -contains 'Action=Allow' -and ($Parts -contains 'Profile=Public' -or !($Parts -match '^Profile='))) {
        $Family=$Families[0].Substring(4)
        if ($Family -notmatch 'docker|wsl|vpnkit') {
          Write-Host "PACKAGED_ONLY $Family"
          continue
        }
      }
    }
    $Service=[string](($R | Get-NetFirewallServiceFilter).Service)
    $Hit=$false
    foreach ($Value in @($P.LocalPort)) {
      if ($Value -eq 'Any') {
        if (($Program -eq 'Any' -and $Service -eq 'Any') -or $Program -match 'docker|wsl|vpnkit|svchost\.exe$' -and $Service -eq 'Any' -or $Service -match 'docker|wsl|vpnkit') { $Hit=$true }
      } elseif ($Value -match '^([0-9]+)-([0-9]+)$') {
        if ($Port -ge [int]$Matches[1] -and $Port -le [int]$Matches[2]) { $Hit=$true }
      } elseif ([string]$Value -eq [string]$Port) { $Hit=$true }
    }
    if ($Hit) {
      Write-Host "OTHER_ALLOW $($R.Name) $($R.DisplayName) $Program $Package $Service $($P.LocalPort) $($A.LocalAddress) $($A.RemoteAddress)"
      $Count++
    }
  }
  if ($Count) { throw '더 넓은 허용 규칙을 확인하세요. 기존 규칙은 바꾸지 않습니다' }
}
Write-Host "LogBlocked=$($Policy.LogBlocked)"
TestOtherRules
'PC5_RULES_READ_OK'
}
