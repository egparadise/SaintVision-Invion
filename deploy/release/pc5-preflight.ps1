param(
  [int]$MinFreeMiB = 3328,
  [string[]]$RequiredServices = @('SaintVisionIdP', 'SaintVisionIdPGateway', 'SaintVisionObserver'),
  [string]$CrlBaseUrl = 'http://127.0.0.1/crl'
)

$ErrorActionPreference = 'Stop'
$os = Get-CimInstance Win32_OperatingSystem
$freeMiB = [math]::Floor($os.FreePhysicalMemory / 1024)
$installed = @(Get-Service -Name $RequiredServices -ErrorAction SilentlyContinue)
$services = @($RequiredServices | ForEach-Object {
  $name = $_
  $service = $installed | Where-Object Name -eq $name | Select-Object -First 1
  [ordered]@{ name = $name; status = $(if ($null -eq $service) { 'Missing' } else { $service.Status.ToString() }) }
})
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
  Where-Object { $_.LocalPort -in 80, 443, 9443 } |
  ForEach-Object {
    $process = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue
    [ordered]@{
      port = $_.LocalPort
      address = $_.LocalAddress
      processId = $_.OwningProcess
      processName = $(if ($null -eq $process) { 'Unknown' } else { $process.ProcessName })
    }
  })
$crlFiles = @('sv-https-root-g2.crl', 'sv-https-issuing-g2.crl', 'sv-https-crls-g2.pem')
$crls = @($crlFiles | ForEach-Object {
  $name = $_
  $status = 0
  try {
    $response = Invoke-WebRequest -Uri ($CrlBaseUrl.TrimEnd('/') + '/' + $name) -TimeoutSec 5 -UseBasicParsing
    $status = [int]$response.StatusCode
  } catch {
    $status = 0
  }
  [ordered]@{ name = $name; httpStatus = $status; available = ($status -eq 200) }
})
$missingServices = @($services | Where-Object status -ne 'Running').Count
$missingListeners = @(80, 443, 9443 | Where-Object { $port = $_; -not ($listeners | Where-Object port -eq $port) }).Count
$missingCrls = @($crls | Where-Object available -ne $true).Count
$report = [ordered]@{
  schemaVersion = 'role-release-pc5-preflight:2'
  dataClass = 'synthetic-check'
  freeMiB = $freeMiB
  requiredFreeMiB = $MinFreeMiB
  services = $services
  listeners = $listeners
  crls = $crls
  crlVerificationCommand = 'crls.py verify (approved login-14 owner procedure; HTTP availability alone is not revocation acceptance)'
  ready = ($freeMiB -ge $MinFreeMiB -and $missingServices -eq 0 -and $missingListeners -eq 0 -and $missingCrls -eq 0)
  operationalAcceptance = $false
}
$report | ConvertTo-Json -Depth 5
if (-not $report.ready) { exit 1 }
