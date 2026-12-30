param([Parameter(Mandatory)][string]$Config,[switch]$CurrentOnly)
$ErrorActionPreference='Stop'
try{
    $c=Get-Content -Raw -LiteralPath $Config | ConvertFrom-Json
    $dir=Get-Item -LiteralPath $c.journalDirectory
    $enrol=Get-Item -LiteralPath $c.enrolment
    if((Get-FileHash -LiteralPath $enrol.FullName).Hash -ne $c.enrolmentHash -or
      (Get-Content -LiteralPath $enrol.FullName -Raw | ConvertFrom-Json).generation -ne $c.transaction){throw 'enrolment'}
    $journals=@(Get-ChildItem -LiteralPath $dir.FullName -Force -ErrorAction Stop | Where-Object Name -eq "publication-$($c.transaction).jsonl")
    $phase="unattempted"
    $journalHash=("0"*64)
    if($journals.Count -and !$CurrentOnly){
        $rows=@(Get-Content -LiteralPath $journals[0].FullName | ForEach-Object {$_ | ConvertFrom-Json})
        if($rows.Count -ne 2 -or $rows[0].state -cne 'attempting' -or $rows[1].state -cne 'failed' -or
            @($rows|Where-Object {$_.generation -cne $c.transaction}).Count){throw 'Exposure possible'}
        $phase='failed-before-opening'
        $journalHash=(Get-FileHash $journals[0].FullName).Hash.ToLowerInvariant()
    }
    foreach($name in $c.launchTasks){
        $task=Get-ScheduledTask -TaskName $name
        if($task.State -ne 'Disabled'){throw 'Launcher enabled'}
    }
    $inventory=Get-Content $c.containerInventory -Raw | ConvertFrom-Json
    $engine=& docker info -f '{{.ID}}'
    if($LASTEXITCODE -ne 0 -or !$engine -or $engine -ne $inventory.engine){throw 'Docker engine identity'}
    $ids=@(& docker ps -aq --no-trunc)
    if($LASTEXITCODE -ne 0){throw 'Docker inventory unavailable'}
    $expected=@($inventory.containers | Where-Object {$_})
    if($ids.Count -ne $expected.Count){throw 'Inventory drift'}
    foreach($id in $ids){
        $entry=@($expected | Where-Object id -eq $id)
        if($entry.Count -ne 1 -or $entry[0].login -isnot [bool]){throw 'Unapproved container'}
        $facts=(& docker inspect -f '{{.Image}} {{.State.Status}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}}' $id) -split ' '
        if($LASTEXITCODE -ne 0 -or $facts.Count -ne 4 -or $facts[0] -ne $entry[0].image){throw 'Image or state unknown'}
        if($entry[0].login -and ($facts[1] -ne 'exited' -or $facts[2] -ne '0' -or $facts[3] -ne 'no')){throw 'Docker login server available'}
    }
    $rule=Get-NetFirewallRule -PolicyStore ActiveStore -Name $c.blockRule
    $ports=$rule | Get-NetFirewallPortFilter
    $addresses=$rule | Get-NetFirewallAddressFilter
    if($rule.Enabled -ne 'True' -or $rule.Action -ne 'Block' -or $rule.Direction -ne 'Inbound' -or
       $ports.Protocol -notin 'TCP','Any' -or $addresses.RemoteAddress -ne 'Any' -or
       $addresses.LocalAddress -notcontains $c.publicAddress -or $ports.LocalPort -notcontains '443'){throw 'Ingress scope'}
    if($CurrentOnly){
        @{transaction=$c.transaction;currentIngressBlocked=$true;currentLaunchersFenced=$true;currentContainersFenced=$true}|ConvertTo-Json -Compress
        return
    }
    @{transaction=$c.transaction;ingressBlocked=$true;launchersFenced=$true;containersFenced=$true;neverPublished=$true;phase=$phase;journalHash=$journalHash} | ConvertTo-Json -Compress
}catch{[Console]::Error.WriteLine('INDEPENDENT_TARGET_STATE_UNKNOWN');exit 2}

