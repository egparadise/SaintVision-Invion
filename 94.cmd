$ErrorActionPreference = 'Stop'
$src = 'docs/vault/30_Development/Evidence/ac11-accessibility-manual-session-template-v1.json.example'
$dst = '.work/ac11-accessibility/manual-session.json'
if (-not (Test-Path -LiteralPath $src -PathType Leaf)) { throw "템플릿 파일 없음: $src" }
if (Test-Path -LiteralPath $dst) { throw "기존 기록 파일이 이미 존재해 덮어쓰기를 중단합니다: $dst" }
Copy-Item -ErrorAction Stop -LiteralPath $src -Destination $dst
