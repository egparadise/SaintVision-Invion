#Requires -RunAsAdministrator
[CmdletBinding()]
param([Parameter(Mandatory)][ValidateSet('Install','VerifyRestore','StartIsolated','Publish','Guard','AbortUnopened','Reopen','Normal','Freeze','Remove')][string]$Action,
      [Parameter(Mandatory)][string]$ApprovedWrapperSHA256, [string]$ApprovedDatabaseSHA256, [string]$ApprovedGatewayConfigSHA256,
      [string]$ReleaseApprovalSHA256, [string]$VerifierPython, [string]$VerifierPythonSHA256,[string]$SiteSHA256)
$ErrorActionPreference='Stop'
$name='SaintVisionIdP'
$base='C:\Program Files\SaintVisionIdP'
$wrapper="$base\SaintVisionIdP.exe"
$root="$base\keycloak-26.4.7"
$gw='SaintVisionIdPGateway'
$gwBase="C:\Program Files\$gw"
$gwExe="$gwBase\$gw.exe"
$rules=@('SaintVisionIdP-LAN443','SaintVisionIdP-Outside443','SaintVisionIdP-Backend9443')
function Native([string]$Exe,[string[]]$Argv) {
    & $Exe @Argv
    if($LASTEXITCODE -ne 0){throw "$Exe failed ($LASTEXITCODE)"}
}
function ServiceSid([string]$ServiceName) {
    $result=& sc.exe showsid $ServiceName
    if($LASTEXITCODE -ne 0){throw 'Cannot derive service SID'}
    $sid=[regex]::Match(($result -join ' '),'S-1-5-80-(?:[0-9]+-){4}[0-9]+').Value
    if(!$sid){throw 'Invalid service SID'}
    return $sid
}
if($Action -in 'Remove','Freeze'){
    . "$PSScriptRoot\stop-isolated.ps1"
    $services=[ordered]@{}
    $services[$gw]=$gwExe
    $services[$name]=$wrapper
    Stop-IsolatedDeployment $Action $services $rules
    return
}
if($ApprovedWrapperSHA256 -notmatch '^[a-fA-F0-9]{64}$' -or (Get-FileHash $wrapper).Hash -ne $ApprovedWrapperSHA256){throw 'WinSW digest mismatch'}
if((Get-FileHash $gwExe).Hash -ne $ApprovedWrapperSHA256){throw 'Gateway WinSW digest mismatch'}
foreach($item in @("$base\SaintVisionIdP.xml","$base\jdk-21\bin\java.exe","$root\bin\kc.bat","$base\tls\fullchain.pem","$base\tls\server-key.pem","$root\data","$base\logs")){
    if(!(Test-Path -LiteralPath $item)){throw "Missing $item"}
}
$db="$root\data\h2\keycloakdb.mv.db"
. "$PSScriptRoot\acl.ps1"
$review="$base\release-review"
$receipt="$review\isolated-start.json"
if($Action -in 'Normal','AbortUnopened','Reopen','Guard','Publish','StartIsolated','VerifyRestore'){
    $siteFile="$review\publication.json"
    if($SiteSHA256 -notmatch '^[a-fA-F0-9]{64}$' -or (Get-FileHash $siteFile).Hash -ne $SiteSHA256){throw 'Site approval missing'}
    $site=Get-Content -Raw -LiteralPath $siteFile | ConvertFrom-Json
    foreach($pair in @(@('release_gate.py',$site.release_gate),@('publication.ps1',$site.publication_script))){
        if((Get-FileHash (Join-Path $PSScriptRoot $pair[0])).Hash -ne $pair[1]){throw 'Release tool digest mismatch'}
    }
    if($site.purpose -cne 'final-cutover' -or $site.revision -isnot [int] -and $site.revision -isnot [long] -or $site.revision -ne 1 -or
       $site.tool -cnotmatch '^[a-f0-9]{64}$' -or $site.cipher -cnotmatch '^[a-f0-9]{64}$' -or
       $site.generation -cnotmatch '^[a-zA-Z0-9_-]{1,80}$' -or $site.alias -notmatch '^[a-zA-Z0-9_-]+$' -or
       $site.backend -ne $name -or $site.gateway -ne $gw -or $site.allow -ne $rules[0] -or $site.isolation -ne 'SaintVisionIdP-Isolation' -or
       $site.journal -ne "$review\publication-$($site.generation).jsonl" -or $site.lock -ne "$review\publisher.lock" -or
       (Get-FileHash $site.ssh_config).Hash -ne $site.ssh_hash){throw 'Publication provenance or configuration invalid'}
    . "$PSScriptRoot\publication.ps1"
    if($Action -eq 'Normal'){
        if((Get-FileHash "$PSScriptRoot\normal-stage.ps1").Hash -ne $site.normal_script_hash){throw 'Normal stage tool mismatch'}
        . "$PSScriptRoot\normal-stage.ps1"
        Open-NormalWrites $site
        return
    }
    if($Action -eq 'AbortUnopened'){Stop-UnopenedPublication $site;return}
    if($Action -eq 'Reopen'){Resume-Publication $site;return}
    if($Action -eq 'Guard'){Test-PublicationGuard $site;return}
    if((Get-FileHash "$review\approval.json").Hash -ne $ReleaseApprovalSHA256 -or
        (Get-Content "$review\approval.json" -Raw | ConvertFrom-Json).backup -ne $site.cipher){throw 'Backup not bound to candidate'}
}
function Get-BackendStamp {
    $listeners=@(Get-NetTCPConnection -State Listen -LocalPort 9443 -ErrorAction SilentlyContinue)
    if($listeners.Count -ne 1 -or $listeners[0].LocalAddress -ne '127.0.0.1'){throw 'Isolated backend not ready'}
    $process=Get-Process -Id $listeners[0].OwningProcess -ErrorAction Stop
    if($process.Path -ne "$base\jdk-21\bin\java.exe"){throw 'Unexpected backend process'}
    return "$($process.Id)/$($process.StartTime.ToUniversalTime().Ticks)"
}
if ($Action -in 'VerifyRestore','StartIsolated','Publish') {
    if($ReleaseApprovalSHA256 -notmatch '^[a-fA-F0-9]{64}$' -or $VerifierPythonSHA256 -notmatch '^[a-fA-F0-9]{64}$' -or
       ![IO.Path]::IsPathRooted($VerifierPython) -or (Get-FileHash -LiteralPath $VerifierPython).Hash -ne $VerifierPythonSHA256){throw 'Missing pinned release verifier'}
    & $VerifierPython -I -B "$PSScriptRoot\release_gate.py" $review $ReleaseApprovalSHA256 $ApprovedDatabaseSHA256
    if($LASTEXITCODE -ne 0){throw 'Release evidence rejected'}
    if($Action -ne 'Publish' -and (Get-Service $name).Status -ne 'Stopped'){throw 'Stopped candidate required'}
    Test-PrivateTls "$base\tls" (ServiceSid $name)
    Test-PrivateTls "$gwBase\tls" (ServiceSid $gw)
    Set-PrivateTree $db (ServiceSid $name) 'Modify' -VerifyOnly
    if ($Action -ne 'Publish'){
        Set-PrivateTree "$root\data" (ServiceSid $name) 'Modify' -VerifyOnly
        if ((Get-FileHash $db).Hash -ne $ApprovedDatabaseSHA256){throw 'Restored digest mismatch'}
    }
    if ($Action -eq 'VerifyRestore'){ return }
}
if ($Action -in 'StartIsolated','Publish') {
    $svc=Get-CimInstance Win32_Service -Filter "Name='$name'"
    if (!$svc -or $svc.PathName.Trim('"') -ne $wrapper -or $svc.StartName -ne "NT SERVICE\$name") {throw 'Unexpected service identity'}
    $gatewayIdentity=Get-CimInstance Win32_Service -Filter "Name='$gw'"
    if (!$gatewayIdentity -or $gatewayIdentity.PathName.Trim('"') -ne $gwExe -or $gatewayIdentity.StartName -ne "NT SERVICE\$gw"){throw 'Unexpected gateway identity'}
    if ($Action -eq 'Publish') {
        $started=Get-Content -LiteralPath $receipt -Raw | ConvertFrom-Json
        if($started.approval -ne $ReleaseApprovalSHA256 -or $started.database -ne $ApprovedDatabaseSHA256 -or
           $started.backend -ne (Get-BackendStamp)){throw 'Candidate start receipt differs'}
        $gateway = Get-Service 'SaintVisionIdPGateway' -ErrorAction Stop
        if ($gateway.Status -ne 'Running' -or !(Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 9443 -State Listen -ErrorAction SilentlyContinue)) {throw 'Gateway and loopback backend required'}
        if ($svc.State -ne 'Running') {throw 'Isolated start required'}
        $config='C:\Program Files\SaintVisionIdPGateway\Caddyfile'
        $backendBlock=Get-NetFirewallRule -PolicyStore ActiveStore -Name $rules[2] -ErrorAction Stop
        if ($backendBlock.Enabled -ne 'True' -or $backendBlock.Action -ne 'Block'){throw 'Missing LAN backend block'}
        if ($ApprovedGatewayConfigSHA256 -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash $config).Hash -ne $ApprovedGatewayConfigSHA256){throw 'Gateway config digest mismatch'}
        $back=@(Get-NetTCPConnection -LocalPort 9443 -State Listen)
        $front=@(Get-NetTCPConnection -LocalPort 443 -State Listen)
        if($back.Count -ne 1 -or $back[0].LocalAddress -ne '127.0.0.1' -or $front.Count -ne 1 -or $front[0].LocalAddress -ne '127.0.0.2'){throw 'Unexpected listeners'}
        if ((Get-Process -Id $front[0].OwningProcess).Path -ne "$gwBase\caddy.exe"){throw 'Unexpected gateway process'}
        $doc=& curl.exe -q --noproxy '*' --resolve 'fixture.example.invalid:443:127.0.0.2' --max-time 10 --silent --show-error --fail 'https://fixture.example.invalid/realms/fixture/.well-known/openid-configuration'
        if($LASTEXITCODE -ne 0 -or (($doc -join '') | ConvertFrom-Json).issuer -ne 'https://fixture.example.invalid/realms/fixture'){throw 'Isolated discovery failed'}
        $guard=Get-ScheduledTask -TaskName $site.guard_task -ErrorAction Stop
        if($guard.State -notin 'Ready','Running' -or (Get-FileHash $site.guard_xml).Hash -ne $site.guard_xml_hash){throw 'Continuous guard missing'}
        if((Get-FileHash "$base\guard-entry.ps1").Hash -ne $site.guard_entry_hash){throw 'Guard entry digest mismatch'}
        $acts=@($guard.Actions)
        $triggers=@($guard.Triggers)
        if($guard.Principal.UserId -notin 'SYSTEM','S-1-5-18' -or $acts.Count -ne 1 -or
           $acts[0].Execute -ne "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -or
           $acts[0].Arguments -ne ('-NoProfile -NonInteractive -File "'+$base+'\guard-entry.ps1"') -or
           !@($triggers|Where-Object {$_.Enabled -and $_.CimClass.CimClassName -eq 'MSFT_TaskBootTrigger'}).Count -or
           !@($triggers|Where-Object {$_.Enabled -and $_.Repetition.Interval -eq 'PT1M' -and !$_.Repetition.Duration}).Count){throw 'Boot and minute guard required'}
        $taskXml=Export-ScheduledTask -TaskName $site.guard_task
        if($taskXml.Trim() -cne ([IO.File]::ReadAllText($site.guard_xml)).Trim()){throw 'Installed guard differs'}
        if((Get-FileHash -LiteralPath $site.owner_alert).Hash -ne $site.owner_alert_hash){throw 'Owner notification missing'}
        Invoke-Publication $site
    } else {
        if ((Get-NetFirewallRule -PolicyStore ActiveStore -Name 'SaintVisionIdP-Isolation').Enabled -ne 'True') {throw 'Missing isolation block'}
        if ($ApprovedDatabaseSHA256 -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash $db).Hash -ne $ApprovedDatabaseSHA256) {throw 'Restored database digest mismatch'}
        Set-Service $gw -StartupType Manual
        Set-Service $name -StartupType Manual
        Start-Service $name
        Start-Service $gw
        $deadline=[DateTime]::UtcNow.AddSeconds(90)
        do {
            try { $stamp=Get-BackendStamp; break } catch { if([DateTime]::UtcNow -ge $deadline){throw}; Start-Sleep -Milliseconds 500 }
        } while($true)
        @{approval=$ReleaseApprovalSHA256;database=$ApprovedDatabaseSHA256;backend=$stamp} |
            ConvertTo-Json -Compress | Set-Content -LiteralPath $receipt -Encoding Ascii -ErrorAction Stop
    }
    return
}
if((Get-Service $name -ErrorAction SilentlyContinue) -or (Get-NetFirewallRule -Name $rules -ErrorAction SilentlyContinue)){throw 'Service or rule already exists'}
if(Get-NetTCPConnection -State Listen -LocalPort 443 -ErrorAction SilentlyContinue){throw '443 is occupied'}
if(!(Get-NetIPAddress -IPAddress 127.0.0.2 -AddressFamily IPv4 -ErrorAction SilentlyContinue)){throw 'Expected address missing'}
if(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object {-not $_.Enabled}){throw 'Firewall profile disabled'}
# Stage with admins/SYSTEM write access only. The installer never reads TLS private material.
try {
    if ($ApprovedDatabaseSHA256 -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash $db).Hash -ne $ApprovedDatabaseSHA256) {throw 'Restored database digest mismatch'}
    $sidText = & sc.exe showsid $name
    if ($LASTEXITCODE -ne 0) {throw 'Cannot derive service SID'}
    $sid = [regex]::Match(($sidText -join ' '),'S-1-5-80-(?:[0-9]+-){4}[0-9]+').Value
    if (!$sid) {throw 'Missing service SID'}
    Set-PrivateTree "$base\tls" $sid 'ReadAndExecute'
    Set-PrivateTree "$root\data" $sid 'Modify'
    Set-PrivateTree "$base\logs" $sid 'Modify'
    if(Get-Service $gw -ErrorAction SilentlyContinue){throw 'Gateway service already exists'}
    Set-PrivateTree "$gwBase\tls" (ServiceSid $gw) 'ReadAndExecute'
    Set-PrivateTree "$gwBase\logs" (ServiceSid $gw) 'Modify'
    foreach($n in @("$base\start-backend.ps1","$base\acl.ps1","$gwBase\$gw.xml","$gwBase\acl.ps1","$gwBase\start-gateway.ps1","$gwBase\caddy.exe","$gwBase\Caddyfile")){
        if(!(Test-Path -LiteralPath $n -PathType Leaf)){throw "Missing $n"}
    }
    Native $wrapper @('install')
    Native $gwExe @('install')
    Native sc.exe @('config',$gw,'obj=',"NT SERVICE\$gw",'depend=',$name)
    Native sc.exe @('sidtype',$gw,'unrestricted')
    Native icacls.exe @($gwBase,'/grant:r',("NT SERVICE\{0}:(OI)(CI)(RX)" -f $gw))
    Set-Service $gw -StartupType Disabled
    Native sc.exe @('config',$name,'obj=',"NT SERVICE\$name")
    Native sc.exe @('sidtype',$name,'unrestricted')
    Native icacls.exe @($base,'/grant:r',"NT SERVICE\${name}:(OI)(CI)(RX)")
    New-NetFirewallRule -Name 'SaintVisionIdP-Isolation' -DisplayName 'SaintVisionIdP-Isolation' -Direction Inbound -Action Block -Protocol TCP -LocalPort 443 -LocalAddress 127.0.0.2 -Profile Any | Out-Null
    New-NetFirewallRule -Name $rules[2] -DisplayName $rules[2] -Direction Inbound -Action Block -Protocol TCP -LocalPort 9443 -LocalAddress 127.0.0.2 -Profile Any | Out-Null
    New-NetFirewallRule -Name $rules[1] -DisplayName $rules[1] -Direction Inbound -Action Block -Protocol TCP -LocalPort 443 -LocalAddress 127.0.0.2 -RemoteAddress '0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255' -Profile Any | Out-Null
    New-NetFirewallRule -Name $rules[0] -DisplayName $rules[0] -Direction Inbound -Program "$gwBase\caddy.exe" -Enabled False -Action Allow -Protocol TCP -LocalPort 443 -LocalAddress 127.0.0.2 -RemoteAddress 127.0.0.0/8 -Profile Any | Out-Null
    foreach($rule in $rules){Get-NetFirewallRule -PolicyStore ActiveStore -Name $rule -ErrorAction Stop | Out-Null}
    Set-Service -Name $name -StartupType Disabled
} catch {
    Write-Error -ErrorAction Continue 'Installation incomplete. Stop and remove the staged service and its rules before retry.'
    throw
}

