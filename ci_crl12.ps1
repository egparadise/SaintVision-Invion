# Only synthetic identities, files, and network inventory.
$ErrorActionPreference='Stop'
$root=Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid())
New-Item -ItemType Directory $root|Out-Null
$cfg=@{machine='fixture';services=@('b','g');ports=@(443,9443);block_rule='block';processes=@();additional_probe="$root/check.ps1";additional_config="$root/input";crl=@{exe="$root/caddy.exe";config="$root/Caddyfile";service='FixtureCRL'}}
'fixture'|Set-Content $cfg.crl.exe
'fixture'|Set-Content $cfg.crl.config
'param($Config);@{transaction="x";ingressBlocked=$true;launchersFenced=$true;containersFenced=$true;neverPublished=$true;phase="unattempted";journalHash=("0"*64)}|ConvertTo-Json -Compress;exit 0'|Set-Content $cfg.additional_probe
$cfg.crl.exe_hash=(Get-FileHash $cfg.crl.exe).Hash
$cfg.crl.config_hash=(Get-FileHash $cfg.crl.config).Hash
$cfg.additional_sha256=(Get-FileHash $cfg.additional_probe).Hash
$cfg|ConvertTo-Json -Depth 4|Set-Content "$root/fence.json"
function Get-ItemProperty{[pscustomobject]@{MachineGuid='fixture'}}
function Get-Process{[pscustomobject]@{ProcessName='caddy';Id=25}}
function Get-CimInstance($ClassName,$Filter){
 if($ClassName -eq 'Win32_Process'){return [pscustomobject]@{ExecutablePath=$cfg.crl.exe;CommandLine=$command;ParentProcessId=24}}
 if($Filter -like '*FixtureCRL*'){return [pscustomobject]@{State='Running';ProcessId=24}}
 [pscustomobject]@{State='Stopped';ProcessId=0;StartMode='Disabled'}
}
function Get-NetTCPConnection{[pscustomobject]@{LocalPort=$port;OwningProcess=25}}
function Get-NetUDPEndpoint{}
function Get-NetFirewallProfile{[pscustomobject]@{Enabled='True'}}
function Get-NetFirewallRule{[pscustomobject]@{Enabled='True';Direction='Inbound';Action='Block';Profile='Any'}}
foreach($case in 'approved','config','port','hash'){
 $command='"'+$cfg.crl.exe+'" run --config "'+$cfg.crl.config+'" --adapter caddyfile'
 $port=80
 if($case -eq 'config'){$command+=' --resume'}
 if($case -eq 'port'){$port=443}
 if($case -eq 'hash'){'changed'|Set-Content $cfg.crl.config}
 $result=& "$PSScriptRoot/cutover-backup/target-fence.ps1" -Config "$root/fence.json"
 if($case -eq 'approved'){if(($result|ConvertFrom-Json).closed -ne $true){throw 'Approved CRL instance rejected'}}
 elseif($LASTEXITCODE -ne 2){throw "Unexpected acceptance $case"}
 Write-Output "R12_CRL $case PASS"
}
# Boundary of the automatic gate; no host memory is allocated by this check.
. "$PSScriptRoot/publication.ps1"
function Get-CimInstance{[pscustomobject]@{FreePhysicalMemory=$availableKiB}}
foreach($amount in 3327,3328){
 $availableKiB=$amount*1024
 $accepted=$true
 try{Assert-PublicationMemory}catch{$accepted=$false}
 if($accepted -ne ($amount -ge 3328)){throw 'Unexpected memory decision'}
}
'R12_MEMORY_BOUNDARY_PASS'
exit 0
