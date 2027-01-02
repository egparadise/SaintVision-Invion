& {
$ErrorActionPreference='Stop'
$Action='<inspect, disable, restore>'
$Id='<OTHER_ALLOW의 Name 하나>'
$Pin='<inspect 때 none, 나머지는 그때 적은 RULE_PIN>'
if ($Action -cnotin 'inspect','disable','restore' -or !$Id -or $Id -like 'SV-node5-*') {throw '입력 오류'}
$Server='<PC3 IPv4>'
$Port=[int]'<PC5 외부 포트>'
$Step='preflight'
if (([ipaddress]$Server).ToString() -cne $Server -or $Port -notin (1..65535)) {throw '주소와 포트 확인'}
function IsWide {
  $Count=0
  foreach ($R in @(Get-NetFirewallRule -PolicyStore ActiveStore -Direction Inbound -Enabled True)) {
    if ($R.Name -cne $Id) { continue }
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
  if ($Count -ne 1) {throw 'OTHER_ALLOW 대상 아님'}
}
function GetOne {
  $rows=@(Get-NetFirewallRule -PolicyStore PersistentStore -All | Where-Object {$_.Name -ceq $Id})
  if ($rows.Count -ne 1 -or $rows[0].Direction -ne 'Inbound' -or $rows[0].Action -ne 'Allow' -or [string]$rows[0].Profile -notmatch 'Any|Public') { throw '로컬 공용 수신 허용 규칙 한 개가 아닙니다' }
  $rows[0]
}
function Fingerprint {
  $raw=(Get-Item -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules').GetValue($Id)
  if (!$raw -or @($raw -split '\|' -match '^Active=').Count -ne 1) {throw '원래 규칙을 읽지 못함'}
  $bytes=[Text.Encoding]::UTF8.GetBytes("$Server|$Port|$Id"+"`n"+($raw -creplace '\|Active=(TRUE|FALSE)\|','|Active=*|'))
  [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-','').ToLowerInvariant()
}
$r=GetOne
$h=Fingerprint
$r | Format-List Name,DisplayName,Enabled,Direction,Action,Profile
$r | Get-NetFirewallApplicationFilter | Format-List Program,Package
$r | Get-NetFirewallPortFilter | Format-List Protocol,LocalPort,RemotePort
$r | Get-NetFirewallAddressFilter | Format-List LocalAddress,RemoteAddress
function SameState($enabled) {
  $a=@(Get-NetFirewallRule -PolicyStore ActiveStore -All | Where-Object {$_.Name -ceq $Id})
  if ($a.Count -ne 1 -or $a[0].PolicyStoreSourceType -ne 'Local' -or [string]$a[0].Enabled -ne $enabled -or [string](GetOne).Enabled -ne $enabled -or (Fingerprint) -cne $h) { throw '두 저장소의 동일한 로컬 규칙을 확인하세요' }
}
$record=Join-Path $env:LOCALAPPDATA "SV-disabled-$h.txt"
$proof="NB-376|$h|True|OTHER_ALLOW|$Id"
if ($Action -eq 'inspect') {
  SameState True
  IsWide
  "RULE_PIN=$h"
  return
}
if ($Pin -cne $h) {throw '기록과 다른 규칙'}
$wanted=if ($Action -eq 'disable') {'False'} else {'True'}
SameState ([string]$r.Enabled)
if (Test-Path -LiteralPath $record) {
  if ((Get-Item -LiteralPath $record -Force).Attributes -band [IO.FileAttributes]::ReparsePoint -or [IO.File]::ReadAllText($record) -cne $proof) { throw '다른 중지 기록' }
} elseif ($Action -eq 'restore' -or [string]$r.Enabled -ne 'True') { throw '이번 중지 기록이 없음' }
if ([string]$r.Enabled -ne $wanted) {
  if ($Action -eq 'disable') { IsWide }
  if ($Action -eq 'disable' -and (Read-Host '다른 컨테이너의 외부 접속에 영향이 없다고 확인했으면 SAFE') -cne 'SAFE') {throw '중단'}
  if ((Read-Host '기록한 이름과 범위, 영향을 확인했다면 작업명 입력') -cne $Action) {throw '중단'}
  if ((Fingerprint) -cne $Pin) {throw '규칙이 달라짐'}
  SameState ([string]$r.Enabled)
  if ($Action -eq 'disable' -and !(Test-Path -LiteralPath $record)) {
    $tmp=$record+'.'+[guid]::NewGuid().ToString('N')
    $stream=[IO.File]::Open($tmp,'CreateNew','Write','None')
    try {
      $bytes=[Text.Encoding]::UTF8.GetBytes($proof)
      $stream.Write($bytes,0,$bytes.Length)
      $stream.Flush($true)
    } finally { $stream.Dispose() }
    [IO.File]::Move($tmp,$record)
  }
  $r | Set-NetFirewallRule -Enabled $wanted
}
$active=@(Get-NetFirewallRule -PolicyStore ActiveStore -All | Where-Object {$_.Name -ceq $Id})
if ((Fingerprint) -cne $Pin -or [string](GetOne).Enabled -ne $wanted -or $active.Count -ne 1 -or [string]$active[0].Enabled -ne $wanted -or $active[0].PolicyStoreSourceType -ne 'Local') {throw '적용 확인 실패. 원래 기록을 보존하고 알리세요'}
if ($Action -eq 'restore') { [IO.File]::Move($record,$record+'.restored.'+[guid]::NewGuid().ToString('N')) }
"RULE_ENABLED=$wanted"
}
