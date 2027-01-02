param([string[]]$Address)
# Extra addresses for stand-ins on a disposable machine: on an adapter with a fixed address if there is one, else on the loopback
foreach ($ip in $Address) {
    $done = $false
    foreach ($one in @(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.PrefixOrigin -eq 'Manual' -and $_.IPAddress -notmatch '^(127|169)\.' } | ForEach-Object InterfaceIndex) + 1) {
        foreach ($mask in '255.255.255.0', '255.255.255.255') {
            & netsh.exe interface ipv4 add address "name=$one" "address=$ip" "mask=$mask" store=active | Out-String | ForEach-Object { if ($_.Trim()) { "  interface ${one}: $($_.Trim())" } }
            for ($i = 0; $i -lt 20 -and -not $done; $i++) { $done = [bool](Get-NetIPAddress -IPAddress $ip -ErrorAction SilentlyContinue | Where-Object AddressState -eq 'Preferred'); if (-not $done) { if (-not (Get-NetIPAddress -IPAddress $ip -ErrorAction SilentlyContinue)) { break }; Start-Sleep -Milliseconds 500 } }
            if ($done) { break }
        }
        if ($done) { break }
    }
    if (-not $done) { throw "no test address $ip" }
    "test address $ip on interface $one"
}
