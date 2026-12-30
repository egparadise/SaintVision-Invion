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
            Enter-PublicationFence $site
            throw 'Missing publication journal; target fenced'
        }
        return
    }
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        try{
            $last=(Get-Content -LiteralPath $site.journal -Tail 1 | ConvertFrom-Json)
            if($last.state -ne 'published' -or $last.generation -ne $site.generation){throw 'ambiguous publication'}
            Invoke-Witness $site 'watch'
            foreach($n in $site.backend,$site.gateway){
                $svc=Get-Service $n -ErrorAction Stop
                if($svc.Status -eq 'Stopped'){Start-Service $n -ErrorAction Stop}
                elseif($svc.Status -ne 'Running'){throw 'Uncertain service state'}
            }
        }catch{
            Enter-PublicationFence $site
            Write-PublicationEvent $site.journal 'guard-fenced' $site.generation
            throw 'Target fenced; owner action required'
        }
    }finally{$lock.Dispose()}
}

