"""Disposable Docker Compose, renamed and leftover holders, host ports and process FDs."""
import importlib.util,json,os,socket,subprocess,tempfile
from pathlib import Path
if os.getenv("GITHUB_ACTIONS")!="true" or os.geteuid()!=0:raise SystemExit(2)
p=Path(__file__).parent/"cutover-backup/writer_probe.py"
spec=importlib.util.spec_from_file_location("probe",p);probe=importlib.util.module_from_spec(spec);spec.loader.exec_module(probe)
def cmd(*args):return subprocess.check_output(args,text=True).strip()
with tempfile.TemporaryDirectory() as d:
    folder=Path(d);volume=cmd("docker","volume","create")
    cmd("docker","pull","alpine:3.21")
    sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1];sock.close()
    cfg=dict(engine=cmd("docker","info","-f","{{.ID}}"),images=["fixture/login"],volumes=[volume],ports=[port])
    def state(value):assert probe.inspect_host(cfg)==value,value
    state("closed")
    compose=folder/"compose.json"
    compose.write_text(json.dumps({"services":{"login":{"image":"alpine:3.21","command":["sleep","600"],"volumes":["db:/data"]}},"volumes":{"db":{"external":True,"name":volume}}}))
    base=["docker","compose","-f",str(compose),"-p","trial11"]
    cmd(*base,"up","-d");cid=cmd(*base,"ps","-q","login");state("active")
    cmd(*base,"up","-d","--force-recreate");other=cmd(*base,"ps","-q","login");assert cid!=other;state("active")
    cmd("docker","rename",other,"fixture-renamed");state("active")
    cmd("docker","stop","-t","0",other);state("closed");cmd("docker","start",other);state("active")
    cmd("docker","rm","-f",other)
    img=cmd("docker","run","-d","alpine:3.21","sleep","600");cfg["images"]=["alpine"];state("active")
    cmd("docker","rm","-f",img);cfg["images"]=["fixture/login"]
    with socket.socket() as s:
        s.bind(("127.0.0.1",port));s.listen();state("active")
    mount=cmd("docker","volume","inspect","-f","{{.Mountpoint}}",volume)
    with (Path(mount)/"fixture.dat").open("wb") as f:state("active")
    state("closed")
    print("NEW_COMPOSE_ID_RENAME_OLD_WRITER_IMAGE_PORT_AND_NATIVE_FD_VERIFIED")
