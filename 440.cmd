$b=(Resolve-Path -LiteralPath $ApprovedPackageParent -ErrorAction Stop).Path
$kh=(Resolve-Path -LiteralPath $ApprovedPinnedHosts -ErrorAction Stop).Path
if ((Get-FileHash $kh).Hash -ne 'SYNTHETIC_PIN'){throw '호스트 키 목록 불일치'}
$opt=@('-F','none','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','UpdateHostKeys=no','-o',"UserKnownHostsFile=$kh",'-i',"$env:USERPROFILE/.ssh/fixture")
$pc=$ApprovedSourceSshDestination
if ([string]::IsNullOrWhiteSpace($pc)) { throw 'Approved SSH destination required' }
ssh @opt $pc 'umask 077 && mkdir ~/cold-r7-incoming'
if ($LASTEXITCODE){throw '수신 폴더 확인'}
scp @opt -r "$b/fixture" "$b/fixture.sha256" "${pc}:cold-r7-incoming/"
if ($LASTEXITCODE){throw '전송 실패'}
