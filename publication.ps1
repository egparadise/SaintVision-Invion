function Write-PublicationEvent([string]$Path,[string]$State,[string]$Generation) {
    $line=@{generation=$Generation;state=$State;utc=[datetime]::UtcNow.ToString('o')} | ConvertTo-Json -Compress
    $bytes=[Text.Encoding]::UTF8.GetBytes($line + [Environment]::NewLine)
    $f=[IO.File]::Open($Path,'Append','Write','Read')
    try{$f.Write($bytes,0,$bytes.Length);$f.Flush($true)}finally{$f.Dispose()}
}
function Enter-PublicationFence($site) {
    $errors=@()
    foreach($op in @(
        {Enable-NetFirewallRule -Name $site.isolation -ErrorAction Stop | Out-Null},
        {Disable-NetFirewallRule -Name $site.allow -ErrorAction Stop | Out-Null},
        {Set-Service $site.gateway -StartupType Disabled -ErrorAction Stop},
        {Set-Service $site.backend -StartupType Disabled -ErrorAction Stop},
        {Stop-Service $site.gateway -ErrorAction Stop},
        {Stop-Service $site.backend -ErrorAction Stop}
    )){
        try{& $op}catch{$errors+='fence'}
    }
    if($errors.Count){throw 'Fence incomplete; owner intervention required'}
}
function Invoke-Witness($site,[string]$Action){
    if($Action -notin 'attempt','success','failure','watch','reconcile','abandon'){throw 'Witness operation'}
    # Pinned known_hosts, restricted SSH alias and command mapping held by administrators.
    $response=("$($site.generation) $($site.tool) $($site.cipher)") | & ssh.exe -T -o ConnectTimeout=5 -o ServerAliveInterval=3 -o ServerAliveCountMax=2 -o BatchMode=yes -o StrictHostKeyChecking=yes -F $site.ssh_config $site.alias $Action
    if($Action -eq 'watch'){
        if($LASTEXITCODE -eq 0 -and @($response).Count -eq 1 -and ([string]$response) -cmatch '^CUTOVER_WATCH (closed|active|unknown)$'){return $Matches[1]}
        return 'unknown'
    }
    if($LASTEXITCODE -ne 0){throw 'Independent witness unavailable'}
    if($Action -eq 'abandon' -and @($response).Count -eq 1 -and $response -ceq 'CUTOVER_PHASE returned'){
        Write-Warning 'PC3 already returned; verify login and protected API. Do not run return again.'
        return
    }
    $expected=@{attempt='attempting';success='published';reconcile='published';abandon='publish_failed';failure='publish_failed';watch='published'}[$Action]
    if(($response -join '').Trim() -cne "CUTOVER_PHASE $expected"){throw 'Witness phase differs'}
}
function Assert-PublicationMemory {
    # Conservative upper bound: full heap plus the observed total (even its heap),
    # two wrapper allowances and 25% headroom; reserve 1 GiB OS and 256 MiB node.
    $minimum=1024+256+256*[math]::Ceiling(1.25*(512+839+128)/256)
    $available=(Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).FreePhysicalMemory/1024
    if($available -lt $minimum){throw "Publication memory below $minimum MiB"}
}
function Invoke-Publication($site){
    $ErrorActionPreference='Stop'
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        if(Test-Path -LiteralPath $site.journal){throw 'Publication previously attempted'}
        Assert-PublicationMemory
        try{
            Write-PublicationEvent $site.journal 'attempting' $site.generation
            Invoke-Witness $site 'attempt'
            Set-Service $site.gateway -StartupType Manual
            Enable-NetFirewallRule -Name $site.allow | Out-Null
            Set-Service $site.backend -StartupType Manual
            Assert-PublicationMemory
            Write-PublicationEvent $site.journal 'opening' $site.generation
            Disable-NetFirewallRule -Name $site.isolation | Out-Null
            Invoke-Witness $site 'success'
            Write-PublicationEvent $site.journal 'published' $site.generation
        }catch{
            try{Enter-PublicationFence $site}finally{
                Write-PublicationEvent $site.journal 'failed' $site.generation
                try{Invoke-Witness $site 'failure'}catch{}
            }
            throw 'Publish failed; inspect both journals'
        }
    }finally{$lock.Dispose()}
}
function Test-PublicationGuard($site){
    $ErrorActionPreference='Stop'
    if(!(Test-Path -LiteralPath $site.journal)){
        $rule=Get-NetFirewallRule -PolicyStore ActiveStore -Name $site.isolation -ErrorAction Stop
        if($rule.Enabled -ne 'True' -or $rule.Action -ne 'Block'){
            throw 'Missing publication journal; independent watch required'
        }
        return
    }
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        $last=Get-Content -LiteralPath $site.journal -Tail 1 | ConvertFrom-Json
        if($last.generation -cne $site.generation){throw 'Generation mismatch'}
        if($last.state -in 'fencing','guard-fenced','reopening','retiring' -or $last.state -cmatch '^torn-tail-(r13-)?[A-F0-9]{64}$'){
            Enter-PublicationFence $site
            return
        }
        if($last.state -in 'attempting','opening','failed','normal-changing','normal-failed'){Enter-PublicationFence $site;return}
        if($last.state -ne 'published'){throw 'Unreadable publication stage'}
        try{$result=Invoke-Witness $site 'watch'}catch{$result='unknown'}
        if($result -eq 'active'){
            try{Write-PublicationEvent $site.journal 'fencing' $site.generation}finally{Enter-PublicationFence $site}
            Write-PublicationEvent $site.journal 'guard-fenced' $site.generation
            Send-GuardAlert $site 'WRITER_CONFIRMED'
            return
        }
        if($result -ne 'closed'){try{Send-GuardAlert $site 'SOURCE_STATUS_UNKNOWN'}catch{Write-Warning 'Owner notification failed; retry next guard tick'}}
        foreach($n in $site.backend,$site.gateway){
            $svc=Get-Service $n -ErrorAction Stop
            if($svc.Status -eq 'Stopped'){Start-Service $n -ErrorAction Stop}
        }
    }finally{$lock.Dispose()}
}
function Send-GuardAlert($site,[string]$reason){
    & eventcreate.exe /T WARNING /ID 912 /L APPLICATION /D $reason | Out-Null
    if((Get-FileHash -LiteralPath $site.owner_alert).Hash -ne $site.owner_alert_hash){throw 'Owner notifier hash'}
    & $site.owner_alert $site.generation $reason | Out-Null
    if($LASTEXITCODE -ne 0){throw 'Owner alert delivery failed'}
}
function Get-RecoveryHash([byte[]]$Bytes) {
    $hash=[Security.Cryptography.SHA256]::Create()
    try{return [BitConverter]::ToString($hash.ComputeHash($Bytes)).Replace('-','')}finally{$hash.Dispose()}
}
function Save-RecoveryJournal($path,[byte[]]$bytes,$tag) {
    $saved=$path+'.'+$tag+'.bin'
    if(![IO.File]::Exists($saved)){
        $tmp=$saved+'.'+[guid]::NewGuid()+'.tmp'
        $out=[IO.File]::Open($tmp,'CreateNew','Write','None')
        try{$out.Write($bytes,0,$bytes.Length);$out.Flush($true)}finally{$out.Dispose()}
        [IO.File]::Move($tmp,$saved)
    }
    if(('torn-tail-r13-'+(Get-RecoveryHash ([IO.File]::ReadAllBytes($saved)))) -cne $tag){throw 'Recovery evidence differs'}
}
function Read-RecoveryEvent($site,[switch]$All) {
    $rows=New-Object 'System.Collections.Generic.List[object]'
    $raw=[IO.File]::ReadAllBytes($site.journal)
    if(!$raw.Length){throw 'Empty publication journal'}
    # A single-byte encoding keeps indexes identical to offsets in the original journal.
    $wire=[Text.Encoding]::GetEncoding(28591)
    $data=$wire.GetString($raw)
    $utf8=New-Object Text.UTF8Encoding($false,$true)
    $lines=$data.Split([char]10)
    $count=$lines.Length
    if($data.EndsWith([string][char]10)){$count--}
    $last=$null
    $offset=0
    $damage=0
    for($i=0;$i -lt $count;$i++){
        $part=$lines[$i]
        $offset+=$part.Length+1
        try{
            $line=$utf8.GetString($wire.GetBytes($part)).TrimEnd([char]13)
            if($i -eq 0){$line=$line.TrimStart([char]65279)}
            if([string]::IsNullOrWhiteSpace($line) -or $line.Contains([char]0)){throw 'Incomplete bytes'}
            $row=$line|ConvertFrom-Json -ErrorAction Stop
            if($null -eq $row){throw 'Incomplete JSON'}
        }catch{
            $damage++
            if($damage -gt 1){throw 'Multiple damaged records'}
            if($i+1 -lt $count){
                $marker=$utf8.GetString($wire.GetBytes($lines[$i+1]))|ConvertFrom-Json -ErrorAction Stop
                if($marker.generation -cne $site.generation){throw 'Unrecognized damaged history'}
                if($marker.state -cmatch '^torn-tail-r13-[A-F0-9]{64}$'){
                    $saved=[IO.File]::ReadAllBytes($site.journal+'.'+$marker.state+'.bin')
                    $historical=$wire.GetString($saved)
                    if(!$historical.EndsWith([string][char]10)){$historical+=[char]10}
                    if(('torn-tail-r13-'+(Get-RecoveryHash $saved)) -cne $marker.state -or
                       $offset -ne $historical.Length -or !$data.StartsWith($historical,[StringComparison]::Ordinal)){
                        throw 'Saved journal and marker differ'
                    }
                }else{
                    # Read an existing r12 marker only under its original rules.
                    $old='torn-tail-'+(Get-RecoveryHash ($wire.GetBytes($part.TrimEnd([char]13))))
                    if($marker.state -cne $old -or $last.state -notin 'fencing','guard-fenced','reopening'){throw 'Unrecognized damaged history'}
                }
                $offset+=$lines[$i+1].Length+1
                $i++
            }else{
                if($All){throw 'Torn history requires audited recovery'}
                $tag='torn-tail-r13-'+(Get-RecoveryHash $raw)
                Save-RecoveryJournal $site.journal $raw $tag
                if($raw[-1] -ne 10){
                    $stream=[IO.File]::Open($site.journal,'Append','Write','Read')
                    try{$stream.WriteByte(10);$stream.Flush($true)}finally{$stream.Dispose()}
                }
                Write-PublicationEvent $site.journal $tag $site.generation
            }
            if($last.state -notin 'normal-changing','normal-failed'){
                $last=[pscustomobject]@{generation=$site.generation;state='repair-pending'}
            }
            continue
        }
        if($row.generation -cne $site.generation -or !$row.state -or $row.state -like 'torn-tail-*'){throw 'Publication record differs'}
        $last=$row
        $rows.Add($row)
    }
    if($All){return $rows.ToArray()}
    return $last
}
function Assert-RecoveryFence($site){
    if((Get-FileHash -LiteralPath $site.target_inventory_probe).Hash -ne $site.target_inventory_probe_hash -or
       (Get-FileHash -LiteralPath $site.target_inventory_config).Hash -ne $site.target_inventory_config_hash){throw 'Unapproved target inventory'}
    $q=& $site.target_inventory_probe -Config $site.target_inventory_config -CurrentOnly|ConvertFrom-Json
    if(!$? -or $LASTEXITCODE -notin 0,$null -or $q.transaction -cne $site.generation){throw 'Target inventory unavailable'}
    foreach($k in 'currentIngressBlocked','currentLaunchersFenced','currentContainersFenced'){
        if($q.$k -isnot [bool] -or !$q.$k){throw 'Target inventory not closed'}
    }
    if(@(Get-NetUDPEndpoint -ErrorAction Stop|Where-Object {$_.LocalPort -in 443,9443}).Count){throw 'Login UDP listener active'}

    foreach($n in $site.backend,$site.gateway){
        $s=@(Get-CimInstance Win32_Service -Filter "Name='$n'")
        if($s.Count -ne 1 -or $s[0].State -ne 'Stopped' -or $s[0].StartMode -ne 'Disabled' -or $s[0].ProcessId -ne 0){throw 'Target service closure unverified'}
    }
    $block=Get-NetFirewallRule -PolicyStore ActiveStore -Name $site.isolation -ErrorAction Stop
    $allow=Get-NetFirewallRule -PolicyStore ActiveStore -Name $site.allow -ErrorAction Stop
    if($block.Enabled -ne 'True' -or $block.Action -ne 'Block' -or $allow.Enabled -ne 'False'){throw 'Target fence unverified'}
    if(@(Get-NetTCPConnection -State Listen -ErrorAction Stop|Where-Object {$_.LocalPort -in 443,9443}).Count){throw 'Login listener still active'}
}
function Stop-UnopenedPublication($site) {
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        $lines=@(Get-Content -LiteralPath $site.journal -ErrorAction Stop|ForEach-Object {$_|ConvertFrom-Json -ErrorAction Stop})
        if($lines.Count -notin 1,2 -or $lines[0].state -cne 'attempting' -or ($lines.Count -eq 2 -and $lines[1].state -cne 'failed') -or
           @($lines|Where-Object {$_.generation -cne $site.generation}).Count){throw 'Exposure possible; use audited recovery'}
        Enter-PublicationFence $site
        Assert-RecoveryFence $site
        if($lines.Count -eq 1){Write-PublicationEvent $site.journal 'failed' $site.generation}
        Invoke-Witness $site 'abandon'
    }finally{$lock.Dispose()}
}
function Resume-Publication($site){
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        $last=Read-RecoveryEvent $site
        $latched=$site.minimum_latch -and (Test-Path -LiteralPath $site.minimum_latch) -and ([IO.File]::ReadAllText($site.minimum_latch) -ceq $site.generation)
        if(!$latched -and ($last.generation -cne $site.generation -or $last.state -notin 'fencing','guard-fenced','reopening','normal-failed','normal-changing','attempting','opening','failed','repair-pending')){throw 'No confirmed conflict fence'}
        Enter-PublicationFence $site
        Assert-RecoveryFence $site
        if($last.state -in 'normal-changing','normal-failed'){
            $backup=$site.active_config+'.freeze.'+$site.generation
            if((Get-FileHash $site.active_config).Hash -ne $site.active_config_hash){
                if((Get-FileHash $backup).Hash -ne $site.active_config_hash){throw 'Approved freeze copy missing'}
                $saved=$site.active_config+'.interrupted.'+[guid]::NewGuid().ToString()
                [IO.File]::Replace($backup,$site.active_config,$saved)
            }
        }
        if((Get-FileHash -LiteralPath $site.recovery_probe).Hash -ne $site.recovery_probe_hash){throw 'Recovery audit verifier hash'}
        $nonce=[guid]::NewGuid().ToString()
        $e=& $site.recovery_probe $site.generation $nonce | ConvertFrom-Json
        if($LASTEXITCODE -ne 0 -or $e.generation -cne $site.generation -or $e.nonce -cne $nonce){throw 'Recovery audit unavailable'}
        foreach($k in 'completeSincePublication','allThreeAccountLedgersUnchanged','freezeConfigurationVerified','ownerApproved'){
            if($e.$k -isnot [bool] -or !$e.$k){throw 'Owner data decision required'}
        }
        if($last.state -in 'normal-changing','normal-failed'){
            foreach($path in @($backup,($site.active_config+'.next.'+$site.generation))){
                if(Test-Path -LiteralPath $path){[IO.File]::Move($path,($path+'.reviewed.'+[guid]::NewGuid().ToString()))}
            }
        }
        Assert-PublicationMemory
        Invoke-Witness $site 'reconcile'
        if((Invoke-Witness $site 'watch') -ne 'closed'){throw 'Source closure unverified'}
        Write-PublicationEvent $site.journal 'reopening' $site.generation
        try{
            foreach($n in $site.backend,$site.gateway){Set-Service $n -StartupType Manual;Start-Service $n}
            if((Invoke-Witness $site 'watch') -ne 'closed'){throw 'Source closure changed'}
            Assert-PublicationMemory
            Enable-NetFirewallRule -Name $site.allow | Out-Null
            Disable-NetFirewallRule -Name $site.isolation | Out-Null
            Write-PublicationEvent $site.journal 'published' $site.generation
            if($latched){Remove-Item -LiteralPath $site.minimum_latch -ErrorAction Stop}
        }catch{Enter-PublicationFence $site;throw}
    }finally{$lock.Dispose()}
}
