"""Hosted, synthetic, run from the beginning. Never print terminal buffers."""
from pathlib import Path
import subprocess as sp, time, re, base64, hashlib, json
import preparation, job_channels, trial_firewall
from continuity import require

def docker(*args,data=None):
    r=sp.run(["docker",*args],input=data,text=True,capture_output=True,timeout=360)
    if r.returncode:
        print("EXPLORE_DOCKER",args[0],r.returncode,"group_exists" if "group operator exists" in r.stderr else "error",flush=True)
        raise ValueError("container step")
    return r.stdout.strip()

def disk_read(text):
    fields=text.split()
    require(len(fields)==8,"disk count")
    for d,part,space in zip(("/srv","/var/lib/docker","/var","/"),fields[::2],fields[1::2]):
        require(part in (d+":/",d+":"+d) and re.fullmatch("[1-9][0-9]*",space),"disk read")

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
        phase("pc1-image")
        docker("build","-q","-t","trial-system","-",data="""FROM trial-prepare
ENV container=docker
RUN DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends systemd systemd-sysv dbus docker.io docker-compose-v2 nftables && (command -v docker || DEBIAN_FRONTEND=noninteractive apt-get install -yqq --no-install-recommends docker-cli) && usermod -aG docker trialuser && systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target ssh.socket ssh.service && mkdir -p /etc/docker && echo '{"storage-driver":"vfs","iptables":false,"ip6tables":false,"bridge":"none","ip-forward":false,"ip-masq":false}' >/etc/docker/daemon.json && systemctl enable docker.service && echo 'trialuser ALL=(root) NOPASSWD: /usr/sbin/nft -s list ruleset, /usr/sbin/iptables-save, /usr/sbin/iptables-legacy-save' >/etc/sudoers.d/trialread && chmod 440 /etc/sudoers.d/trialread && visudo -cf /etc/sudoers
""")
        phase("network")
        docker("network","create","--internal","trial-private")
        ids={p:docker("run","-d","--name",p,"--network","trial-private","trial-prepare","sleep","10800") for p in ("pc2","pc4","pc5","ubuntu24")}
        phase("pc1-init")
        ids["pc1"]=docker("run","-d","--name","pc1","--hostname","localhost","--network","none",
                          "--cgroupns=private","--privileged","--tmpfs","/run","--tmpfs","/tmp",
                          "-v","/etc","-v","/srv","-v","/var/lib/docker","trial-system","/sbin/init")
        for _ in range(60):
            state=docker("inspect","-f","{{.State.Running}}",ids["pc1"])
            require(state=="true","pc1 init")
            if sp.run(["docker","exec",ids["pc1"],"docker","info"],capture_output=True,timeout=15).returncode==0:break
            time.sleep(1)
        else:raise TimeoutError("pc1 engine")
        hostid=docker("info","-f","{{.ID}}")
        guestid=docker("exec",ids["pc1"],"docker","info","-f","{{.ID}}")
        require(hostid and guestid and hostid!=guestid,"engine isolation")
        phase("fixture-keys")
        def local(pc,*a,data=None):return docker("exec","-i",ids[pc],*a,data=data)
        # An isolated point-to-point link avoids the built-in DNS NAT rules of a Docker bridge.
        # The runner's interfaces and firewall are never modified.
        pids={p:docker("inspect","-f","{{.State.Pid}}",ids[p]) for p in ("pc1","pc5")}
        require(len(set(pids.values()))==2 and all(x.isdecimal() and int(x)>1 for x in pids.values()),"role pid")
        def ip(*args):
            result=sp.run(args,capture_output=True,timeout=10)
            require(result.returncode==0,"isolated link")
        ip("ip","link","add","name","trial1","netns",pids["pc1"],"type","veth","peer","name","trial5","netns",pids["pc5"])
        def addr(pc):return {"pc1":"192.0.2.1","pc5":"192.0.2.2"}[pc]
        for pc,pid in pids.items():
            iface="trial"+pc[-1]
            ip("nsenter","-t",pid,"-n","ip","address","add",addr(pc)+"/30","dev",iface)
            ip("nsenter","-t",pid,"-n","ip","link","set",iface,"up")

        local("pc1","bash","-ec","mkdir -p /run/sshd; ssh-keygen -q -t ed25519 -N '' -f /run/pc1-key; install -m 600 /run/pc1-key /etc/ssh/ssh_host_ed25519_key; install -m 644 /run/pc1-key.pub /etc/ssh/ssh_host_ed25519_key.pub; /usr/sbin/sshd -h /run/pc1-key -o PasswordAuthentication=no -o PermitRootLogin=no")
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
        cfg["firewall"]=dict(pc3=docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private"),ports="34501,34502")
        ctx=dict(pc1_firewall_review=trial_firewall.check,users={"pc1":"trialuser"},preparation=blocks,prepare_inputs=cfg)
        phase("channels")
        job_channels.attach(ctx,ids)
        def surrogate(c,n,raw):
            if n=="224":
                phase("NB-224")
                raise RuntimeError("PC5 next input")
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
            if any(x[2] in ("UNREAD","DIFF") for x in rows):return False
            details={x[1]:x[3] for x in rows}
            require(details["18"]=="no containers","inventory")
            disk_read(details["21"])
            phase("NB-242")
            return True
        ctx["pc5_surrogate"]=surrogate
        user=ctx["user_prompt"]
        def trace(pc,body,steps=()):
            rc,txt=user(pc,body,steps)
            if step=="NB-242":
                flags=["== nft","== iptables-save","== iptables-legacy-save","RULES_SHA256 ","PC1_FIREWALL_OK ","sudo:","중단:","종료 코드 3","종료 코드 0","Warning","DROP","ACCEPT","exit"]
                groups=("sudo:","Warning:","table ","chain ","type ",":","*","-A ","#","== ","COMMIT","{","}","policy ","FROM ","RULES_SHA256 ","exit")
                print("EXPLORE_CLASSES",*[txt.count(tag) for tag in ("ip6 ","table ip ","table inet ","DOCKER","policy accept","policy drop","jump ","counter ","dnat ","redirect ","masquerade","WARNING")],flush=True)
                print("EXPLORE_SHAPE",*[sum(line.strip().startswith(tag) for line in txt.splitlines()) for tag in groups],flush=True)
                print("EXPLORE_WALL",rc,len(txt.splitlines()),"".join(str(int(k in txt)) for k in flags),flush=True)
            if step=="NB-242" and rc==3 and txt.endswith("종료 코드 3\nexit\n"):
                txt=txt[:-5]
                print("EXPLORE_TTY_EXIT",flush=True)
            return rc,txt
        ctx["user_prompt"]=trace
        class Fixture:
            def __init__(self):self.ids=ids
            def on(self,pc,*args):return local(pc,*args)
            def sh(self,pc,body,data=None):return local(pc,"bash","-euc",body,data=data)
            def give(self,pc,src,dst,mode):
                import shlex
                require(str(dst).startswith("/home/trialuser/sv-access/") and mode=="0644","setup file")
                self.sh(pc,"mkdir -p /home/trialuser/sv-access; cat >"+shlex.quote(dst)+"; chmod 644 "+shlex.quote(dst),Path(src).read_text("utf8"))
        class Inputs(dict):
            def __missing__(self,k):
                if k=="setup" and step=="NB-242":
                    print("EXPLORE_ADMIN_SURROGATE_ONLY",flush=True)
                    phase("setup")
                    from setup_trial import access
                    self[k],ctx["pc1_login_proof"]=access(Fixture(),"trialuser",addr("pc1"),local("pc5","cat","/run/trial-login.pub"))
                    return self[k]
                raise KeyError(k)
        ctx["prepare_inputs"]=Inputs(cfg)
        phase("NB-225a")
        preparation.run(ctx)
        raise RuntimeError("unexpected end")
    except Exception as exc:
        print("EXPLORE_STOP",step,round(time.monotonic()-start,3),type(exc).__name__,flush=True)
        raise SystemExit(1) from None

if __name__=="__main__":main()
