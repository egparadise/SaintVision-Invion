"""Preview and apply an externally approved set of new Ubuntu packages."""
import hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

def need(ok, reason):
    if not ok:
        raise SystemExit("STOP: "+reason)

def run(*args):
    return subprocess.check_output(args, text=True, stdin=subprocess.DEVNULL)

role, approval = sys.argv[1:]
need(os.getuid()==0 and role in ("pc2","pc3","pc4"), "wrong role or user")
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
      "pc4":["age","python3-venv","postgresql-client-16"]}[role]
def installed(name):
    return subprocess.run(["dpkg-query","-W","-f="+chr(36)+"{db:Status-Status}",name],
                          capture_output=True,text=True).stdout=="installed"
pkgs=[x for x in pkgs if not installed(x)]
if not pkgs:
    print("NO_ADDITIONS",role)
    sys.exit(0)
apt=["apt-get","-o","Dir::Etc::sourcelist="+str(source),"-o","Dir::Etc::sourceparts=-",
     "-o","Dir::Cache::pkgcache=","-o","Dir::Cache::srcpkgcache=",
     "--no-remove","--no-upgrade","--no-install-recommends"]
def plan():
    sim=run(*apt,"-s","install",*pkgs)
    lines=sim.splitlines()
    changes=[s for s in lines if s.startswith("Inst ")]
    for s in changes: print(s,flush=True)
    need(changes and re.search(r"^0 upgraded, "+str(len(changes))+r" newly installed, 0 to remove,",sim,re.M)
         and not any(s.startswith(("Remv ","Purg ")) for s in lines),"upgrade or removal")
    additions={}
    for line in changes:
        name,ver=re.fullmatch(r"Inst ([a-z0-9.+-]+) \(([^ ]+) .*",line).groups()
        need(not installed(name) and name not in additions,"not a new package")
        additions[name]=ver
    need(set(pkgs)<=set(additions) and all(s.split()[1] in additions for s in lines if s.startswith("Conf ")),
         "unexpected configure action")
    return additions
with tempfile.TemporaryDirectory(prefix="sv-apt-",dir="/var/tmp") as tmp:
    work=Path(tmp)
    apt.extend(["-o","Dir::Cache::archives="+tmp])
    (work/"partial").mkdir()
    additions=plan()
    exact=[name+"="+v for name,v in sorted(additions.items())]
    run(*apt,"--download-only","-y","install",*exact)
    records={}
    for deb in work.glob("*.deb"):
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
if sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in paths)!=%r: sys.exit(1)
for p in paths:
 name=subprocess.check_output(['dpkg-deb','-f',str(p),'Package'],text=True).strip()
 if subprocess.run(['dpkg-query','-W','-f='+chr(36)+'{db:Status-Status}',name],capture_output=True,text=True).stdout=='installed': sys.exit(1)
"""%sorted(r[1] for r in records.values()))
    guard.chmod(0o700)
    subprocess.run([*apt,"-o","DPkg::Pre-Install-Pkgs::="+str(guard),"--no-download","-y","install",*exact],
                   stdin=subprocess.DEVNULL,check=True)
    need(all(installed(n) and run("dpkg-query","-W","-f="+chr(36)+"{Version}",n)==v
             for n,v in additions.items()) and not run("dpkg","--audit").strip(),"post-check")
    print("ADDITIONS_INSTALLED",role,digest)
