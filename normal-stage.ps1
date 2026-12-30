# Dot-sourced only after hashing this file against the independently approved site file.
function Open-NormalWrites($site){
    $lock=[IO.File]::Open($site.lock,'OpenOrCreate','ReadWrite','None')
    try{
        $rows=@(Get-Content $site.journal | ForEach-Object {$_ | ConvertFrom-Json})
        if(!$rows.Count -or $rows[-1].state -ne 'published' -or @($rows|Where-Object generation -cne $site.generation).Count){throw 'Published generation required'}
        $t0=[datetimeoffset]::Parse(@($rows|Where-Object state -eq 'published')[0].utc)
        if(([datetimeoffset]::UtcNow-$t0).TotalHours -lt 24 -or (Invoke-Witness $site watch) -ne 'closed'){throw 'Waiting for 24 hours or single writer'}
        foreach($p in 'normal_probe','normal_candidate','active_config','caddy'){
            if((Get-FileHash -LiteralPath $site.$p).Hash -ne $site.($p+'_hash')){throw 'Input differs'}
        }
        if($site.active_config -ne "$env:ProgramFiles\SaintVisionIdPGateway\Caddyfile"){throw 'Gateway configuration path'}
        $nonce=[guid]::NewGuid().ToString()
        $v=& $site.normal_probe $site.generation $nonce | ConvertFrom-Json
        if($LASTEXITCODE -ne 0 -or $v.generation -cne $site.generation -or $v.nonce -cne $nonce){throw 'Approval mismatch'}
        foreach($k in 'step12Closed','latestRestoreVerified','ownerAcceptedLoss','normalRouteReviewed','clockVerified'){
            if($v.$k -isnot [bool] -or !$v.$k){throw 'Normal-write prerequisite missing'}
        }
        & $site.caddy validate --config $site.normal_candidate --adapter caddyfile | Out-Null
        if($LASTEXITCODE){throw 'Normal config invalid'}
        $backup=$site.active_config+'.freeze.'+$site.generation
        $new=$site.active_config+'.next.'+$site.generation
        if((Test-Path $backup) -or (Test-Path $new)){throw 'Inspect previous normal attempt'}
        [IO.File]::Copy($site.normal_candidate,$new,$false)
        Write-PublicationEvent $site.journal normal-changing $site.generation
        try{
            Enable-NetFirewallRule -Name $site.isolation | Out-Null
            Disable-NetFirewallRule -Name $site.allow | Out-Null
            Stop-Service $site.gateway
            [IO.File]::Replace($new,$site.active_config,$backup)
            if((Get-FileHash $site.active_config).Hash -ne $site.normal_candidate_hash){throw 'Normal bytes differ'}
            Start-Service $site.gateway
            $v=& $site.normal_probe $site.generation $nonce -VerifyListening | ConvertFrom-Json
            if($LASTEXITCODE -ne 0 -or $v.generation -cne $site.generation -or $v.nonce -cne $nonce -or $v.healthy -isnot [bool] -or !$v.healthy -or (Invoke-Witness $site watch) -ne 'closed'){throw 'Normal isolated check failed'}
            Enable-NetFirewallRule -Name $site.allow | Out-Null
            Disable-NetFirewallRule -Name $site.isolation | Out-Null
            Write-PublicationEvent $site.journal published $site.generation
        }catch{
            Enter-PublicationFence $site
            if((Test-Path $backup) -and (Get-FileHash $backup).Hash -eq $site.active_config_hash){
                [IO.File]::Replace($backup,$site.active_config,($site.active_config+'.rejected.'+[guid]::NewGuid().ToString()))
            }
            Write-PublicationEvent $site.journal normal-failed $site.generation
            throw 'Normal configuration failed; target closed, inspect latest target data'
        }
    }finally{$lock.Dispose()}
}
