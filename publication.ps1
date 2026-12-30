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
    if($Action -notin 'attempt','success','failure','watch'){throw 'Witness operation'}
    # Pinned known_hosts, restricted SSH alias and command mapping held by administrators.
    $response=("$($site.generation) $($site.tool) $($site.cipher)") | & ssh.exe -T -o ConnectTimeout=5 -o ServerAliveInterval=3 -o ServerAliveCountMax=2 -o BatchMode=yes -o StrictHostKeyChecking=yes -F $site.ssh_config $site.alias $Action
    if($Action -eq 'watch'){
        if($LASTEXITCODE -eq 0 -and @($response).Count -eq 1 -and ([string]$response) -cmatch '^CUTOVER_WATCH (closed|active|unknown)$'){return $Matches[1]}
        return 'unknown'
    }
    if($LASTEXITCODE -ne 0){throw 'Independent witness unavailable'}
    $expected=@{attempt='attempting';success='published';failure='publish_failed';watch='published'}[$Action]
    if(($response -join '').Trim() -cne "CUTOVER_PHASE $expected"){throw 'Witness phase differs'}
}
function Invoke-Publication($site){
    $ErrorActionPreference='Stop'
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        if(Test-Path -LiteralPath $site.journal){throw 'Publication previously attempted'}
        try{
            Write-PublicationEvent $site.journal 'attempting' $site.generation
            Invoke-Witness $site 'attempt'
            Set-Service $site.gateway -StartupType Manual
            Enable-NetFirewallRule -Name $site.allow | Out-Null
            Set-Service $site.backend -StartupType Manual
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
        if($last.state -in 'fencing','guard-fenced','reopening','retiring'){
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
function Resume-Publication($site){
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        try{$last=Get-Content $site.journal -Tail 1 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop}catch{$last=$null}
        $latched=$site.minimum_latch -and (Test-Path -LiteralPath $site.minimum_latch) -and ([IO.File]::ReadAllText($site.minimum_latch) -ceq $site.generation)
        if(!$latched -and ($last.generation -cne $site.generation -or $last.state -notin 'fencing','guard-fenced','reopening','normal-failed','normal-changing')){throw 'No confirmed conflict fence'}
        Enter-PublicationFence $site
        if((Invoke-Witness $site 'watch') -ne 'closed'){throw 'Source closure unverified'}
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
        Write-PublicationEvent $site.journal 'reopening' $site.generation
        try{
            foreach($n in $site.backend,$site.gateway){Set-Service $n -StartupType Manual;Start-Service $n}
            if((Invoke-Witness $site 'watch') -ne 'closed'){throw 'Source closure changed'}
            Enable-NetFirewallRule -Name $site.allow | Out-Null
            Disable-NetFirewallRule -Name $site.isolation | Out-Null
            Write-PublicationEvent $site.journal 'published' $site.generation
            if($latched){Remove-Item -LiteralPath $site.minimum_latch -ErrorAction Stop}
        }catch{Enter-PublicationFence $site;throw}
    }finally{$lock.Dispose()}
}
