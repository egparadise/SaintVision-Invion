param(
  [int]$MinFreeMiB = 3328
)

$ErrorActionPreference = 'Stop'
$os = Get-CimInstance Win32_OperatingSystem
$freeMiB = [math]::Floor($os.FreePhysicalMemory / 1024)
$services = Get-Service SaintVisionIdP, SaintVisionIdPGateway
$listeners = Get-NetTCPConnection -State Listen |
  Where-Object { $_.LocalPort -in 443, 9443 } |
  ForEach-Object {
    $process = Get-Process -Id $_.OwningProcess
    [ordered]@{
      port = $_.LocalPort
      address = $_.LocalAddress
      processId = $_.OwningProcess
      processName = $process.ProcessName
    }
  }
$report = [ordered]@{
  schemaVersion = 'role-release-pc5-preflight:1'
  dataClass = 'synthetic-check'
  freeMiB = $freeMiB
  requiredFreeMiB = $MinFreeMiB
  services = @($services | ForEach-Object { [ordered]@{ name = $_.Name; status = $_.Status.ToString() } })
  listeners = @($listeners)
  ready = ($freeMiB -ge $MinFreeMiB -and @($services | Where-Object Status -ne 'Running').Count -eq 0)
  operationalAcceptance = $false
}
$report | ConvertTo-Json -Depth 5
if (-not $report.ready) { exit 1 }
