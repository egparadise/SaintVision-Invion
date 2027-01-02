"""Hosted, synthetic, run from the beginning. Never print terminal buffers."""
from pathlib import Path
import subprocess as sp, time, re, base64, hashlib, json
import preparation, job_channels
from continuity import require

def docker(*args,data=None):
    r=sp.run(["docker",*args],input=data,text=True,capture_output=True,timeout=360)
    if r.returncode:
        print("EXPLORE_DOCKER",args[0],r.returncode,"group_exists" if "group operator exists" in r.stderr else "error",flush=True)
        raise ValueError("container step")
    return r.stdout.strip()

def main():
    job_channels.hosted()
    start=time.monotonic()
    step="fixture"
    def phase(name):
        nonlocal start,step
        now=time.monotonic()
        print("EXPLORE_DONE",step,round(now-start,3),flush=True)
        step=name
        start=now
    try:
        print("EXPLORATION_ONLY",preparation.BASE,"PC5_LINUX",flush=True)
        pins=json.loads(Path("pins.json").read_bytes())
        blocks={}
        for n,pin in pins.items():
            b=Path(n).read_bytes()
            require(hashlib.sha256(b).hexdigest()==pin,"block drift")
            blocks[n,1]=b.decode()
        docker("build","-q","-t","trial-prepare","-",data="""FROM ubuntu:24.04
RUN apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends openssh-server openssh-client procps python3-venv iproute2 git jq curl age sudo && useradd -m -s /bin/bash trialuser && mkdir -p /run/sshd
""")
        phase("network")
        docker("network","create","--internal","trial-private")
        ids={p:docker("run","-d","--name",p,"--network","trial-private","trial-prepare","sleep","10800") for p in ("pc1","pc2","pc4","pc5","ubuntu24")}
        phase("fixture-keys")
        def local(pc,*a,data=None):return docker("exec","-i",ids[pc],*a,data=data)
        def addr(pc):return docker("inspect","-f","{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",ids[pc])
        local("pc1","bash","-ec","/usr/sbin/sshd -h /etc/ssh/ssh_host_ed25519_key -o PasswordAuthentication=no -o PermitRootLogin=no")
        local("pc5","ssh-keygen","-q","-t","ed25519","-N","","-f","/run/trial-login")
        def pub(src,stem,dst,out,prefix=""):
            key=local(src,"cat",stem+".pub")
            require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+(?: .*)?",key),"public format")
            local(dst,"tee",out,data=prefix+key+"\n")
            return local(src,"ssh-keygen","-lf",stem+".pub").split()[1]
        host=pub("pc1","/etc/ssh/ssh_host_ed25519_key","pc5","/run/known",addr("pc1")+" ")
        key=pub("pc5","/run/trial-login","pc1","/run/register.pub")
        cfg=dict(sha=preparation.BASE,tree=Path("tree").read_text().strip(),branch="ci/codex/field-linkage",
                 registration=dict(KEY_FILE="/run/register.pub",KEY_FP=key,HOST_FP=host,FROM=addr("pc5")))
        ctx=dict(users={"pc1":"trialuser"},preparation=blocks,prepare_inputs=cfg)
        phase("channels")
        job_channels.attach(ctx,ids)
        def surrogate(c,n,raw):
            require(n=="225b","unexpected surrogate")
            phase("NB-225b")
            require(host in local("pc5","ssh-keygen","-l","-F",addr("pc1"),"-f","/run/known"),"host mismatch")
            script=raw.split("$script=@'\n",1)[1].split("\n'@",1)[0]
            encoded=base64.b64encode(("PORTS=34501,34502\n"+script).encode()).decode()
            lines=local("pc5","ssh","-F","none","-i","/run/trial-login","-l","trialuser","-T",
                        "-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes",
                        "-oHostKeyAlgorithms=ssh-ed25519","-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none",
                        "-oConnectTimeout=10",addr("pc1"),"echo "+encoded+" | base64 -d | bash").splitlines()
            require(lines[-1]=="END","incomplete")
            rows=[x.split("|",3) for x in lines if x.startswith("R|")]
            require(len(rows)==11 and sorted(int(x[1]) for x in rows)==list(range(11,22)),"row count")
            for _,number,state,_ in rows:
                require(state in ("OK","DIFF","UNREAD") or (number=="15" and state=="INSTALL") or (number in ("18","21") and state=="VALUE"),"unknown state")
                print("ITEM",int(number),state,flush=True)
            return not any(x[2] in ("UNREAD","DIFF") for x in rows)
        ctx["pc5_surrogate"]=surrogate
        phase("NB-225a")
        preparation.run(ctx)
        raise RuntimeError("unexpected end")
    except Exception as exc:
        print("EXPLORE_STOP",step,round(time.monotonic()-start,3),type(exc).__name__,flush=True)
        raise SystemExit(1) from None

if __name__=="__main__":main()
