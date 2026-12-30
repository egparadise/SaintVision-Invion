# Independent protection: this config and the recovery latch are outside the publication journal.
function Notify-Minimum($c,[string]$reason){
    $manual='Check both source hosts: sudo python3 -B /opt/idp-cutover/writer_probe.py /etc/idp-cutover/writer.json'
    & eventcreate.exe /T WARNING /ID 913 /L APPLICATION /D "$reason. $manual" | Out-Null
    try{
        if((Get-FileHash -LiteralPath $c.owner_alert).Hash -ne $c.owner_alert_hash){throw 'Notifier identity'}
        & $c.owner_alert $c.generation $reason | Out-Null
        if($LASTEXITCODE){throw 'Notification delivery'}
    }catch{Write-Warning 'Independent remote alert unavailable; PC4 heartbeat check required'}
    & msg.exe '*' /TIME:30 "$reason. $manual" | Out-Null
}
function Minimum-Read($c){
    $unknown=$false
    foreach($hostAlias in $c.hosts){
        try{
            $reply=& ssh.exe -T -F $c.ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=4 -o ServerAliveInterval=3 -o ServerAliveCountMax=1 $hostAlias writer
            if($LASTEXITCODE -ne 0){throw 'transport'}
            $v=$reply|ConvertFrom-Json
            if($v.machine -cne $c.machines.$hostAlias -or !$v.machine){throw 'identity'}
            if($v.writer -ceq 'active'){return 'active'}
            if($v.writer -cne 'closed'){$unknown=$true}
        }catch{$unknown=$true}
    }
    if($unknown){return 'unknown'}
    return 'closed'
}
function Minimum-Tick($c,[bool]$wrapperFailed){
    if(@($c.hosts|Sort-Object -Unique).Count -ne 2 -or (Get-FileHash $c.ssh_config).Hash -ne $c.ssh_hash){throw 'Independent host configuration'}
    $now=[datetimeoffset]::UtcNow
    $lock=[IO.File]::Open($c.lock,'OpenOrCreate','ReadWrite','None')
    try{
        $s=Minimum-Read $c
        if($s -eq 'active'){
            # The marker survives reboot even when the publication journal is unreadable.
            try{[IO.File]::WriteAllText($c.latch,$c.generation)}finally{
                try{Enable-NetFirewallRule -Name $c.isolation -ErrorAction Stop | Out-Null}
                finally{
                    $fail=@()
                    foreach($op in @({Disable-NetFirewallRule -Name $c.allow -ErrorAction Stop|Out-Null},{Set-Service $c.gateway -StartupType Disabled},{Set-Service $c.backend -StartupType Disabled},{Stop-Service $c.gateway},{Stop-Service $c.backend})){
                        try{&$op}catch{$fail+='x'}
                    }
                    Notify-Minimum $c 'WRITER_CONFIRMED'
                    if($fail.Count){throw 'Incomplete containment'}
                }
            }
        }elseif($s -eq 'unknown' -or $wrapperFailed){
            if(!(Test-Path $c.since)){[IO.File]::WriteAllText($c.since,$now.ToString('o'))}
            Notify-Minimum $c 'GUARD_UNVERIFIED'
        }elseif(Test-Path $c.since){Remove-Item -LiteralPath $c.since}
        # PC4 checks the age of this marker through a separate, read-only restricted channel.
        [IO.File]::WriteAllText($c.pulse,(@{utc=$now.ToString('o');generation=$c.generation;writer=$s;guardFailed=$wrapperFailed}|ConvertTo-Json -Compress))
        return $s
    }finally{$lock.Dispose()}
}
