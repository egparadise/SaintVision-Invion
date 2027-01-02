"""Preview and apply an externally approved set of new Ubuntu packages."""
import hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

def need(ok, reason):
    if not ok:
        raise SystemExit("STOP: "+reason)

def run(*args):
    return subprocess.check_output(args, text=True, stdin=subprocess.DEVNULL)

role, approval = sys.argv[1:3]
need(os.getuid()==0 and role in ("pc2","pc3","pc4","pc3pg"), "wrong role or user")
os.umask(0o077)
os.environ.clear()
os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C",
                  DEBIAN_FRONTEND="noninteractive", NEEDRESTART_MODE="l")
release=Path("/etc/os-release").read_text()
codename="noble" if role=="pc4" else "resolute"
need("\nID=ubuntu\n" in "\n"+release and "\nVERSION_CODENAME="+codename+"\n" in release
     and run("dpkg","--print-architecture").strip()=="amd64", "wrong Ubuntu release")
source=Path("/etc/apt/sources.list.d/ubuntu.sources")
need(source.is_file() and not source.is_symlink(), "Ubuntu source missing")
for section in re.split(r"\n\s*\n",source.read_text()):
    lines=[s for s in section.splitlines() if s.strip() and not s.startswith("#")]
    if not lines: continue
    fields=dict(s.split(": ",1) for s in lines)
    need(set(fields)<={"Types","URIs","Suites","Components","Signed-By"} and
         fields["Signed-By"]=="/usr/share/keyrings/ubuntu-archive-keyring.gpg" and
         fields["Types"]=="deb" and
         re.fullmatch(r"https?://(?:[a-z]{2}\.)?(?:archive|security)\.ubuntu\.com/ubuntu/?",fields["URIs"]) and
         set(fields["Suites"].split())<={codename+x for x in ("","-security","-updates","-backports")},
         "not an approved Ubuntu source")
need(not run("dpkg","--audit").strip(),"unconfigured packages")
pkgs={"pc2":["age","python3-venv"],"pc3":["age","python3-venv","sshfs","tmux"],
      "pc3pg":["postgresql-client-16"],"pc4":["age","postgresql-client-16","python3-pip-whl"]}[role]
def installed(name):
    return subprocess.run(["dpkg-query","-W","-f="+chr(36)+"{db:Status-Status}",name],
                          capture_output=True,text=True).stdout=="installed"
def version(path,flag,pattern):
    result=subprocess.run([path,flag],capture_output=True,text=True)
    match=re.search(pattern,result.stdout+result.stderr)
    need(result.returncode==0 and match,"executable version "+path)
    print("TOOL_OK",path,match.group(0),flush=True)

def pg_versions():
    for path in ["/usr/lib/postgresql/16/bin/pg_dump"]+["/usr/bin/"+x for x in ("psql","pg_dump","pg_dumpall","pg_restore","pg_isready")]:
        version(path,"--version",r"\(PostgreSQL\) 16\.\d+")

local=None
if role=="pc3pg":
    need(not any(p.parent.parent.name!="16" for p in Path("/usr/lib/postgresql").glob("*/bin/pg_dump")),"other PG client")
    need(not any(Path("/usr/lib/postgresql").glob("*/bin/postgres")) and not any(
        re.fullmatch(r"postgresql(?:-\d+)? installed",line)
        for line in run("dpkg-query","-W","-f="+chr(36)+"{Package} "+chr(36)+"{db:Status-Status}\\n").splitlines()),"host PG server")
    if installed("postgresql-client-16"):
        pg_versions()
        need(False,"existing PG16 requires separate provenance review")
    need(not any(os.path.lexists("/usr/bin/"+n) for n in ("psql","pg_dump","pg_dumpall","pg_restore","pg_isready"))
         and not os.path.lexists("/usr/lib/postgresql/16/bin/pg_dump"),"existing PG executable")
    local=Path(sys.argv[3])
    need(local.is_absolute() and local.resolve()==local and local.is_file()
         and all(x.stat().st_uid==0 and not x.stat().st_mode & 0o022 for x in [local,*local.parents])
         and local.stat().st_nlink==1 and local.suffix==".deb","unsafe client file")
    need(hashlib.sha256(local.read_bytes()).hexdigest()==sys.argv[4],"unsigned or changed client")
    need(run("dpkg-deb","-f",str(local),"Package").strip()=="postgresql-client-16"
         and run("dpkg-deb","-f",str(local),"Architecture").strip()=="amd64"
         and re.fullmatch(r"16\.\d+-\S*ubuntu\S*24\.04\.\d+",run("dpkg-deb","-f",str(local),"Version").strip()),"client metadata")

