function Stop-IsolatedDeployment {
    param([string]$Action, [System.Collections.Specialized.OrderedDictionary]$Services, [string[]]$Rules)
    $isolation = 'SaintVisionIdP-Isolation'
    Enable-NetFirewallRule -Name $isolation -ErrorAction Stop | Out-Null
    $block = Get-NetFirewallRule -PolicyStore ActiveStore -Name $isolation -ErrorAction Stop
    if ($block.Enabled -ne 'True' -or $block.Action -ne 'Block' -or $block.Direction -ne 'Inbound') { throw 'Isolation unverified' }
    $installedRules = @(Get-NetFirewallRule -ErrorAction Stop | Select-Object -ExpandProperty Name)
    if ($Rules[0] -in $installedRules) { Disable-NetFirewallRule -Name $Rules[0] -ErrorAction Stop | Out-Null }
    foreach ($serviceName in $Services.Keys) {
        $svc = Get-CimInstance Win32_Service -Filter "Name='$serviceName'" -ErrorAction Stop
        if (!$svc) { continue }
        if ($svc.PathName.Trim('"') -ne $Services[$serviceName]) { throw 'Unexpected service executable' }
        Set-Service -Name $serviceName -StartupType Disabled -ErrorAction Stop
        if ($svc.State -ne 'Stopped') { Stop-Service -Name $serviceName -ErrorAction Stop }
    }
    foreach ($serviceName in $Services.Keys) {
        $svc = Get-CimInstance Win32_Service -Filter "Name='$serviceName'" -ErrorAction Stop
        if ($svc -and ($svc.State -ne 'Stopped' -or $svc.StartMode -ne 'Disabled' -or $svc.PathName.Trim('"') -ne $Services[$serviceName])) { throw 'Service stop unverified' }
    }
    if (Get-NetTCPConnection -ErrorAction Stop | Where-Object { $_.State -eq 'Listen' -and $_.LocalPort -in 443,9443 }) { throw 'Listener still present' }
    if ($Action -eq 'Freeze') { return }
    foreach ($serviceName in $Services.Keys) {
        $svc = Get-CimInstance Win32_Service -Filter "Name='$serviceName'" -ErrorAction Stop
        if ($svc) {
            if ($svc.State -ne 'Stopped' -or $svc.PathName.Trim('"') -ne $Services[$serviceName]) { throw 'Unexpected service before removal' }
            $exe = $Services[$serviceName]
            if ((Get-FileHash -LiteralPath $exe -ErrorAction Stop).Hash -ne $ApprovedWrapperSHA256) { throw 'Wrapper digest mismatch' }
            Native $exe @('uninstall')
        }
    }
    foreach ($serviceName in $Services.Keys) {
        if (Get-CimInstance Win32_Service -Filter "Name='$serviceName'" -ErrorAction Stop) { throw 'Service removal unverified' }
    }
    if (Get-NetTCPConnection -ErrorAction Stop | Where-Object { $_.State -eq 'Listen' -and $_.LocalPort -in 443,9443 }) { throw 'Listener removal unverified' }
    foreach ($rule in $Rules) {
        if ($rule -in $installedRules) { Remove-NetFirewallRule -Name $rule -ErrorAction Stop }
    }
    Remove-NetFirewallRule -Name $isolation -ErrorAction Stop
}
