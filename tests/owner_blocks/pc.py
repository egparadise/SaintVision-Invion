"""Exercise Desktop pastes with pwsh on a disposable Linux engine, no production host."""
from linux import *
import tarfile
from pc5_trial import generate
base=Path("/root/desktop")
base.mkdir()
os.environ.update(USERPROFILE=str(base),ProgramFiles=str(base),SystemRoot=str(base))
docker=base/"Docker/Docker/resources/bin/docker.exe"
docker.parent.mkdir(parents=True)
docker.write_text("""#!/bin/sh
test "$1" = '--host=npipe:////./pipe/dockerDesktopLinuxEngine' || exit 3
shift
exec /usr/bin/docker --host=unix:///var/run/docker.sock "$@"
""")
docker.chmod(0o700)
(base/"System32").mkdir()
(base/"System32/tar.exe").symlink_to("/usr/bin/tar")
src=base/"src"
src.mkdir()
config=Path("/etc/saintvision")
config.mkdir(exist_ok=True)
(base/"SaintVisionIssuance").symlink_to(config)
def ps(n,args,expected,bad=False):
    text=B[n][0]
    for k,value in args.items():
        text,count=re.subn(r"(?m)^\$"+k+r" = '<[^']+>'",lambda m:"$"+k+" = '"+str(value)+"'",text)
        assert count==1,k
    proc=sp.run(["pwsh","-NoProfile","-NonInteractive","-Command",text],capture_output=True,timeout=120)
    if bad:
        assert b"NODE_ARGV_READY" not in proc.stdout
    if bool(proc.returncode)!=bad or expected not in (proc.stdout+proc.stderr).decode():
        print("MISMATCH",n,proc.returncode,bad,flush=True)
        for flag in ["CommandNotFoundException","ValueError","CalledProcessError","FileNotFoundError","RuntimeError","PermissionError","관리","자료","컨테이너","도구","볼륨","폴더","형식","묶음","해시"]:
            if flag.encode() in proc.stderr:print("reason",flag)
        raise ValueError(n)
def info(*args):return run("docker",*args)
node,manager=[info("image","inspect","--format","{{.Id}}",i+":trial") for i in ("probe-node","probe-manager")]
assert "sv-pc5-fixed" not in info("volume","ls","-q").splitlines()
ids=info("ps","-aq","--no-trunc")
ps("148b",dict(image=node,name="../bad"),"빈칸",True)
ps("148b",dict(image=node,name="trial"),"NODE_ARGV_READY")
assert info("ps","-aq","--no-trunc")==ids and (config/"trial/inv-node").stat().st_size>0
assert json.loads((config/"trial/argv.json").read_bytes())[0]=="--serve"
ps("148b",dict(image=node,name="trial"),"이미",True)
shim=base/"docker"
shim.write_text('#!/bin/sh\nif [ "$1" = rm ]; then exit 3; fi\nexec /usr/bin/docker "$@"\n')
shim.chmod(0o700)
old=os.environ["PATH"]
os.environ["PATH"]=str(base)+":"+old
try:
    ps("148b",dict(image=node,name="interrupted"),"지우지 못한 임시 컨테이너",True)
finally:
    os.environ["PATH"]=old
left,=set(info("ps","-aq","--no-trunc").split())-set(ids.split())
assert info("inspect","-f","{{.Image}} {{.State.Status}}",left)==node+" created"
info("rm",left)
assert info("ps","-aq","--no-trunc")==ids
ok("148b")
other=info("create","--network=none","--restart=always",node)
ps("169b",{},"꺼지지",True)
info("update","--restart=no",other)
ps("169b",{},"OLD_NODES_OFF 1")
info("rm",other)
assert info("ps","-aq","--no-trunc")==ids
ok("169b")
record=generate(node,manager,"38443","a"*64,src)
put(config/"relay.json",dict(managerImage=manager,previous=None,nodes={"node5":record["node"]}))
p=base/"node5.tar"
key=src/"input/node-key.pem"
with tarfile.open(p,"w") as t:
    t.add(src/"input",arcname="node5",recursive=False)
    for f in (src/"input").iterdir():
        if f!=key:t.add(f,arcname="node5/"+f.name)
limits=base/"limits.json"
args=dict(python=sys.executable,repo=Path.cwd(),tar=p,tarSha=sha(p.read_bytes()),key=key,limits=limits,
          limitsSha=put(limits,{}),sha=record["args"][1],image=node,work=manager,profileName="lan-test-v1",executable="/probe")
ps("151c",dict(args,tarSha="0"*64),"해시",True)
assert not (config/"node5").exists()
ps("151c",args,"NODE_CREATED node5")
cid=info("inspect","-f","{{.Id}}","saintvision-"+record["node"])
assert info("inspect","-f","{{.State.Status}}",cid)=="created"
ps("151c",args,"이미",True)
assert (config/"node5/node-key.pem").read_bytes()==key.read_bytes()
info("rm",cid)
info("volume","rm","sv-pc5-fixed")
assert info("ps","-aq","--no-trunc")==ids
ok("151c")
