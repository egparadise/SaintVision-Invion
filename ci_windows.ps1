# Disposable Windows runner only. Real SCM, service processes, listeners, firewall, ACLs.
$ErrorActionPreference='Stop'
$dir=$PSScriptRoot
$backend='SaintVisionIdP'
$gateway='SaintVisionIdPGateway'
$b="C:\Program Files\$backend"
$g="C:\Program Files\$gateway"
$k="$b\keycloak-26.4.7"
$review="$b\release-review"
$journal="$review\publication-fixture.jsonl"
function Hash($p){(Get-FileHash -LiteralPath $p).Hash.ToLowerInvariant()}
foreach($folder in "$b\jdk-21\bin","$b\tls","$b\logs","$g\tls","$k\bin","$k\data\h2",$review){[void][IO.Directory]::CreateDirectory($folder)}
foreach($p in "$b\$backend.xml","$g\Caddyfile","$k\bin\kc.bat","$b\tls\server-key.pem","$b\tls\fullchain.pem","$g\tls\server-key.pem","$g\tls\fullchain.pem"){[IO.File]::WriteAllText($p,'fixture')}
$db="$k\data\h2\keycloakdb.mv.db"
[IO.File]::WriteAllText($db,'candidate')
Add-Type -ReferencedAssemblies System.ServiceProcess -OutputAssembly "$b\$backend.exe" -OutputType ConsoleApplication -TypeDefinition @'
using System;
using System.Net;
using System.Net.Sockets;
using System.Diagnostics;
using System.IO;
using System.ServiceProcess;
using System.Threading;
class Fixture:ServiceBase {
    Process child;
    bool front;
    Fixture(bool f){front=f;ServiceName=f?"SaintVisionIdPGateway":"SaintVisionIdP";}
    protected override void OnStart(string[] args){
        string file=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,front?"caddy.exe":"jdk-21\\bin\\java.exe");
        child=Process.Start(new ProcessStartInfo(file,front?"front":"back"){UseShellExecute=false});
    }
    protected override void OnStop(){if(child!=null && !child.HasExited){child.Kill();child.WaitForExit();}}
    public static void Main(string[] args){
        if(args.Length==0){Run(new Fixture(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\').EndsWith("Gateway")));return;}
        bool f=args[0]=="front";var l=new TcpListener(IPAddress.Parse(f?"127.0.0.2":"127.0.0.1"),f?443:9443);l.Start();Thread.Sleep(Timeout.Infinite);
    }
}
'@
foreach($p in "$g\$gateway.exe","$g\caddy.exe","$b\jdk-21\bin\java.exe"){Copy-Item "$b\$backend.exe" $p}
foreach($pair in @(@($backend,$b),@($gateway,$g))){
    $n=$pair[0]
    & sc.exe create $n binPath= ('"'+$pair[1]+'\'+$n+'.exe"') start= demand obj= "NT SERVICE\$n"
    if($LASTEXITCODE){throw 'service create'}
    & sc.exe sidtype $n unrestricted
    if($LASTEXITCODE){throw 'service sid'}
}
. "$dir\acl.ps1"
function Sid($n){([Security.Principal.NTAccount]"NT SERVICE\$n").Translate([Security.Principal.SecurityIdentifier]).Value}
Set-PrivateTree "$b\tls" (Sid $backend) 'ReadAndExecute'
Set-PrivateTree "$g\tls" (Sid $gateway) 'ReadAndExecute'
Set-PrivateTree "$k\data" (Sid $backend) 'Modify'
foreach($pair in @(@('SaintVisionIdP-Isolation','Block'),@('SaintVisionIdP-Backend9443','Block'),@('SaintVisionIdP-LAN443','Allow'))){
    New-NetFirewallRule -Name $pair[0] -DisplayName $pair[0] -Direction Inbound -Action $pair[1] -Protocol TCP -LocalPort 443 -Profile Any | Out-Null
}
$approval=& python -B -c "from test_release_gate import GateTests; import shutil,sys; x=GateTests();x.setUp();p=x.seal();shutil.copytree(x.root,sys.argv[1],dirs_exist_ok=True);print(p)" $review
if($LASTEXITCODE){throw 'fixture evidence'}
$python=(Get-Command python.exe).Source
$guard='fixture-test-witness'
Copy-Item "$dir\guard-entry.ps1" "$b\guard-entry.ps1"
$ga=New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument ('-NoProfile -NonInteractive -File "'+$b+'\guard-entry.ps1"')
$gt=@((New-ScheduledTaskTrigger -AtStartup),(New-ScheduledTaskTrigger -Once -At ([datetime]::Now.AddMinutes(10)) -RepetitionInterval (New-TimeSpan -Minutes 1)))
Register-ScheduledTask -TaskName $guard -Action $ga -Trigger $gt -User SYSTEM | Out-Null
$xml="$review\guard.xml"
[IO.File]::WriteAllText($xml,(Export-ScheduledTask -TaskName $guard))
$ssh="$review\ssh.conf"
[IO.File]::WriteAllText($ssh,'fixture')
$site=@{purpose='final-cutover';revision=1;generation='fixture';tool=('a'*64);cipher=(Get-Content "$review\approval.json" -Raw | ConvertFrom-Json).backup;release_gate=(Hash "$dir\release_gate.py");publication_script=(Hash "$dir\publication.ps1");backend=$backend;gateway=$gateway;allow='SaintVisionIdP-LAN443';isolation='SaintVisionIdP-Isolation';lock="$review\publisher.lock";journal=$journal;ssh_config=$ssh;ssh_hash=(Hash $ssh);alias='fixture';guard_entry_hash=(Hash "$b\guard-entry.ps1");guard_task=$guard;guard_xml=$xml;guard_xml_hash=(Hash $xml)}
$site.owner_alert="$review\test-alert.ps1"
'param($generation,$reason);exit 0'|Set-Content $site.owner_alert
$site.owner_alert_hash=Hash $site.owner_alert
$site | ConvertTo-Json | Set-Content "$review\publication.json" -Encoding ascii
$values=@{ApprovedWrapperSHA256=(Hash "$b\$backend.exe");ApprovedDatabaseSHA256=(Hash $db);ApprovedGatewayConfigSHA256=(Hash "$g\Caddyfile");ReleaseApprovalSHA256=$approval;VerifierPython=$python;VerifierPythonSHA256=(Hash $python);SiteSHA256=(Hash "$review\publication.json")}
# Network boundaries use deterministic fixtures. Native service/firewall cmdlets are real.
function curl.exe { $global:LASTEXITCODE=0; '{"issuer":"https://fixture.example.invalid/realms/fixture"}' }
function ssh.exe {
    $op=$args[-1]
    if($op -eq $global:fixtureWitnessFailure){$global:LASTEXITCODE=1;return}
    $global:LASTEXITCODE=0
    if($op -eq 'watch'){if($global:fixtureActive){'CUTOVER_WATCH active'}else{'CUTOVER_WATCH closed'};return}
    'CUTOVER_PHASE '+@{attempt='attempting';success='published';watch='published';failure='publish_failed'}[$op]
}
function Run-Step($which){& "$dir\service.ps1" -Action $which @values}
function Assert-Disabled {
    foreach($n in $backend,$gateway){
        $svc=Get-CimInstance Win32_Service -Filter "Name='$n'"
        if($svc.StartMode -ne 'Disabled' -or $svc.State -ne 'Stopped'){throw 'fence failed'}
        & sc.exe start $n | Out-Null
        if($LASTEXITCODE -ne 1058){throw 'persistent start rejection missing'}
    }
}
Run-Step 'StartIsolated'
Start-Sleep -Seconds 1
Run-Step 'Publish'
Stop-Service $gateway
Stop-Service $backend
Run-Step 'Guard'
$global:fixtureWitnessFailure='watch'
Run-Step 'Guard'
if((Get-Service $gateway).Status -ne 'Running'){throw 'Remote loss interrupted login'}
$global:fixtureWitnessFailure=''
$global:fixtureActive=$true
Run-Step 'Guard'
Assert-Disabled
# New fixture generation: restore original candidate, retain previous journal as evidence.
Move-Item $journal "$review\completed-fixture.jsonl"
$global:fixtureWitnessFailure='success'
Run-Step 'StartIsolated'
Start-Sleep -Seconds 1
try{Run-Step 'Publish';throw 'unexpected'}catch{if($_.Exception.Message -eq 'unexpected'){throw}}
Assert-Disabled
if((Get-Content $journal -Tail 1 | ConvertFrom-Json).state -ne 'failed'){throw 'missing failure'}
'WINDOWS_NATIVE_SERVICE_PUBLISH_RESTART_FAILURE_GUARD_PASS'

exit 0
