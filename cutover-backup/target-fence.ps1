param([Parameter(Mandatory)][string]$Config)
$ErrorActionPreference='Stop'
try {
    $cfg=Get-Content -LiteralPath $Config -Raw | ConvertFrom-Json
    $machine=(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Cryptography').MachineGuid
    if ($machine -ne $cfg.machine -or @($cfg.services).Count -lt 2 -or @($cfg.ports).Count -lt 2) {throw 'identity'}
    foreach ($name in $cfg.services) {
        if ($name -notmatch '^[A-Za-z0-9_.-]+$') {throw 'service name'}
        $s=@(Get-CimInstance Win32_Service -Filter "Name='$name'")
        if ($s.Count -ne 1 -or $s[0].State -ne 'Stopped' -or $s[0].StartMode -ne 'Disabled' -or $s[0].ProcessId -ne 0) {throw 'service'}
    }
    $processes=@(Get-Process -ErrorAction Stop)
    $listeners=@(Get-NetTCPConnection -State Listen -ErrorAction Stop)
    foreach($proc in @($processes|Where-Object ProcessName -eq 'caddy')){
        $approved=$cfg.crl
        if(!$approved -or !$approved.exe -or !$approved.config -or !$approved.service -or $approved.service -notmatch '^[A-Za-z0-9_.-]+$'){throw 'Unknown Caddy'}
        $info=@(Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)")
        $svc=@(Get-CimInstance Win32_Service -Filter "Name='$($approved.service)'")
        $ports=@($listeners|Where-Object OwningProcess -eq $proc.Id|Select-Object -ExpandProperty LocalPort -Unique)
        $cmd='"'+$approved.exe+'" run --config "'+$approved.config+'" --adapter caddyfile'
        if($info.Count -ne 1 -or $svc.Count -ne 1 -or $svc[0].State -ne 'Running' -or
           ($svc[0].ProcessId -ne $proc.Id -and $svc[0].ProcessId -ne $info[0].ParentProcessId) -or
           $info[0].ExecutablePath -ne $approved.exe -or $info[0].CommandLine -cne $cmd -or
           (Get-FileHash -LiteralPath $approved.exe).Hash -ne $approved.exe_hash -or
           (Get-FileHash -LiteralPath $approved.config).Hash -ne $approved.config_hash -or
           $ports.Count -ne 1 -or $ports[0] -ne 80 -or $ports[0] -in $cfg.ports){throw 'CRL process unverified'}
    }
    $udp=@(Get-NetUDPEndpoint -ErrorAction Stop)
    if(@($udp|Where-Object {$_.LocalPort -in $cfg.ports -or $_.OwningProcess -in @($processes|Where-Object ProcessName -eq 'caddy'|Select-Object -ExpandProperty Id)}).Count){throw 'Unexpected UDP listener'}
    foreach($exe in @('java','javaw')+@($cfg.processes|Where-Object {$_ -ne 'caddy'})){
        if($processes.ProcessName -contains $exe){throw 'runtime'}
    }
    $listeners=@(Get-NetTCPConnection -State Listen)
    if(@($listeners | Where-Object {$_.LocalPort -in $cfg.ports}).Count){throw 'listener'}
    if(@(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object {$_.Enabled -ne 'True'}).Count){throw 'profile'}
    $r=@(Get-NetFirewallRule -PolicyStore ActiveStore -Name $cfg.block_rule)
    if($r.Count -ne 1 -or $r[0].Enabled -ne 'True' -or $r[0].Direction -ne 'Inbound' -or $r[0].Action -ne 'Block' -or $r[0].Profile -ne 'Any'){throw 'firewall'}
    # A site's separately installed, ACL-protected, read-only command checks the ingress
    # ACL, scheduled launchers, container inventory and persistent publication history.
    if((Get-FileHash -LiteralPath $cfg.additional_probe).Hash -ne $cfg.additional_sha256){throw 'probe hash'}
    $proof=& $cfg.additional_probe -Config $cfg.additional_config
    if($LASTEXITCODE -ne 0){throw 'probe'}
    $q=$proof | ConvertFrom-Json
    foreach($key in 'ingressBlocked','launchersFenced','containersFenced','neverPublished'){
        if($q.$key -isnot [bool] -or !$q.$key){throw 'additional fence'}
    }
    if($q.phase -notin 'unattempted','failed-before-opening' -or $q.journalHash -cnotmatch '^[a-f0-9]{64}$'){throw 'Unverified journal'}
    @{machine=$machine;closed=$true;transaction=$q.transaction;phase=$q.phase;journalHash=$q.journalHash} | ConvertTo-Json -Compress
} catch { [Console]::Error.WriteLine('TARGET_FENCE_UNVERIFIED'); exit 2 }

