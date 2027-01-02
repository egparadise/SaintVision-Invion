"""Isolated synthetic Windows 5.1 trial. Never use a site profile."""
import base64,hashlib,json,os,re,subprocess as sp,sys,tempfile
from pathlib import Path
from datetime import datetime,timedelta,timezone
from threading import Timer
from uuid import uuid4
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization as ser

here=Path(__file__).resolve().parent
repo=here.parents[1]
def pin(b):return hashlib.sha256(b).hexdigest()
def uid():return str(uuid4())
def verify(ok,where):
    if not ok:raise RuntimeError(where)
blocks=json.loads((here/'blocks.json').read_bytes())
def render(key,values):
    item=blocks[key]
    text=item['raw']
    verify(pin(text.encode())==item['sha'],key)
    for k,v in values.items():
        verify(text.count(k)==1 and ("'" not in str(v) or k.endswith("=''")),k)
        text=text.replace(k,str(v))
    return text

def session(key,body,marker,answers=(),reject=False):
    script=home/'window.ps1'
    script.write_text("""$ErrorActionPreference='Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {throw '5.1'}
if ($HOME -cne $PSScriptRoot) {throw 'unexpected HOME'}
if ($env:USERPROFILE -cne $PSScriptRoot -or $env:LOCALAPPDATA -cne $PSScriptRoot) {throw 'scope'}
if ((New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole('Administrators')) {throw 'ordinary only'}
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
"""+body+"\nif ($LASTEXITCODE) {throw 'exit'}\n'CHAIN_END'\n",encoding='utf-8-sig')
    args=['powershell.exe','-NoProfile','-File',str(script)]
    verify(os.environ.get("GITHUB_ACTIONS")=="true" and not answers,"CI only")
    p=sp.run(args,cwd=home,env=env,capture_output=True,timeout=240)
    status=p.returncode
    out=p.stdout.decode("utf8","replace")
    if status and not reject:print(p.stderr.decode("utf8","replace")[-1400:])
    if reject:verify(status!=0 and 'CHAIN_END' not in out and marker not in out,key+' rejection')
    else:verify(status==0 and 'CHAIN_END' in out and marker in out,key+' output')
    print('PS51',key,blocks.get(key,{}).get('sha','fixture')[:8],'DENIED' if reject else 'OK',flush=True)
    return out

def early():
    session('190b',"""function docker {$global:LASTEXITCODE=0;'4:8589934592:linux'}
function Get-CimInstance {[pscustomobject]@{TotalPhysicalMemory=17179869184}}
"""+render('190b',{}),'RESOURCE node5 4:8589934592:17179869184')
    dns="""function Read-Host($msg) {if($msg -match 'IPv4'){'192.0.2.5'}else{'login.invalid'}}
Add-Type -TypeDefinition 'public static class LocalDns {public static System.Net.IPAddress[] GetHostAddresses(string s){if(s=="login.invalid")return new[]{System.Net.IPAddress.Parse("192.0.2.5")};throw new System.Net.Sockets.SocketException(11001);}}'
"""+render('200s',{}).replace('[Net.Dns]','[LocalDns]')
    session('200s',dns,'PC5_LOGIN_DNS_MATCH')
    tool=home/'pc5-d.ps1'
    tool.write_bytes(b"""param($Mode,$Job,$ApprovalHash)
$folder=Join-Path $HOME "SV-Cipher-$Job"
if ($Mode -eq 'prepare') { [IO.Directory]::CreateDirectory($folder)|Out-Null; return }
$form=Join-Path $folder 'approval.json'
if ((Get-FileHash $form).Hash -ne $ApprovalHash -or (Get-Content $form -Raw|ConvertFrom-Json).job -cne "SV-Cipher-$Job") {throw 'approval'}
if($Mode -eq 'restore' -and !(Test-Path "$folder/backup")){throw 'order'}
[IO.File]::WriteAllText("$folder/$Mode",$ApprovalHash)
""")
    pre=r"""
$pc='peer.invalid'
$opt=@('-B')
function scp.exe {
 $src=$args[-2]
 if ($src -cnotmatch '^peer\.invalid:/var/tmp/sv-cipher\.01234567/(.+)$'){throw 'source'}
 [IO.File]::WriteAllText($args[-1],$Matches[1])
 $global:LASTEXITCODE=0
}
function Read-Host($k) {
 if($k -eq 'CIPHER_FROM'){return '/var/tmp/sv-cipher.01234567'}
 if($k -match ' SHA-256$'){
   if($k -match '^(.*[.](gpg|sha256|utc)) SHA-256$'){
    return ([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($Matches[1])))).Replace('-','').ToLowerInvariant()
   }
   return (Get-FileHash $Form).Hash.ToLowerInvariant()
 }
 return "synthetic-$k"
}
"""
    for i in range(3):
        job='test-'+str(i)
        text=render('330',{'<승인한 도구 폴더 절대 경로>':home,'<새 작업명 영소문자 숫자 밑줄 붙임표 3~61자>':job})
        text=text.replace('2d66776dec634bbc18bb2d4f1a2a3c89c429efbf41939d3fc29f946fb18814b0',pin(tool.read_bytes())).replace('D:\\SV-Cipher-', '$HOME\\SV-Cipher-')
        session('330',pre+text+'\n'+'\n'.join(render(k,{}) for k in ('331.1','331.2','332.1','332.2')),'COPY_OK')
        path=home/('SV-Cipher-'+job)
        for item in ('backup','restore'):verify((path/item).read_text()==pin((path/'approval.json').read_bytes()),item)
        print('SAME_WINDOW_330_331_332',i)
        if i<2:session('200s',dns,'PC5_LOGIN_DNS_MATCH')