def check_tools():
    if role=="pc3pg":
        if installed("postgresql-client-16"): pg_versions()
        return
    version("/usr/bin/python3","--version",r"^Python "+(r"3\.12\.3\b" if role=="pc4" else r"3\.14\.4\b"))
    if installed("age"):
        for name in ("age","age-keygen"):
            version("/usr/bin/"+name,"--version",r"^v?1\.\d+\.\d+\b")
    if role=="pc3":
        version("/usr/bin/fusermount3","--version",r"version:?\s+3\.\d+")
        if installed("sshfs"): version("/usr/bin/sshfs","--version",r"SSHFS version 3\.\d+")
        if installed("tmux"): version("/usr/bin/tmux","-V",r"^tmux 3\.\d+")
    if role=="pc4" and installed("postgresql-client-16"):
        for name in ("psql","pg_dump","pg_dumpall","pg_restore","pg_isready"):
            version("/usr/bin/"+name,"--version",r"\(PostgreSQL\) 16\.\d+")
    if role=="pc4" or installed("python3-venv"):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            py=tmp+"/bin/python"
            run("/usr/bin/python3","-IB","-m","venv",*(["--without-pip"] if role=="pc4" else []),tmp)
            print("VENV_CREATED",role,flush=True)
            if role=="pc4":
                if not installed("python3-pip-whl"): return
                wheels=list(Path("/usr/share/python-wheels").glob("pip-*.whl"))
                need(len(wheels)==1 and not wheels[0].is_symlink(),"pip wheel")
                wheel=wheels[0]
                need(wheel.is_file() and wheel.resolve(strict=True)==wheel and
                     all(x.stat().st_uid==0 and not x.stat().st_mode & 0o022 for x in [wheel,*wheel.parents])
                     and run("dpkg-query","-S",str(wheel)).strip()=="python3-pip-whl: "+str(wheel),
                     "pip wheel ownership")
                w=str(wheel)
                run(py,"-IB","-c",'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("pip",run_name="__main__")',w,
                    "--isolated","install","--no-index","--no-deps",w)
                need(run(py,"-IB","-c","import pip;print(pip.__version__)").strip()=="24.0","pip release")
            run(py,"-IB","-m","pip","check")
            print("VENV_PIP_OK",role,run(py,"-IB","-m","pip","--version").split()[1],flush=True)
check_tools()
pkgs=[x for x in pkgs if not installed(x)]
if not pkgs:
    print("NO_ADDITIONS",role)
    sys.exit(0)
apt=["apt-get","-o","Dir::Etc::sourcelist="+str(source),"-o","Dir::Etc::sourceparts=-",
     "-o","Dir::Cache::pkgcache=","-o","Dir::Cache::srcpkgcache=",
     "--no-remove","--no-upgrade","--no-install-recommends"]
def plan():
    sim=run(*apt,"-s","install",*([str(local)] if local else pkgs))
    lines=sim.splitlines()
    changes=[s for s in lines if s.startswith("Inst ")]
    for s in changes: print(s,flush=True)
    need(changes and all(re.match(r"^Inst [a-z0-9.+-]+ \(",s) for s in changes)
         and not any(s.startswith(("Remv ","Purg ")) for s in lines),"upgrade or removal")
    additions={}
    for line in changes:
        name,ver=re.fullmatch(r"Inst ([a-z0-9.+-]+) \(([^ ]+) .*",line).groups()
        need(not installed(name) and name not in additions,"not a new package")
        additions[name]=ver
    need(set(pkgs)<=set(additions) and all(s.split()[1] in additions for s in lines if s.startswith("Conf ")),
         "unexpected configure action")
    if local: need(set(additions)=={"libpq5","postgresql-client-common","postgresql-client-16"},"unexpected PG dependencies")
    return additions
with tempfile.TemporaryDirectory(prefix="sv-apt-",dir="/var/tmp") as tmp:
    work=Path(tmp)
    apt.extend(["-o","Dir::Cache::archives="+tmp])
    (work/"partial").mkdir()
    additions=plan()
    exact=[str(local) if local and name=="postgresql-client-16" else name+"="+v for name,v in sorted(additions.items())]
    run(*apt,"--download-only","-y","install",*exact)
    records={}
    for deb in list(work.glob("*.deb"))+([local] if local else []):
        name=run("dpkg-deb","-f",str(deb),"Package").strip()
        ver=run("dpkg-deb","-f",str(deb),"Version").strip()
        need(name not in records and additions.get(name)==ver,"download changed")
        records[name]=[ver,hashlib.sha256(deb.read_bytes()).hexdigest()]
        ctrl=work/name
        run("dpkg-deb","-e",str(deb),str(ctrl))
        need(not re.search(r"/(?:systemd/(?:system|user)|init\.d|cron\.d)/\S",run("dpkg-deb","-c",str(deb))),"service or job in "+name)
        for script in ("preinst","postinst","prerm","postrm","triggers"):
            f=ctrl/script
            if f.exists():
                need(not re.search(rb"\b(systemctl|invoke-rc\.d|deb-systemd-invoke|service|restart|start-stop-daemon)\b",f.read_bytes()),"service action in "+name)
    need(records.keys()==additions.keys(),"incomplete download")
    digest=hashlib.sha256(json.dumps([role,codename,records],sort_keys=True).encode()).hexdigest()
    for k,v in sorted(records.items()): print(k,*v)
    if approval=="preview":
        print("CHECK_ADDITIONS",role,digest)
        sys.exit(0)
    need(approval==digest and plan()==additions,"approval mismatch")
    # APT invokes this under the package lock, before handing the files to dpkg.
    guard=work/"guard"
    guard.write_text("""#!/usr/bin/python3 -IB
import hashlib,sys,pathlib,subprocess
paths=[pathlib.Path(l.rstrip()) for l in sys.stdin]
if sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in paths)!=%r:
 print("STOP: archive mismatch",len(paths),file=sys.stderr)
 sys.exit(1)
for p in paths:
 name=subprocess.check_output(['dpkg-deb','-f',str(p),'Package'],text=True).strip()
 if subprocess.run(['dpkg-query','-W','-f='+chr(36)+'{db:Status-Status}',name],capture_output=True,text=True).stdout=='installed': sys.exit(1)
"""%sorted(r[1] for r in records.values()))
    guard.chmod(0o700)
    subprocess.run([*apt,"-o","DPkg::Pre-Install-Pkgs::="+str(guard),*([] if local else ["--no-download"]),"-y","install",*exact],
                   stdin=subprocess.DEVNULL,check=True)
    need(all(installed(n) and run("dpkg-query","-W","-f="+chr(36)+"{Version}",n)==v
             for n,v in additions.items()) and not run("dpkg","--audit").strip(),"post-check")
    check_tools()
    print("ADDITIONS_INSTALLED",role,digest)
