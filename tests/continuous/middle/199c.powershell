& {
$ErrorActionPreference='Stop'
$H=Join-Path $env:LOCALAPPDATA SaintVisionScreen
$Py=Join-Path $env:LOCALAPPDATA SaintVisionFieldVenv\Scripts\python.exe
$PC3=''; $Issuer=''; $Revision=''; $Web=''; $Auth=''; $Leaf=''
$Checks=@{'known_hosts'='';'nginx.exe'='';'mime.types'='';'portal-gateway.conf.template'='';'nginx.conf'=''}
if ($Checks['nginx.exe'] -cne '74889462ac1791524003f914dcc1a21c6aa257f32879417d556723a100ed0d01') {throw 'nginx.exe 1.30.9'}
if ($Checks['mime.types'] -cne '173da2ee9b08323bcfd77791e727c5f1df7f22072f65b4aa3a36d4dd9b1e2bd8') {throw 'mime.types 1.30.9'}
foreach ($n in $Checks.Keys) {
 if ($Checks[$n] -cnotmatch '^[0-9a-f]{64}$' -or (Get-FileHash -LiteralPath (Join-Path $H $n)).Hash -ne $Checks[$n]) {throw $n}
}
if (!$PC3 -or !$Issuer -or $Revision -cnotmatch '^[0-9a-f]{40}$' -or $Web -cnotmatch '^[0-9a-f]{64}$' -or $Auth -cnotmatch '^[0-9a-f]{64}$' -or $Leaf -cnotmatch '^[0-9a-f]{64}$') {throw '승인 값 확인'}
& $Py -IB "$H\screen_setup.py" seal $PC3 $Issuer $Revision $Web $Auth $Leaf
$rc=$LASTEXITCODE
if ($rc -ne 0) {throw '자료 불일치'}
& $Py -IB -c 'import sys; print(sys._base_executable)'
$rc=$LASTEXITCODE
if ($rc -ne 0) {throw 'CPython 확인'}
}
