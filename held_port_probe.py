import errno,http.server,os,pathlib,socket,subprocess as sp,sys,threading,time
sys.path.insert(0,"tests/integration")
from held_port import hold_port
def reach(p):
    with socket.socket() as s: s.settimeout(1); return s.connect_ex(("127.0.0.1",p))
def wait(p):
    for _ in range(100):
        if reach(p)==0: return
        time.sleep(.1)
    raise SystemExit(f"never listened {p}")
p=hold_port(); assert reach(p)==errno.ECONNREFUSED
for n in range(2):
    s=http.server.ThreadingHTTPServer(("127.0.0.1",p),http.server.SimpleHTTPRequestHandler); t=threading.Thread(target=s.serve_forever); t.start()
    c=socket.create_connection(("127.0.0.1",p)); s.shutdown(); s.server_close(); t.join(); c.close()
    assert reach(p)==errno.ECONNREFUSED
print("OK python server twice; a connection between servers is refused")
def child(name,argv,p):
    c=sp.Popen(argv,stdout=sp.DEVNULL); 
    try: wait(p); assert c.poll() is None
    finally: c.terminate(); c.wait(15)
    print("OK",name)
for loop in ("asyncio","uvloop"):
    p=hold_port(); child("uvicorn "+loop,[sys.executable,"-m","uvicorn","probe_app:app","--loop",loop,"--host","127.0.0.1","--port",str(p)],p)
p=hold_port(); child("node",["node","-e",f"require('http').createServer((q,r)=>r.end()).listen({p},'127.0.0.1')"],p)
p=hold_port(); d=pathlib.Path("/tmp/ng"); d.mkdir(); (d/"c").write_text(f"daemon off; pid {d}/pid; error_log stderr; events {{}} http {{ access_log off; server {{ listen 127.0.0.1:{p}; }} }}"); child("nginx",["sudo","nginx","-p",str(d)+"/","-c",str(d/"c")],p)
sp.run("sudo mkdir -p /run/sshd; sudo ssh-keygen -q -t ed25519 -N '' -f /tmp/hk",shell=True,check=True); p=hold_port(); child("sshd",["sudo","/usr/sbin/sshd","-D","-f","/dev/null","-h","/tmp/hk","-p",str(p),"-o","ListenAddress=127.0.0.1"],p)
p=hold_port(); i=sp.check_output(["docker","run","-d","-p",f"127.0.0.1:{p}:80","nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"],text=True).strip(); wait(p); sp.run(["docker","restart",i],check=True,stdout=sp.DEVNULL); wait(p); sp.run(["docker","rm","-f",i],stdout=sp.DEVNULL); print("OK docker published port, also after a restart")
sp.run(["sudo","sysctl","-qw","net.ipv4.ip_local_port_range=40000 40019"],check=True)
free=lambda:[q for q in range(40000,40020) if q!=p]
p=hold_port(); assert 40000<=p<40020
l=socket.create_server(("127.0.0.1",39000)); got=[]
try:
    while True: got.append(socket.create_connection(("127.0.0.1",39000)))
except OSError as e: print("outgoing connections stop with",e.errno)
used=[c.getsockname()[1] for c in got]; assert p not in used,(p,used); print("OK",len(used),"outgoing connections, none took the held port")
for c in got: c.close()
picks=[]
try:
    while True:
        s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("127.0.0.1",0)); picks.append(s)
except OSError as e: pass
assert p not in [s.getsockname()[1] for s in picks]; print("OK",len(picks),"other free-port choices, none took the held port"); print("HELD_PORT_PROBE_PASSED")
