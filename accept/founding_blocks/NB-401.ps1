& {
$ErrorActionPreference = 'Stop'
$step = '<make, add, paste, check 중 하나>'
$src = '<add면 넣을 파일의 절대 경로. 나머지는 none>'
$name = '<add와 paste면 장별 표의 이름. 나머지는 none>'
if (($step + $src + $name) -match '[<>"]' -or $step -cnotmatch '^(make|add|paste|check)$' -or (($step -ceq 'add') -eq ($src -ceq 'none')) -or (($step -cmatch '^(add|paste)$') -ne ($name -cmatch '^D[1-9]-[a-z0-9][a-z0-9.-]{2,80}$')) -or ($step -cmatch '^(make|check)$' -and $name -cne 'none')) { throw '중단: step에 맞는 칸만 적습니다' }
$id = [Security.Principal.WindowsIdentity]::GetCurrent(); $sid = $id.User.Value
if ($id.Owner.Value -ne $sid -or (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw '중단: 관리자 창이 아닌 일반 창에서 합니다' }
$root = 'D:\SaintVision-Private-Evidence-825de23c'; $list = Join-Path $root 'SHA256SUMS'
$disk = New-Object IO.DriveInfo 'D'
if (!$disk.IsReady -or $disk.DriveType -ne 'Fixed' -or $disk.DriveFormat -ne 'NTFS') { throw '중단: D가 이 PC의 NTFS 디스크가 아닙니다' }
$own = New-Object Security.AccessControl.DirectorySecurity; $own.SetSecurityDescriptorSddlForm("O:${sid}D:P(A;OICI;FA;;;$sid)")
if ($step -ceq 'make' -and !(Test-Path -LiteralPath $root)) { [void][IO.Directory]::CreateDirectory($root, $own) }
if (!(Test-Path -LiteralPath $root -PathType Container)) { throw '중단: 폴더가 없습니다. step=make를 먼저 합니다' }
function Get-Evidence {
  $have = @{}
  foreach ($item in @(Get-Item -LiteralPath $root -Force) + @(Get-ChildItem -LiteralPath $root -Recurse -Force)) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "중단: 링크가 있습니다: $($item.FullName)" }
    $acl = $item.GetAccessControl(); $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid -or !$rules.Count -or @($rules | Where-Object { $_.IdentityReference.Value -ne $sid -or $_.AccessControlType -ne 'Allow' }).Count) { throw "중단: 소유자만 읽는 것이 아닙니다: $($item.FullName)" }
    if (!$item.PSIsContainer -and $item.FullName -ne $list) { $have[$item.FullName.Substring($root.Length + 1).Replace('\', '/')] = (Get-FileHash -Algorithm SHA256 -LiteralPath $item.FullName).Hash.ToLower() }
  }
  $have
}
function Get-Listed {
  $want = @{}
  foreach ($row in [IO.File]::ReadAllLines($list)) {
    if ($row -cnotmatch '^([0-9a-f]{64})  (\S+)$' -or $want.ContainsKey($Matches[2])) { throw '중단: SHA256SUMS의 모양이 다릅니다' }
    $want[$Matches[2]] = $Matches[1]
  }
  $want
}
function Compare-Evidence($have, $want) {
  $bad = @(@($have.Keys) + @($want.Keys) | Sort-Object -Unique | Where-Object { $have[$_] -cne $want[$_] })
  if ($bad.Count) { throw "중단: 목록과 다른 파일이 있습니다. 지우거나 고치지 말고 알립니다: $($bad -join ', ')" }
}
function Save-New($path, [byte[]]$data) {
  $f = New-Object IO.FileStream $path, 'CreateNew', 'Write', 'None'
  try { $f.Write($data, 0, $data.Length); $f.Flush($true) } finally { $f.Dispose() }
}
$have = Get-Evidence
if ($step -ceq 'make' -and !$have.Count -and !(Test-Path -LiteralPath $list)) { Save-New $list ([byte[]]@()) }
if (!(Test-Path -LiteralPath $list -PathType Leaf)) { throw '중단: SHA256SUMS가 없습니다. 새로 만들지 말고 알립니다' }
$want = Get-Listed
if ($step -cmatch '^(add|paste)$') {
  if ($step -ceq 'add') {
    if (![IO.Path]::IsPathRooted($src) -or !(Test-Path -LiteralPath $src -PathType Leaf)) { throw '중단: 넣을 파일이 없습니다' }
    $data = [IO.File]::ReadAllBytes($src)
  } else { $data = (New-Object Text.UTF8Encoding $false).GetBytes([string](Get-Clipboard -Raw)) }
  if (!$data.Length) { throw '중단: 넣을 글이 비었습니다' }
  foreach ($as in [Text.Encoding]::UTF8, [Text.Encoding]::Unicode) {
    if ($as.GetString($data) -match '-----BEGIN [A-Z0-9 ]*PRIVATE KEY|AGE-SECRET-KEY-1|eyJ[\w-]{8,}\.eyJ[\w-]{8,}\.|://[^\s:/@]+:[^\s/@]+@|["'']?\b(password|passwd|client_secret|access_token|refresh_token|id_token)["'']?\s*[:=]\s*["'']?[^\s"'',}]{8,}') { throw '중단: 키, 암호, 토큰으로 보이는 글이 있습니다. 넣지 않았습니다' }
  }
  $sha = [Security.Cryptography.SHA256]::Create(); $digest = ([BitConverter]::ToString($sha.ComputeHash($data))).Replace('-', '').ToLower(); $sha.Dispose()
  if (!($have[$name] -ceq $digest -and !$want.ContainsKey($name))) {
    Compare-Evidence $have $want
    if ($have.ContainsKey($name)) { throw "중단: 같은 이름이 이미 있습니다. 덮지 않습니다: $name" }
    Save-New (Join-Path $root $name) $data
  }
  [IO.File]::AppendAllText($list, "$digest  $name`n"); $have = Get-Evidence; $want = Get-Listed
}
Compare-Evidence $have $want
if ($step -cmatch '^(add|paste)$') { "EVIDENCE_ADDED $name $($want[$name])" }
"EVIDENCE_OK PC5 $($have.Count)"
}
