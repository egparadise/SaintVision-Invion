"""NB-199. Run in the foreground on PC5. No data-changing API calls."""
import ctypes
import ipaddress
import os
from pathlib import Path
import json
import re
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, ExitStack
from urllib.parse import urlsplit

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))
from portal_bundle import check, sha, unpack, render, unique
from portal_pc5 import verify

ORIGIN = "https://127.0.0.1:18443"
NAMES = {"screen.identity","known_hosts","localhost.pem","localhost.key","ca.pem",
         "auth-config.js","portal-gateway.conf.template","nginx.conf","mime.types","nginx.exe"}


def job():
    # All children, including the nginx worker, belong to this non-inheritable Job.
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    global JOB
    JOB = handle = k.CreateJobObjectW(None, None)
    check(handle and ctypes.sizeof(ctypes.c_void_p) == 8, "x64 job")
    limits = ctypes.create_string_buffer(144)
    ctypes.c_uint.from_buffer(limits, 16).value = 0x2000
    check(k.SetInformationJobObject(w.HANDLE(handle), 9, limits, len(limits)) and
          k.AssignProcessToJobObject(w.HANDLE(handle), w.HANDLE(-1)), "child cleanup")


def config(home, issuer):
    conf = render((home/"portal-gateway.conf.template").read_text(encoding="utf8"),
                  "127.0.0.1",issuer,18443,18081,"/localhost.pem","/localhost.key","/ca.pem")
    conf = conf.replace("listen 18443 ssl;", "listen 127.0.0.1:18443 ssl;").replace(
        "server_name portal.sv.lan;",'server_name 127.0.0.1;\n    if ($http_host != "127.0.0.1:18443") { return 403; }')
    for name in ("localhost.pem","localhost.key","ca.pem"):
        conf = conf.replace(" /"+name+";", " ../"+name+";")
    conf = conf.replace("/usr/share/nginx/portal-assets","portal-assets").replace(
        "/dev/null emerg","logs/error.log emerg")
    conf = re.sub(r"access_log /dev/stdout .*?;", "access_log off;", conf)
    base = (home/"nginx.conf").read_text(encoding="utf8").split("    include /etc/nginx/conf.d/")[0]
    base = base.replace("/etc/nginx/mime.types", "../mime.types").replace("http {","http {\n    access_log off;")
    paths="".join(f"    {name}_temp_path temp_{name};\n" for name in ("client_body","proxy","fastcgi","scgi","uwsgi"))
    base=base.replace("http {","http {\n"+paths)
    check(re.findall(r"\blisten\s+([^;]+);",base+conf)==["127.0.0.1:18443 ssl"] and
          conf.count("proxy_pass http://127.0.0.1:18081")==conf.count("proxy_pass ")==5 and
          conf.count("if ($http_host") == 1 and "/dev/" not in conf, "gateway")
    return "pid logs/nginx.pid;\nworker_processes 1;\nerror_log logs/error.log emerg;\n"+base+conf+"\n}\n"


def wait_port(port, child):
    for _ in range(100):
        check(child.poll() is None, "child")
        try:
            with socket.create_connection(("127.0.0.1",port),timeout=.3):
                return
        except OSError:
            time.sleep(.1)
    raise TimeoutError()


def member(pid):
    from ctypes import wintypes as w
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.OpenProcess.restype=w.HANDLE
    proc=k.OpenProcess(0x1000,False,int(pid))
    check(proc,"listener process")
    try:
        inside=w.BOOL()
        check(k.IsProcessInJob(w.HANDLE(proc),w.HANDLE(JOB),ctypes.byref(inside)) and inside.value,
              "outside screen job")
    finally:
        k.CloseHandle(w.HANDLE(proc))


def owners(rows, ssh, nginx):
    check(len(rows)==2 and sorted((a,b) for a,b,_,_ in rows)==[("127.0.0.1","18081"),("127.0.0.1","18443")]
          and ssh.poll() is None and nginx.poll() is None,"listeners")
    for _,port,pid,parent in rows:
        member(pid)
        if port=="18081":
            check(int(pid)==ssh.pid,"forward owner")
        else:
            check(int(pid)==nginx.pid or int(parent)==nginx.pid,"web owner")


def listen_check(ssh, nginx):
    ps = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    raw = subprocess.check_output([str(ps),"-NoProfile","-NonInteractive","-Command",
        "$ErrorActionPreference='Stop'; Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 18443,18081 } | "
        "ForEach-Object { $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$_.OwningProcess); "
        "Write-Output ($_.LocalAddress+' '+$_.LocalPort+' '+$_.OwningProcess+' '+$p.ParentProcessId) }"],timeout=15)
    owners([x.split() for x in raw.decode("ascii").splitlines()],ssh,nginx)


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait(5)


