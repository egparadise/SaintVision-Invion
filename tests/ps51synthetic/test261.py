from pathlib import Path
import tempfile, subprocess, os, json, hashlib, re
here=Path(__file__).resolve().parent
source=(here/'NB-261a.ps1').read_bytes()
mock=r"""
using System;
using System.IO;
class Mock {
 static int Main(string[] a) {
   if(a[0]!="--host=npipe:////./pipe/dockerDesktopLinuxEngine") return 8;
   if(a.Length==4 && a[1]=="ps" && a[2]=="-q" && a[3]=="--no-trunc"){
     if(File.Exists("fail"))return 7;
     Console.Write(File.ReadAllText(File.Exists("second")?"end":"start"));File.WriteAllText("second","1");return 0;
   }
   if(a.Length==3 && a[1]=="inspect"){Console.Write(File.ReadAllText(a[2]));return 0;}
   return 9;
 }
}
"""
def row(ch,name,path='/bin/other',args=None):
    return dict(Id=ch*64,Name='/'+name,Path=path,Args=args or [],State=dict(Status='running',Running=True,Paused=False,Restarting=False))
node='nod_'+'1'*26
a,b=row('a','One'),row('b','two.test-2')
n=row('c','worker','/bin/inv-node',[node])
other=row('d','another','inv-node',[node])
with tempfile.TemporaryDirectory() as d:
    root=Path(d)
    exe=root/'Docker/Docker/resources/bin/docker.exe'
    exe.parent.mkdir(parents=True)
    (root/'mock.cs').write_text(mock)
    subprocess.run([os.environ['WINDIR']+r'\Microsoft.NET\Framework64\v4.0.30319\csc.exe','/nologo','/out:'+str(exe),'mock.cs'],cwd=d,check=True)
    env=dict(os.environ,ProgramFiles=d)
    count=0
    def test(rows,want=None,line='none',id='none',end=None,fail=False):
        global count
        count+=1
        for name in ['second','fail']:(root/name).unlink(missing_ok=True)
        if fail:(root/'fail').touch()
        for r in rows:(root/r['Id']).write_text(json.dumps([r]))
        ids='\n'.join(r['Id'] for r in rows)
        (root/'start').write_text(ids)
        (root/'end').write_text(ids if end is None else end)
        text=source.decode()
        for key,val in zip(re.findall(r"'<[^']+>'",text),['look' if line=='none' else 'back',line,id],strict=True):
            text=text.replace(key,"'"+val+"'")
        script=root/'trial.ps1'
        script.write_text("""$ErrorActionPreference='Stop'
$env:ProgramFiles=$PSScriptRoot
if ($PSVersionTable.PSVersion.ToString() -notlike '5.1.*' -or $env:ProgramFiles -cne $PSScriptRoot) {throw 'scope'}
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
"""+text,encoding='utf-8-sig')
        p=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(script)],env=env,cwd=d,capture_output=True,timeout=30)
        out=p.stdout.decode('utf8').strip()
        if want is None:
            assert p.returncode and not out and '중단:' in p.stderr.decode('utf8','replace'),(count,out,p.stderr[-440:])
        else:assert p.returncode==0 and out==want,(count,out,p.stderr[-650:])
        return out
    empty=test([],'PC5_OTHERS_NONE')
    morning=test([b,a],'PC5_BEFORE '+a['Id']+':One '+b['Id']+':two.test-2')
    test([],'PC5_OTHERS_BACK 0',empty)
    test([a,b],'PC5_OTHERS_BACK 2',morning)
    test([n,a,b],'PC5_OTHERS_BACK 2',morning,node)
    test([n],'PC5_OTHERS_BACK 0',empty,node)
    test([n])
    test([a,n])
    test([a],line=empty)
    test([a],line=morning)
    test([a,dict(b,Name='/TWO.test-2')],line=morning)
    test([a,b,n],line=morning)
    test([a,b,n,other],line=morning,id=node)
    test([n],line=empty,id='nod_'+'2'*26)
    test([dict(a,State=dict(a['State'],Paused=True))])
    test([a],end='')
    test([],fail=True)
    test([a],line='PC5_BEFORE '+a['Id']+':One '+a['Id']+':One')
    test([a],line='PC5_BEFORE abc:One')
    test([a],id=node)
    test([dict(a,State=dict(a['State'],Restarting=True))])
    print('NB261A_PS51_OK',count,hashlib.sha256(source).hexdigest())
