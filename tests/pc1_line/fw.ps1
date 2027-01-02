& {
$ErrorActionPreference='Stop'
$Step='<show, add, check, remove 중 하나>'
$Pin='<NB-151c와 같은 창설 원문 SHA256 64자>'
if ($Step -cnotin 'show','add','check','remove' -or $Pin -cnotmatch '^[0-9a-f]{64}$') { throw '입력 칸을 확인하세요' }
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw '소유자 계정의 관리자 창이 필요합니다' }
$File=Join-Path $env:USERPROFILE 'SaintVisionIssuance\node5\founding.json'
$Bytes=[IO.File]::ReadAllBytes($File)
if ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($Bytes)).Replace('-','').ToLowerInvariant() -cne $Pin) { throw '창설 원문 불일치' }
$Doc=[Text.Encoding]::UTF8.GetString($Bytes) | ConvertFrom-Json
$Server=$Doc.serverIP
$Row=$Doc.members.node5
if ($Row.id -cnotmatch '^nod_[0-9A-HJKMNP-TV-Z]{26}$' -or $Row.endpoint -cnotmatch '^https://([0-9.]+):([1-9][0-9]{0,4})$') { throw 'node5 이름 또는 주소 오류' }
$Local=$Matches[1]
$Port=[int]$Matches[2]
foreach ($V in $Server,$Local) {
  $Ip=[ipaddress]$V
  if ($Ip.AddressFamily -ne 'InterNetwork' -or $Ip.ToString() -cne $V -or $Ip.GetAddressBytes()[0] -in 0,127 -or $Ip.GetAddressBytes()[0] -ge 224) { throw '주소 오류' }
}
if ($Server -eq $Local -or $Port -gt 65535) { throw '주소나 포트 오류' }
$Name='SV-node5-'+$Pin
$Tag="SaintVision node5 $Local TCP $Port PC3 $Server"
$Docker=Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
$Raw=@(& $Docker '--host=npipe:////./pipe/dockerDesktopLinuxEngine' container inspect ('saintvision-'+$Row.id.ToLowerInvariant()))
if ($LASTEXITCODE -ne 0) { throw 'NB-151c 컨테이너를 확인하세요' }
$Box=@(($Raw -join [Environment]::NewLine) | ConvertFrom-Json)
$Bind=$Box[0].HostConfig.PortBindings
if ($Box.Count -ne 1 -or ($Bind.PSObject.Properties.Name -join ',') -cne '8443/tcp' -or @($Bind.'8443/tcp').Count -ne 1 -or $Bind.'8443/tcp'[0].HostIp -cne $Local -or $Bind.'8443/tcp'[0].HostPort -cne [string]$Port) { throw '게시 주소나 포트가 다릅니다' }
if ($Step -in 'add','remove' -and $Box[0].State.Status -notin 'created','exited') { throw '노드를 켜기 전이나 정지한 뒤에만 변경합니다' }
if ($Step -ne 'remove') {
  $Addr=@(Get-NetIPAddress -AddressFamily IPv4 -IPAddress $Local -AddressState Preferred)
  if ($Addr.Count -ne 1) { throw 'PC5 주소 확인 실패' }
  $SiteProfile=@(Get-NetConnectionProfile -InterfaceIndex $Addr[0].InterfaceIndex)
  if ($SiteProfile.Count -ne 1 -or $SiteProfile[0].NetworkCategory -ne 'Public') { throw '공용 네트워크인지 확인하세요. 바꾸지 않습니다' }
  $Policy=Get-NetFirewallProfile -PolicyStore ActiveStore -Name Public
  if ($Policy.Enabled -ne 'True' -or $Policy.DefaultInboundAction -ne 'Block' -or $Policy.AllowLocalFirewallRules -eq 'False' -or $Policy.AllowInboundRules -eq 'False') { throw '공용 방화벽 정책을 확인하세요' }
}
$Spec=[ordered]@{Allow=@($Server)}
function ReadSiteRules([string]$Store) {
  $Found=@(Get-NetFirewallRule -PolicyStore $Store -All | Where-Object { $_.Name -like "$Name-*" })
  if (!$Found.Count) { return }
  foreach ($Item in $Found) {
    $Act=[string]$Item.Action
    $P=$Item | Get-NetFirewallPortFilter
    $A=$Item | Get-NetFirewallAddressFilter
    $App=$Item | Get-NetFirewallApplicationFilter
    $Svc=$Item | Get-NetFirewallServiceFilter
    $Iface=$Item | Get-NetFirewallInterfaceFilter
    $Kind=$Item | Get-NetFirewallInterfaceTypeFilter
    if ($App.Package -notin $null,'','Any' -or $App.Program -ne 'Any' -or $Svc.Service -ne 'Any' -or ($Iface.InterfaceAlias -join ',') -ne 'Any' -or ($Kind.InterfaceType -join ',') -ne 'Any') { throw '프로그램이나 인터페이스 조건이 바뀌었습니다' }
    if (!$Spec.Contains($Act) -or $Item.Name -cne "$Name-$Act" -or $Item.DisplayName -cne "$Name-$Act" -or $Item.Description -cne $Tag -or $Item.Direction -ne 'Inbound' -or $Item.Enabled -ne 'True' -or $Item.Profile -ne 'Public' -or $Item.EdgeTraversalPolicy -ne 'Block' -or $P.Protocol -ne 'TCP' -or ($P.LocalPort -join ',') -ne [string]$Port -or ($P.RemotePort -join ',') -ne 'Any' -or ($A.LocalAddress -join ',') -ne $Local -or (($A.RemoteAddress | Sort-Object) -join ',') -ne (($Spec[$Act] | Sort-Object) -join ',')) { throw '같은 이름의 다른 규칙입니다. 지우거나 바꾸지 않습니다' }
    if ($Store -eq 'ActiveStore' -and ($Item.PolicyStoreSourceType -ne 'Local' -or $Item.PrimaryStatus -ne 'OK')) { throw '유효한 로컬 규칙인지 확인하세요' }
  }
  if (@($Found.Name | Sort-Object -Unique).Count -ne $Found.Count) { throw '규칙 중복' }
  $Found
}
$Have=@(ReadSiteRules PersistentStore)
$Active=@(ReadSiteRules ActiveStore)
"$Tag / $Step / $($Box[0].State.Status)"
function TestOtherRules {
  $Count=0
  foreach ($R in @(Get-NetFirewallRule -PolicyStore ActiveStore -Direction Inbound -Enabled True)) {
    if ($R.Name -eq "$Name-Allow") { continue }
    if ($R.Action -eq 'Block') {
      if ($Step -eq 'show') { Write-Host "BLOCK $($R.Name) $($R.DisplayName) $($R.Profile)" }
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
    $BuiltIn=$false
    foreach ($Family in 'Microsoft.Win32WebViewHost_cw5n1h2txyewy','MicrosoftWindows.Client.CBS_cw5n1h2txyewy','MicrosoftWindows.Client.OOBE_cw5n1h2txyewy') {
      if ($R.Name -cne "$Family-In-Allow-ServerCapability" -or $Program -ne 'Any') { continue }
      $Digest=[Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::Unicode.GetBytes($Family.ToLowerInvariant()))
      $Sid='S-1-15-2-'+((0..6 | ForEach-Object { [BitConverter]::ToUInt32($Digest,4*$_) }) -join '-')
      if ($Package -ceq $Sid) { $BuiltIn=$true; continue }
      if ($R.PolicyStoreSourceType -ne 'Local' -or !$R.Owner) { continue }
      $Raw=(Get-Item -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules').GetValue($R.Name)
      $Parts=@($Raw -split '\|')
      $Families=@($Parts -match '^PFN=')
      $Owners=@($Parts -match '^LUOwn=')
      if ($Families.Count -eq 1 -and $Families[0] -ceq "PFN=$Family" -and $Owners.Count -eq 1 -and $Owners[0] -ceq "LUOwn=$($R.Owner)" -and $Parts -contains 'Active=TRUE' -and $Parts -contains 'Dir=In' -and $Parts -contains 'Action=Allow' -and $Parts -contains 'Profile=Public') {
        Write-Host "PACKAGED_ONLY $Family"
        $BuiltIn=$true
      }
    }
    if ($BuiltIn) { continue }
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
if ($Step -eq 'show') { Write-Host "LogBlocked=$($Policy.LogBlocked)" }
if ($Step -ne 'remove') { TestOtherRules }
if ($Step -eq 'show') {
  $Have | Format-Table Name,Action,Profile
  'NODE5_FW_SHOWN'
  return
}
if ($Step -eq 'add') {
  if ((($Have.Name | Sort-Object) -join ',') -ne (($Active.Name | Sort-Object) -join ',')) { throw '저장 규칙과 적용 규칙이 다릅니다' }
  if ($Have.Count -lt 1 -and (Read-Host '이 노드 포트에서 PC3만 허용하려면 ADD') -cne 'ADD') { throw '취소했습니다' }
  foreach ($Act in @('Allow')) {
    if ("$Name-$Act" -notin $Have.Name) {
      New-NetFirewallRule -PolicyStore PersistentStore -Name "$Name-$Act" -DisplayName "$Name-$Act" -Description $Tag -Profile Public -Enabled True -Direction Inbound -Action $Act -Protocol TCP -LocalPort $Port -LocalAddress $Local -RemoteAddress $Spec[$Act] -EdgeTraversalPolicy Block | Out-Null
    }
    if ("$Name-$Act" -notin @(ReadSiteRules ActiveStore).Name) { throw '적용이 확인되지 않았습니다. 노드를 켜지 마세요' }
  }
}
if ($Step -eq 'remove') {
  if ($Have.Count -gt 0 -and (Read-Host '이 창설의 허용 규칙만 지우려면 REMOVE') -cne 'REMOVE') { throw '취소했습니다' }
  foreach ($Act in @('Allow')) {
    foreach ($Item in @(ReadSiteRules PersistentStore)) {
      if ($Item.Name -ceq "$Name-$Act") { $Item | Remove-NetFirewallRule -Confirm:$false }
    }
    if ("$Name-$Act" -in @(ReadSiteRules ActiveStore).Name) { throw '제거 확인 실패' }
  }
  if (@(ReadSiteRules PersistentStore).Count -or @(ReadSiteRules ActiveStore).Count) { throw '규칙이 남아 있습니다' }
  'NODE5_FW_REMOVED'
  return
}
if (@(ReadSiteRules PersistentStore).Count -ne 1 -or @(ReadSiteRules ActiveStore).Count -ne 1) { throw '허용 규칙이 확인되지 않았습니다' }
TestOtherRules
"ACTIVE node5 $Local TCP $Port FROM $Server"
'NODE5_FW_CHECKED'
}