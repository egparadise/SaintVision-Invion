$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $ApprovedServiceDirectory -PathType Container)) { throw "대상 폴더 없음: $ApprovedServiceDirectory" }
$files = @('target-fence.ps1','target-additional.ps1')
foreach ($f in $files) {
    $src = Join-Path '.\cutover-backup' $f
    $dst = Join-Path $ApprovedServiceDirectory $f
    if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { throw "원본 파일 없음: $src" }
    if (Test-Path -LiteralPath $dst) { throw "기존 파일이 이미 존재해 덮어쓰기를 중단합니다: $dst" }
}
foreach ($f in $files) {
    Copy-Item -ErrorAction Stop -LiteralPath (Join-Path '.\cutover-backup' $f) -Destination $ApprovedServiceDirectory
}
