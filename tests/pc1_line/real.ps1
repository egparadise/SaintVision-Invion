$ErrorActionPreference='Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_REF_NAME -ne 'ci/codex/pc1-line' -or $env:RUNNER_OS -ne 'Windows') {throw 'hosted test only'}
$script:port='56417'
$script:srv='192.0.2.21'
$script:addr='192.0.2.52'
$script:consent='ADD'
$node='nod_'+[guid]::NewGuid().ToString('N').Substring(0,26).ToUpperInvariant().Replace('I','A')
function FakeDocker { $global:LASTEXITCODE=0; @{State=@{Status='created'};HostConfig=@{PortBindings=@{'8443/tcp'=@(@{HostIp=$script:addr;HostPort=$script:port})}}}|ConvertTo-Json -Depth 8 }
$path=Join-Path $env:RUNNER_TEMP ('test-'+[guid]::NewGuid().ToString()+'.json')
$script:fixture=$path
[IO.File]::WriteAllText($path,(@{serverIP=$script:srv;members=@{node5=@{id=$node;endpoint="https://$($script:addr):$($script:port)"}}}|ConvertTo-Json -Depth 5))
$script:hash=(Get-FileHash $path).Hash.ToLowerInvariant()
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
 function Read-Host { $script:consent }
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
 RunSite check '다른 규칙' $true
 $script:consent='REMOVE'
 RunSite remove '다른 규칙' $true
}
"PS $($PSVersionTable.PSVersion)"
"FIXTURE Docker, Get-NetIPAddress, Get-NetConnectionProfile, Get-NetFirewallProfile, synthetic Read-Host"
Get-NetConnectionProfile | ForEach-Object { "NetworkCategory=$($_.NetworkCategory)" }
Get-NetFirewallProfile -PolicyStore ActiveStore | ForEach-Object { "Policy $($_.Name) Enabled=$($_.Enabled) DefaultInboundAction=$($_.DefaultInboundAction) AllowLocalFirewallRules=$($_.AllowLocalFirewallRules) AllowInboundRules=$($_.AllowInboundRules) LogBlocked=$($_.LogBlocked)" }
$stores=@('PersistentStore','ActiveStore')
$before=@{}
foreach ($store in $stores) {
 $before[$store]=@(ListNames $store)
 if ($before[$store] -like "$rule|*") { throw 'name collision' }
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
 Get-NetFirewallRule -PolicyStore PersistentStore -All | Where-Object { $_.Name -ceq $rule } | Remove-NetFirewallRule -Confirm:$false
 foreach ($store in $stores) {
   $after=@(ListNames $store)
   if (@($after -like "$rule|*").Count -ne 0 -or (Compare-Object $before[$store] $after)) { throw "changed rules in $store" }
   "CLEAN $store remaining=0 others_unchanged"
 }
}
"FIREWALL_CMDLETS_OK"
