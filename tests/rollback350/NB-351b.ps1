& {
$ErrorActionPreference = 'Stop'
$want = '<PC3 ORIGIN_DONE의 pc5 해시 64자. PC3이 ORIGIN_NOT_YET이면 봉인할 때 종이에 적은 값 앞에 paper:를 붙이고, 적은 값이 없으면 none>'
if ($want -cnotmatch '^(none|(paper:)?[0-9a-f]{64})$') { throw '중단: want를 고치세요' }
$paper = $want.StartsWith('paper:'); $want = $want -creplace '^paper:', ''
$folder = Join-Path $env:USERPROFILE 'SaintVisionIssuance\issuance\sealed'
$found = @()
if (Test-Path -LiteralPath $folder) {
  if ((Get-Item -LiteralPath $folder -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw '중단: 봉인 폴더가 다른 곳을 가리킵니다. 그대로 두고 알립니다' }
  foreach ($f in @(Get-ChildItem -LiteralPath $folder -Force | Where-Object { $_.Name -like '*.box' } | Sort-Object Name)) {
    if ($f.PSIsContainer -or ($f.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw ('중단: 파일이 아닌 것이 있습니다: ' + $f.Name) }
    $name = $f.Name.Substring(0, $f.Name.Length - 4)
    if ($name -cnotmatch '^[0-9a-f]{64}$' -or (Get-FileHash -Algorithm SHA256 -LiteralPath $f.FullName).Hash.ToLowerInvariant() -cne $name) { throw ('중단: 이름과 내용의 해시가 다른 봉인본입니다. 지우지 말고 알립니다: ' + $f.Name) }
    $doc = [IO.File]::ReadAllText($f.FullName) | ConvertFrom-Json
    if ($doc.format -cne 'sv-recovery-1' -or $doc.role -cne 'pc5') { throw ('중단: 다른 키의 봉인본입니다. 지우지 말고 알립니다: ' + $f.Name) }
    $id = [guid]::Empty; $size = 0; try { $size = [Convert]::FromBase64String($doc.blob).Length } catch { }
    if ((@($doc.PSObject.Properties.Name | Sort-Object) -join ' ') -cne 'blob format role tenant' -or -not [guid]::TryParseExact($doc.tenant, 'D', [ref]$id) -or $size -ne 16428) { throw ('중단: 봉인 도구가 만든 모양이 아닙니다. 지우지 말고 알립니다: ' + $f.Name) }
    $found += $name
  }
}
if ($want -cne 'none' -and $found -cnotcontains $want) { throw '중단: 적은 해시의 봉인본이 이 PC에 없습니다. 다시 만들지 말고 알립니다' }
if (-not $found.Count) { 'SEALED_NOT_YET pc5' }
$sure = $want -cne 'none' -and -not ($paper -and $found.Count -gt 1)
foreach ($name in $found) {
  if (-not $sure) { "SEALED_UNKNOWN pc5 $name" } elseif ($name -ceq $want) { "SEALED_DONE pc5 $name" } else { "SEALED_EXTRA pc5 $name" }
}
if ($found.Count -and -not $sure) { '  어느 것이 맞는지 정하지 못했습니다. 봉인, store, origin을 하지 않습니다' }
'S8_ONCE_READ node5'
}
