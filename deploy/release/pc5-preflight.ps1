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
  if ($name -eq 'SaintVisionObserver') {
    $status = 'Missing'
    try {
      $task = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop
      $status = 'NotRunning'
      if ($task.Description -eq 'SaintVision PC5 external-monotonic-v1 managed task' -and $task.State -eq 'Running') {
        $root = Join-Path $env:ProgramData $name
        $request = Get-Content "$root\request.json" -Raw | ConvertFrom-Json
        if ($request.id -cmatch '^[a-f0-9]{32}$' -and $request.candidate -cmatch '^[a-f0-9]{40}$' -and $request.approved -eq $true) {
          $folder = Join-Path "$root\windows" $request.id
          $window = Get-Content "$folder\status.json" -Raw | ConvertFrom-Json
          $samples = Get-Item -LiteralPath "$folder\$($request.candidate).samples.jsonl"
          if ($window.state -eq 'Running' -and $samples.Length -gt 0) { $status = 'Running' }
        }
      }
    } catch { $status = 'Missing' }
    [ordered]@{ name = $name; status = $status }
    return
  }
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
