<#
PC5 24시간 관측의 준비를 한 번에 한다. 관측은 시작하지 않는다. 사용자가 PC5 관리자 PowerShell에서 직접 실행한다.
  1. 채운 사전 등록 사본의 해시를 대조한다
  2. 관리자만 바꿀 수 있는 64비트 Python 3.14가 등록한 판과 같은지 본다. 없고 -Installer를 주면 서명을 확인해 모든 사용자용으로 설치한다
  3. 대상과 조회 설정, CA를 사전 등록의 해시와 대조하고, 창설한 다섯 노드와 같은지 화면에 보여 준다
  4. 조회 계정의 비밀값을 화면에서 받아 관측 계정만 읽는 파일에 둔다
  5. 제품의 등록 명령을 부르고, 제품의 검사로 설정 두 파일을 다시 본다
도중에 멈췄으면 같은 명령으로 이어 간다. 이미 있는 것이 다르면 덮어쓰지 않고 멈춘다.
#>
#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory)][string]$Registration,
    [Parameter(Mandatory)][string]$Sha,
    [Parameter(Mandatory)][string]$Copy,
    [string]$Python = (Join-Path $env:ProgramFiles 'SaintVisionPython314\python.exe'),
    [string]$Installer,
    [string]$Relay = (Join-Path $env:USERPROFILE 'SaintVisionIssuance\relay.json')
)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:ProgramData 'SaintVisionObserver'
$service = Join-Path $env:SystemRoot 'ServiceProfiles\LocalService'
$secretFolder = Join-Path $service 'SaintVisionObserver'
$secret = Join-Path $secretFolder 'client-secret'
$trusted = 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
function Stop-Here($Text) { throw "중단: $Text" }
function Get-Sha($Path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower() }
function Get-Row($Name) {
    $row = @($doc -split "`n" | Where-Object { $_.StartsWith("| $Name") })
    if ($row.Count -ne 1) { Stop-Here "사전 등록 사본에 '$Name' 줄이 하나가 아닙니다" }
    ($row[0] -split '\|')[2].Trim().Trim('`')
}
function Test-AdminOnly($Path) { # 드라이브 뿌리까지 올라가며 관리자 말고 바꿀 수 있는 사람이 없는지 본다
    $change = [Security.AccessControl.FileSystemRights]'WriteData,AppendData,Delete,DeleteSubdirectoriesAndFiles,ChangePermissions,TakeOwnership'
    for ($p = $Path; $p; $p = Split-Path $p) {
        $acl = Get-Acl -LiteralPath $p
        if ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Here "연결된 경로입니다: $p" }
        $isRoot = -not (Split-Path $p)
        if (-not $isRoot -and $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) { Stop-Here "관리자 소유가 아닙니다: $p" }
        foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
            if ($rule.AccessControlType -ne 'Allow' -or $rule.IdentityReference.Value -in ($trusted + 'S-1-3-0')) { continue }
            if ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) { continue }
            # 드라이브 뿌리에는 보통 사용자가 새 폴더를 만들 수 있다. 그 아래 폴더가 관리자 것이면 바꾸지 못한다
            $mask = if ($isRoot) { [Security.AccessControl.FileSystemRights]'DeleteSubdirectoriesAndFiles,ChangePermissions,TakeOwnership' } else { $change }
            if ($rule.FileSystemRights -band $mask) { Stop-Here "일반 사용자가 바꿀 수 있는 경로입니다: $p" }
        }
    }
}
function Read-Config($Name) { # 배포 사본의 파일. 사전 등록의 해시와 같고 BOM이 없어야 한다
    $path = Join-Path $Copy "fieldtrial\observer-$Name"
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Stop-Here "파일이 없습니다: $path" }
    if ((Get-Sha $path) -cne (Get-Row "$Name의 SHA-256")) { Stop-Here "$Name이 사전 등록의 해시와 다릅니다" }
    $bytes = [IO.File]::ReadAllBytes($path)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB) { Stop-Here "$Name에 BOM이 있습니다. 다시 만들고 사전 등록도 고칩니다" }
    , $bytes
}
function Write-New($Path, [byte[]]$Bytes) {
    if (Test-Path -LiteralPath $Path) {
        if ([Convert]::ToBase64String([IO.File]::ReadAllBytes($Path)) -cne [Convert]::ToBase64String($Bytes)) { Stop-Here "다른 내용이 이미 있습니다: $Path" }
        return
    }
    $stream = [IO.File]::Open($Path, 'CreateNew'); try { $stream.Write($Bytes, 0, $Bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}

# 1. 사전 등록
if ($Sha -cnotmatch '^[0-9a-f]{64}$' -or ($Registration + $Copy + $Python) -match '[<>]') { Stop-Here '빈칸을 확인하세요' }
if ((Get-Sha $Registration) -cne $Sha) { Stop-Here '사전 등록 사본이 승인된 것과 다릅니다' }
$doc = [IO.File]::ReadAllText($Registration, [Text.Encoding]::UTF8) -replace "`r", ''
if ($doc.Contains('<확정 뒤 채움')) { Stop-Here '사전 등록 사본에 빈칸이 남아 있습니다' }
$version = Get-Row 'Python 판'; $alias = Get-Row '자기 관측 별칭'
if ($version -cnotmatch '^3\.14\.[0-9]+$') { Stop-Here '사전 등록의 Python이 3.14가 아닙니다' }

# 2. Python
if (-not [IO.Path]::IsPathRooted($Python)) { Stop-Here 'Python은 절대 경로로 적습니다' }
if (-not (Test-Path -LiteralPath $Python)) {
    if (-not $Installer) { Stop-Here "관측용 Python이 없습니다: $Python. 내려받은 설치 파일을 -Installer로 주세요" }
    # 같은 3.14가 모든 사용자용으로 다른 곳에 있으면 설치 파일이 그것을 건드린다. 사용자별 설치는 상관없다
    $other = (Get-Item -LiteralPath 'HKLM:\SOFTWARE\Python\PythonCore\3.14\InstallPath' -ErrorAction SilentlyContinue)
    if ($other) { Stop-Here "모든 사용자용 Python 3.14가 이미 다른 곳에 있습니다: $($other.GetValue('')). 바꾸지 않고 멈춥니다. 알려 주세요" }
    $sign = Get-AuthenticodeSignature -LiteralPath $Installer
    if ($sign.Status -ne 'Valid' -or $sign.SignerCertificate.Subject -notmatch '(^|, )O=Python Software Foundation(,|$)') { Stop-Here '설치 파일의 서명이 Python Software Foundation의 것이 아닙니다' }
    # 설치 파일의 셋째 숫자는 판 번호이거나, 판 번호에 1000을 곱해 빌드 번호를 더한 값이다
    $made = [version](Get-Item -LiteralPath $Installer).VersionInfo.ProductVersion; $want = [int]$version.Split('.')[2]
    if ($made.Major -ne 3 -or $made.Minor -ne 14 -or ($made.Build -ne $want -and [math]::Floor($made.Build / 1000) -ne $want)) { Stop-Here "설치 파일이 등록한 판 $version 이 아닙니다" }
    "관측용 Python $version 을 설치합니다: $(Split-Path $Python)"
    $done = Start-Process -FilePath $Installer -Wait -PassThru -ArgumentList '/quiet', 'InstallAllUsers=1', "TargetDir=`"$(Split-Path $Python)`"", 'PrependPath=0', 'AssociateFiles=0', 'Shortcuts=0', 'Include_launcher=0', 'Include_test=0', 'Include_doc=0', 'Include_tcltk=0'
    if ($done.ExitCode -ne 0 -or -not (Test-Path -LiteralPath $Python)) { Stop-Here "Python을 설치하지 못했습니다($($done.ExitCode))" }
}
Test-AdminOnly $Python
$seen = & $Python -I -B -c "import platform,sys; print(platform.python_implementation(), platform.python_version(), sys.maxsize > 2**32)"
if ($LASTEXITCODE -or $seen -cne "CPython $version True") { Stop-Here "등록한 64비트 Python $version 이 아닙니다: $seen" }

# 3. 대상과 조회 설정
$targetsRaw = Read-Config 'targets.json'; $readerRaw = Read-Config 'reader.json'; $caRaw = Read-Config 'ca.pem'
$targets = [Text.Encoding]::UTF8.GetString($targetsRaw) | ConvertFrom-Json
$reader = [Text.Encoding]::UTF8.GetString($readerRaw) | ConvertFrom-Json
$ca = Join-Path $root 'ca.pem'
if ($reader.clientSecretFile -cne $secret) { Stop-Here "reader.json의 clientSecretFile은 $secret 이어야 합니다" }
if ($reader.caFile -cne $ca -or $targets.service.caFile -cne $ca) { Stop-Here "두 설정의 caFile은 $ca 이어야 합니다" }
if ([Text.Encoding]::ASCII.GetString($caRaw) -notmatch 'BEGIN CERTIFICATE' -or [Text.Encoding]::ASCII.GetString($caRaw) -match 'PRIVATE KEY') { Stop-Here 'CA 파일에 공개 인증서만 있어야 합니다' }
$fleet = (Get-Content -LiteralPath $Relay -Raw | ConvertFrom-Json).nodes
$want = @($fleet.PSObject.Properties | ForEach-Object { $_.Value } | Sort-Object)
$have = @($reader.nodes.PSObject.Properties | ForEach-Object { $_.Value } | Sort-Object)
if ($want.Count -ne 5 -or ($want -join ' ') -cne ($have -join ' ')) { Stop-Here 'reader.json의 노드가 창설한 다섯 노드와 다릅니다' }
''; "관측할 프로젝트: $($reader.projectId)"; "자기 관측 별칭: $alias"
foreach ($t in $targets.targets) {
    $node = $reader.nodes.($t.alias); $slot = ($fleet.PSObject.Properties | Where-Object { $_.Value -ceq $node }).Name
    "  $($t.alias)  $slot  $node  $($t.host):$($t.port)$(if ($t.coLocatedWithControlPlane) { '  서버 겸임' })"
}
if ((Read-Host '프로젝트와 다섯 줄이 승인 기록과 같으면 MATCH를 적으세요') -cne 'MATCH') { Stop-Here '설정을 놓지 않았습니다' }

# 4. 제품의 등록. 이미 이 명령으로 등록했으면 그대로 둔다
$task = Get-ScheduledTask -TaskPath '\' | Where-Object TaskName -eq 'SaintVisionObserver'
$product = Join-Path $Copy 'deploy\release\pc5-observer.ps1'
if (-not $task) {
    if ((Get-Sha $product) -cne (Get-Row '`deploy/release/pc5-observer.ps1`의 SHA-256')) { Stop-Here 'pc5-observer.ps1이 사전 등록의 해시와 다릅니다' }
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $product Register -Python $Python
    if ($LASTEXITCODE) { Stop-Here '예약 작업을 등록하지 못했습니다' }
} elseif ($task.Actions[0].Execute -cne $Python) { Stop-Here '다른 Python으로 이미 등록되어 있습니다. 제품의 Remove로 지운 뒤 다시 합니다' }
Write-New (Join-Path $root 'targets.json') $targetsRaw
Write-New (Join-Path $root 'reader.json') $readerRaw
Write-New $ca $caRaw

# 5. 비밀값
if (-not (Test-Path -LiteralPath $secretFolder)) { New-Item -ItemType Directory -Path $secretFolder | Out-Null }
& icacls.exe $secretFolder /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX' | Out-Null
if ($LASTEXITCODE) { Stop-Here '비밀값 폴더의 권한을 정하지 못했습니다' }
if (-not (Test-Path -LiteralPath $secret)) {
    $typed = Read-Host '노드 조회 계정의 비밀값을 붙여 넣으세요(화면에 나오지 않습니다)' -AsSecureString
    $text = (New-Object Net.NetworkCredential '', $typed).Password.Trim()
    if ($text -cnotmatch '^[\x21-\x7E]{16,512}$') { Stop-Here '비밀값의 모양이 이상합니다. 아무것도 적지 않았습니다' }
    Write-New $secret ([Text.Encoding]::ASCII.GetBytes($text)); $text = $null
}
foreach ($rule in (Get-Acl -LiteralPath $secret).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
    if ($rule.IdentityReference.Value -notin 'S-1-5-18', 'S-1-5-32-544', 'S-1-5-19') { Stop-Here '비밀값 파일을 다른 계정이 읽을 수 있습니다' } }

# 6. 제품 자신의 검사. 관측 계정의 자리에서 읽는 것처럼 본다. 아무 데도 접속하지 않는다
$code = @'
import json, sys
from pathlib import Path
root = Path(sys.argv[1]); sys.path.insert(0, str(root))
import external_monotonic_observer as o
read = lambda n: json.loads((root / n).read_text(encoding="utf-8"))
try:
    plan = o.load_plan(read("targets.json"), local_addresses=o.local_host_addresses(), self_observed_target=None if sys.argv[2] == "-" else sys.argv[2])
    o.load_reader_config(read("reader.json"), tuple(t.alias for t in plan.targets))
except o.ObserverInputError as error:
    raise SystemExit("product check: " + str(error))
print("PRODUCT CHECK OK", len(plan.targets))
'@
$profileBefore = $env:USERPROFILE
$file = Join-Path $root 'check-config.py'; Write-New $file ([Text.Encoding]::ASCII.GetBytes($code))
try { $env:USERPROFILE = $service; $self = if ($alias -ceq '없음') { '-' } else { $alias }; $out = & $Python -I -B $file $root $self } finally { $env:USERPROFILE = $profileBefore; Remove-Item -LiteralPath $file }
if ($LASTEXITCODE -or "$out" -notmatch '^PRODUCT CHECK OK 5') { Stop-Here '제품의 검사가 설정을 거절했습니다. 위의 까닭을 보세요' }
"Python: $Python"
'OBSERVER PREPARED. 관측은 아직 시작되지 않았습니다'