@contextmanager
def active(home, site, client, nginx):
    if os.name=="nt":
        for port in (18081,18443):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                probe.bind(("127.0.0.1",port))
    host = str(ipaddress.IPv4Address(site["pc3"]))
    with ExitStack() as stack:
        work=Path(stack.enter_context(tempfile.TemporaryDirectory(dir=home)))
        (work/"logs").mkdir()
        root=work/"portal-assets"
        m=unpack(home,site["webHash"],site["revision"],root)
        (root/"auth-config.js").write_bytes((home/"auth-config.js").read_bytes())
        files={**m["files"],"auth-config.js":site["pins"]["auth-config.js"],"readyz":""}
        for item in ("","callback","approval-callback"):
            files[item]=files["index.html"]
        record=json.dumps(dict(origin=ORIGIN,login="https://"+urlsplit(site["issuer"]).netloc,
                               leaf=site["leaf"],files=files)).encode()
        (work/"proof.json").write_bytes(record)
        (work/"nginx.conf").write_text(config(home,site["issuer"]),encoding="utf8")
        args=[str(nginx),"-p","./","-c","nginx.conf"]
        quiet=dict(stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        test=subprocess.run([*args,"-t"],cwd=work,timeout=10,**{**quiet,"stderr":subprocess.PIPE})
        if test.returncode:
            for word in ("permission denied","no such file","unknown directive","invalid","cannot load","bind","mkdir","duplicate"):
                if word.encode() in test.stderr.lower():
                    raise type("Config"+word.replace(" ",""),(Exception,),{})()
            raise ValueError("nginx config")
        ssh=subprocess.Popen([str(client),"-F", "NUL" if os.name=="nt" else "/dev/null",
            "-4","-NT","-i","screen.identity","-o","HostKeyAlias=sv-screen-pc3","-o","IdentitiesOnly=yes",
            "-o","IdentityAgent=none","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",
            "-o","UserKnownHostsFile=known_hosts","-o","GlobalKnownHostsFile=none",
            "-o","ServerAliveInterval=10","-o","ServerAliveCountMax=2","-o","ConnectTimeout=8",
            "-o","ExitOnForwardFailure=yes","-L","127.0.0.1:18081:127.0.0.1:8080","sv-screen@"+host],
            cwd=home,**quiet)
        stack.callback(stop,ssh)
        wait_port(18081,ssh)
        server=subprocess.Popen([*args,"-g","daemon off;"],cwd=work,**quiet)
        stack.callback(stop,server)
        def shutdown():
            if os.name=="nt" and server.poll() is None:
                subprocess.run([*args,"-s","stop"],cwd=work,timeout=8,**quiet)
                server.wait(8)
        stack.callback(shutdown)
        wait_port(18443,server)
        if os.name=="nt":
            listen_check(ssh,server)
        verify(work/"proof.json",sha(record),str(home/"ca.pem"))
        check(ssh.poll() is None and server.poll() is None,"connection")
        yield ssh,server


def main(pin):
    check(os.name=="nt" and HOME==Path(os.environ["LOCALAPPDATA"])/"SaintVisionScreen","location")
    job()
    raw=(HOME/"screen.json").read_bytes()
    check(sha(raw)==pin,"site")
    site=json.loads(raw,object_pairs_hook=unique)
    check(set(site["pins"])==NAMES and ipaddress.IPv4Address(site["pc3"]).is_private
          and not ipaddress.IPv4Address(site["pc3"]).is_loopback,"selection")
    for name,expected in site["pins"].items():
        path=HOME/name
        check(path.resolve()==path and path.stat().st_nlink==1 and sha(path.read_bytes())==expected,"pin")
    client=Path(os.environ["SystemRoot"])/"System32/OpenSSH/ssh.exe"
    with active(HOME,site,client,HOME/"nginx.exe") as (ssh,server):
        print("SCREEN READY",ORIGIN,"Ctrl+C to stop",flush=True)
        while ssh.poll() is None and server.poll() is None:
            time.sleep(.5)
        raise RuntimeError("connection ended")


if __name__=="__main__":
    try:
        main(*sys.argv[1:])
    except KeyboardInterrupt:
        print("SCREEN STOPPED")
    except Exception as exc:
        sys.exit("SCREEN STOP "+type(exc).__name__+"; check PC3 sv-screen on before retry")
