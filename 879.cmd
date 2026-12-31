$ErrorActionPreference = 'Stop'
$src = Join-Path $Package 'field-hook.ps1'
if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { throw "원본 파일 없음: $src" }
if (-not (Test-Path -LiteralPath $ReviewDir -PathType Container)) { throw "대상 폴더 없음: $ReviewDir" }
$names = @('owner-alert','normal-probe','recovery-probe')
foreach ($name in $names) {
    $dst = Join-Path $ReviewDir ($name + '.ps1')
    if (Test-Path -LiteralPath $dst) { throw "기존 파일이 이미 존재해 덮어쓰기를 중단합니다: $dst" }
}
foreach ($name in $names) {
    Copy-Item -ErrorAction Stop -LiteralPath $src -Destination (Join-Path $ReviewDir ($name + '.ps1'))
}
