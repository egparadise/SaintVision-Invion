param($Phase,$Token,$Expected)
$ErrorActionPreference='Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REF_NAME -ne 'ci/codex/pc5-ps51-chain' -or $env:RUNNER_OS -ne 'Windows') {throw 'hosted test only'}
$script:port='56417'
$script:srv='192.0.2.21'
$script:addr='192.0.2.52'
$script:consent='ADD'
$node='nod_'+[guid]::NewGuid().ToString('N').Substring(0,26).ToUpperInvariant().Replace('I','A')
function FakeDocker { $global:LASTEXITCODE=0; @{State=@{Status='created'};HostConfig=@{PortBindings=@{'8443/tcp'=@(@{HostIp=$script:addr;HostPort=$script:port})}}}|ConvertTo-Json -Depth 8 }


foreach($r0 in @(Get-NetFirewallRule -PolicyStore ActiveStore -DisplayName 'Desktop App Web Viewer' -ErrorAction SilentlyContinue | Where-Object {$_.Direction -eq 'Inbound'})){
 $row=(Get-Item -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules').GetValue($r0.Name)
 $parts=@($row -split '\|')
 $af=$r0|Get-NetFirewallApplicationFilter
 $pf=$r0|Get-NetFirewallPortFilter
 $bind=($r0.Owner -and @($parts -match '^LUOwn=').Count -eq 1 -and $parts -ccontains "LUOwn=$($r0.Owner)")
 $families=@($parts -match '^PFN=')
 "WEBVIEW source=$($r0.PolicyStoreSourceType) Owner=$([bool]$r0.Owner) Bound=$bind PFN=$families Package=$($af.Package) Program=$($af.Program) Port=$($pf.LocalPort)"
 $parts | Where-Object { $_ -match '^(AppPkgId|Active|Dir|Profile|Action|PackageFamilyName)=' }
}
if ($Phase -in 'prep','repeat') {
 function Get-NetIPAddress { param($AddressFamily,$IPAddress,$AddressState) [pscustomobject]@{InterfaceIndex=2} }
 function Get-NetConnectionProfile { param($InterfaceIndex) [pscustomobject]@{NetworkCategory='Public'} }
 function Get-NetFirewallProfile { param($PolicyStore,$Name) [pscustomobject]@{Enabled='True';DefaultInboundAction='Block';AllowLocalFirewallRules='True';AllowInboundRules='True';LogBlocked='False'} }
 $pre=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'pre.ps1')).Replace('<PC3 IPv4>',$script:srv).Replace('<PC5 IPv4>',$script:addr).Replace('<PC5 외부 포트>',$script:port)
 $result=@(& ([scriptblock]::Create($pre)))
 if ('PC5_RULES_READ_OK' -notin $result){throw 'preflight'}
 "ADMIN_PREFLIGHT_OK $Phase"
 return
}
if ($Phase -cne 'site' -or $Token -cnotmatch '^[a-f0-9]{32}$' -or $Expected -cnotmatch '^[a-f0-9]{64}$'){throw 'unexpected stage'}
$path="C:\sv51-$Token\SaintVisionIssuance\node5\founding.json"
$script:fixture=$path
$script:hash=(Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
if($script:hash -cne $Expected){throw 'wrong handover'}
$doc=Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
if($doc.serverIP -cne $script:srv -or $doc.members.node5.endpoint -cne "https://$($script:addr):$($script:port)"){throw 'outside synthetic addresses'}
"ADMIN_HANDOVER $script:hash"
$rule="SV-node5-$script:hash-Allow"
function ListNames($store) {
 @(Get-NetFirewallRule -PolicyStore $store -All | ForEach-Object { "$($_.Name)|$($_.Direction)|$($_.Enabled)|$($_.Profile)|$($_.Action)" } | Sort-Object)
}
function InspectTest($store) {
 $rs=@(Get-NetFirewallRule -PolicyStore $store -All | Where-Object { $_.Name -eq $rule })
 if ($rs.Count -ne 1) { throw 'missing test rule' }
 $af=$rs[0] | Get-NetFirewallAddressFilter
 $pf=$rs[0] | Get-NetFirewallPortFilter
 "$store RemoteAddress=$($af.RemoteAddress) LocalAddress=$($af.LocalAddress) LocalPort=$($pf.LocalPort) Source=$($rs[0].PolicyStoreSourceType) Status=$($rs[0].PrimaryStatus)"
 if (($af.RemoteAddress -join ',') -ne $script:srv -or ($af.LocalAddress -join ',') -ne $script:addr -or ($pf.LocalPort -join ',') -ne $script:port) {throw 'scope'}
}
function Exercise {
 function Get-NetIPAddress { param($AddressFamily,$IPAddress,$AddressState) [pscustomobject]@{InterfaceIndex=2} }
 function Get-NetConnectionProfile { param($InterfaceIndex) [pscustomobject]@{NetworkCategory='Public'} }
 function Get-NetFirewallProfile { param($PolicyStore,$Name) [pscustomobject]@{Enabled='True';DefaultInboundAction='Block';AllowLocalFirewallRules='True';AllowInboundRules='True';LogBlocked='False'} }
 function Read-Host {param($Prompt) if ($Prompt -like '*SAFE') {'SAFE'} else {$script:consent} }
 $text=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'fw.ps1'))
 $text=$text -replace '(?m)^\$File=Join-Path.*$',('$File=$script:fixture') -replace '(?m)^\$Docker=Join-Path.*$',('$Docker="FakeDocker"')
 if ($text -match 'docker\.exe|SaintVisionIssuance') {throw 'fixture'}
 function RunSite($mode,$expect,$negative=$false) {
    $program=$text.Replace('<show, add, check, remove 중 하나>',$mode).Replace('<NB-151c와 같은 창설 원문 SHA256 64자>',$script:hash)
    try { $ans=@(& ([scriptblock]::Create($program))) } catch {
        if ($negative -and $_.Exception.Message.Contains($expect)) { "DENIED $mode";return }
        Write-Host "stopped at $mode line $($_.InvocationInfo.ScriptLineNumber)"
        throw
    }
    if ($negative -or $expect -notin $ans) {throw "result $mode $expect"}
    "OK $mode"
 }
 $switch=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'switch.ps1')).Replace('<OTHER_ALLOW의 Name 하나>',$tmpRule).Replace('<PC3 IPv4>',$script:srv).Replace('<PC5 외부 포트>',$script:port)
 New-NetFirewallRule -PolicyStore PersistentStore -Name $tmpRule -DisplayName $tmpRule -Profile Public -Enabled True -Direction Inbound -Action Allow -Protocol TCP -LocalPort $script:port -LocalAddress $script:addr -RemoteAddress 192.0.2.22 | Out-Null
 function MustStop($test,$why) {
   try { & ([scriptblock]::Create($test)) | Out-Null } catch { if ($_.Exception.Message.Contains($why)) { "REFUSED $why"; return }; throw }
   throw "missed refusal $why"
 }
 $inspect=$switch.Replace('<inspect, disable, restore>','inspect')
 MustStop ($inspect.Replace("'<PC5 외부 포트>'","'43210'").Replace("'56417'","'43210'")) 'OTHER_ALLOW'
 Set-NetFirewallRule -PolicyStore PersistentStore -Name $tmpRule -Enabled False
 MustStop $inspect '저장소'
 Set-NetFirewallRule -PolicyStore PersistentStore -Name $tmpRule -Enabled True
 $review=@(& ([scriptblock]::Create($switch.Replace('<inspect, disable, restore>','inspect'))) | Where-Object {$_ -is [string] -and $_ -like 'RULE_PIN=*'})
 if ($review.Count -ne 1) {throw 'review'}
 $approved=$switch.Replace('<inspect 때 none, 나머지는 그때 적은 RULE_PIN>',$review[0].Substring(9))
 MustStop ($approved.Replace('<inspect, disable, restore>','restore')) '중지 기록이 없음'
 $script:consent='disable'
 MustStop ($approved.Replace('<inspect, disable, restore>','disable').Replace('$r | Set-NetFirewallRule -Enabled $wanted',"throw 'interrupt'")) 'interrupt'
 foreach ($act in 'disable','disable','restore') {
   $script:consent=$act
   & ([scriptblock]::Create($switch.Replace('<inspect, disable, restore>',$act).Replace('<inspect 때 none, 나머지는 그때 적은 RULE_PIN>',$review[0].Substring(9))))
 }
 Get-NetFirewallRule -PolicyStore PersistentStore -Name $tmpRule | Remove-NetFirewallRule -Confirm:$false
 $script:consent='ADD'
 $pre=[IO.File]::ReadAllText((Join-Path $PSScriptRoot 'pre.ps1')).Replace('<PC3 IPv4>',$script:srv).Replace('<PC5 IPv4>',$script:addr).Replace('<PC5 외부 포트>',$script:port)
 & ([scriptblock]::Create($pre))
 RunSite add NODE5_FW_CHECKED
 InspectTest PersistentStore
 InspectTest ActiveStore
 RunSite check NODE5_FW_CHECKED
 $script:consent=''
 RunSite add NODE5_FW_CHECKED
 $script:consent='REMOVE'
 RunSite remove NODE5_FW_REMOVED
 RunSite remove NODE5_FW_REMOVED
 $script:consent='ADD'
 RunSite add NODE5_FW_CHECKED
 Set-NetFirewallRule -PolicyStore PersistentStore -Name $rule -RemoteAddress 192.0.2.22
 try { & ([scriptblock]::Create($pre));throw 'preflight missed change' } catch {if (!$_.Exception.Message.Contains('넓은 허용')) {throw}; "DENIED preflight"}
 RunSite check '다른 규칙' $true
 $script:consent='REMOVE'
 RunSite remove '다른 규칙' $true
}
"PS $($PSVersionTable.PSVersion)"
"FIXTURE Docker, Get-NetIPAddress, Get-NetConnectionProfile, Get-NetFirewallProfile, synthetic Read-Host"
Get-NetConnectionProfile | ForEach-Object { "NetworkCategory=$($_.NetworkCategory)" }
Get-NetFirewallProfile -PolicyStore ActiveStore | ForEach-Object { "Policy $($_.Name) Enabled=$($_.Enabled) DefaultInboundAction=$($_.DefaultInboundAction) AllowLocalFirewallRules=$($_.AllowLocalFirewallRules) AllowInboundRules=$($_.AllowInboundRules) LogBlocked=$($_.LogBlocked)" }
$stores=@('PersistentStore','ActiveStore')
$tmpRule="trial-$script:hash"
$before=@{}
foreach ($store in $stores) {
 $before[$store]=@(ListNames $store)
 if (($before[$store] -like "$rule|*") -or ($before[$store] -like "$tmpRule|*")) { throw 'name collision' }
}
$reg='HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules'
foreach($family in 'Microsoft.Win32WebViewHost_cw5n1h2txyewy','MicrosoftWindows.Client.CBS_cw5n1h2txyewy','MicrosoftWindows.Client.OOBE_cw5n1h2txyewy'){
 $n="$family-In-Allow-ServerCapability"
 $rr=@(Get-NetFirewallRule -PolicyStore ActiveStore -Name $n -ErrorAction SilentlyContinue)
 foreach($r0 in $rr){
   $af=$r0|Get-NetFirewallApplicationFilter
   $line=(Get-Item -LiteralPath $reg).GetValue($n)
   "RULE $n ownerBound=$([bool]$r0.Owner) source=$($r0.PolicyStoreSourceType) package=$($af.Package) program=$($af.Program)"
   $line -split '\|' | Where-Object { $_ -match '^(PFN|AppPkgId|LUOwn|Profile|Active|Dir|Action|App|Package|AppPkgId|AppContainer|Protocol|LPort|Platform|PackageFamilyName)=' } | ForEach-Object {$_ -replace 'S-1-5-21-[0-9-]+','<account>'}
   ($line -split '\|' | ForEach-Object {($_ -split '=')[0]}) -join ','
 }
}
try { Exercise } finally {
 Get-NetFirewallRule -PolicyStore PersistentStore -All | Where-Object { $_.Name -cin @($rule,$tmpRule) } | Remove-NetFirewallRule -Confirm:$false
 foreach ($store in $stores) {
   $after=@(ListNames $store)
   if (@($after -like "$rule|*").Count -ne 0 -or (Compare-Object $before[$store] $after)) { throw "changed rules in $store" }
   "CLEAN $store remaining=0 others_unchanged"
 }
}
"FIREWALL_CMDLETS_OK"
