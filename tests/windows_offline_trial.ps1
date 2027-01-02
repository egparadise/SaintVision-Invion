$ErrorActionPreference='Stop'
$Sha=''; $Tree=''; $Source=''; $Wheels=''; $ListSha=''
$Root=Join-Path $env:USERPROFILE SaintVisionIssuance
$Dest=Join-Path $Root product
$EnvDir=Join-Path $env:LOCALAPPDATA SaintVisionFieldVenv
if ($Sha -cnotmatch '^[a-f0-9]{40}$' -or $Tree -cnotmatch '^[a-f0-9]{40}$' -or $ListSha -cnotmatch '^[a-f0-9]{64}$' -or !$Source -or !$Wheels -or !(Test-Path -LiteralPath $Root) -or (Test-Path -LiteralPath $Dest) -or (Test-Path -LiteralPath $EnvDir)) { throw '입력 또는 기존 설치 확인' }
function Invoke-CheckedField { param($Program,[string[]]$Values)
  & $Program @Values
  $r=$LASTEXITCODE
  if ($r -ne 0) { throw "실행 실패 $r" }
}
if ((Invoke-CheckedField git @('-C',$Source,'rev-parse','HEAD')) -cne $Sha -or (Invoke-CheckedField git @('-C',$Source,'rev-parse','HEAD^{tree}')) -cne $Tree -or (Invoke-CheckedField git @('-C',$Source,'status','--porcelain','--ignored','--untracked-files=all'))) { throw 'checkout' }
$List=Join-Path $Wheels SHA256SUMS
if ((Get-FileHash -LiteralPath $List).Hash -ne $ListSha) { throw '목록' }
$Have=@(Get-ChildItem -LiteralPath $Wheels -File -Force -Filter '*.whl' | ForEach-Object { (Get-FileHash -LiteralPath $_.FullName).Hash.ToLowerInvariant()+'  '+$_.Name })
if (!$Have.Count -or (Compare-Object $Have @(Get-Content -LiteralPath $List) -CaseSensitive)) { throw 'wheel' }
$ErrorActionPreference = 'Stop'
$probe = 'import struct,sys,ssl,venv,ensurepip; assert sys.implementation.name==''cpython'' and sys.version_info[:3]==(3,14,7) and struct.calcsize(''P'')==8 and sys.prefix==sys.base_prefix; print(sys.executable)'
$exe = @(& py -3.14 -I -B -S -c $probe)
$rc = $LASTEXITCODE
if ($rc -ne 0 -or $exe.Count -ne 1 -or ![IO.Path]::IsPathRooted($exe[0]) -or !(Test-Path -LiteralPath $exe[0] -PathType Leaf)) { throw '기존 CPython 3.14.7 x64 확인 실패' }
$BasePython = $exe[0]
'PY314_READY 3.14.7 x64'
Invoke-CheckedField $BasePython @('-I','-B','-m','venv',$EnvDir)
$Py=Join-Path $EnvDir Scripts\python.exe
Invoke-CheckedField $Py @('-I','-B','-c','import struct,sys;assert sys.version_info[:3]==(3,14,7) and struct.calcsize(''P'')==8 and sys.prefix!=sys.base_prefix')
New-Item -ItemType Directory -Path $Dest | Out-Null
Invoke-CheckedField git @('-C',$Source,'checkout-index','--all',('--prefix='+$Dest.Replace('\','/')+'/'))
$Copy=Join-Path $EnvDir build-control
Copy-Item -LiteralPath (Join-Path $Dest services\control-plane) -Destination $Copy -Recurse
Invoke-CheckedField $Py @('-I','-m','pip','--isolated','install','--no-index','--find-links',$Wheels,'--only-binary=:all:','-r',(Join-Path $Dest requirements-backend.txt))
Invoke-CheckedField $Py @('-I','-m','pip','--isolated','install','--no-index','--find-links',$Wheels,'--no-deps',$Copy)
Invoke-CheckedField $Py @('-I','-m','pip','check')
Invoke-CheckedField $Py @('-IB','-c','import inv,cryptography,psycopg')
Invoke-CheckedField $Py @('-B',(Join-Path $Dest tools\founding_prepare.py),'--help')
'PC5_TOOLS_READY'