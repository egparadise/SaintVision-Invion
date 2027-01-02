& {
$ErrorActionPreference = 'Stop'
$want = '<PC3 화면의 pc5 해시 64자. PC3이 ORIGIN_NOT_YET이면 none>'
if ($want -cnotmatch '^(none|[0-9a-f]{64})$') { throw '중단: want를 고치세요' }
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
    $found += $name
  }
}
if ($want -cne 'none' -and $found -cnotcontains $want) { throw '중단: PC3의 기록에 적힌 봉인본이 이 PC에 없습니다. 다시 만들지 말고 알립니다' }
if (-not $found.Count) { 'SEALED_NOT_YET pc5' }
foreach ($name in $found) {
  if ($name -ceq $want) { $note = 'PC3의 기록과 같음' } elseif ($want -ceq 'none') { $note = 'PC3의 기록과 대조하지 않음' } else { $note = 'PC3의 기록에 없는 것. 쓰지 않음' }
  "SEALED_DONE pc5 $name $note"
}
'S8_ONCE_READ node5'
}
