"""Hosted, synthetic, run from the beginning. Never print terminal buffers."""
from pathlib import Path
import subprocess as sp, time, re, base64, hashlib, json
import preparation, job_channels, trial_firewall, prepare_fixture as fx
import contextlib,os
from continuity import require

def docker(*args,data=None):
    r=sp.run(["docker",*args],input=data,text=True,capture_output=True,timeout=360)
    if r.returncode:
        print("EXPLORE_DOCKER",args[0],r.returncode,"group_exists" if "group operator exists" in r.stderr else "error",flush=True)
        raise ValueError("container step")
    return r.stdout.strip()

def pg_identity(image,ref,stream):
    import tarfile
    require((image["Os"],image["Architecture"])==("linux","amd64") and
            re.fullmatch(r"sha256:[a-f0-9]{64}",image["Id"]) and
            any(s.endswith("@"+ref.split("@")[1]) for s in image["RepoDigests"]),"PG pin")
    with tarfile.open(fileobj=stream,mode="r:") as arc:
        def read(name):
            member,=[m for m in arc if m.name==name]
            require(member.isfile() and 0<member.size<4194304,"PG metadata")
            return arc.extractfile(member).read()
        entry,=json.loads(read("manifest.json"))
        raw=read(entry["Config"])
    config=json.loads(raw)
    layers=image["RootFS"]["Layers"]
    require((config["os"],config["architecture"])==("linux","amd64") and layers
            and config["rootfs"]["diff_ids"]==layers and len(entry["Layers"])==len(layers),"PG layers")
    return image["Id"],hashlib.sha256(raw).hexdigest(),tuple(layers)

def install_normal(repo,c):
    import tempfile
    job_channels.hosted()
    baseline=Path("../../normal-base").resolve(strict=True)
    env=dict(os.environ,GIT_CONFIG_COUNT="1",GIT_CONFIG_KEY_0="safe.directory",GIT_CONFIG_VALUE_0=str(baseline))
    require(sp.check_output(["git","-C",baseline,"rev-parse","HEAD"],env=env,text=True).strip()=="1efea494f026e932360c35ae811b6423d874a2e7","normal baseline")
    with tempfile.TemporaryDirectory(dir="/root") as d:
        output=Path(d)/"regular.tar"
        sp.run(["python3",repo/"tools/package_normal_renewal.py","--repository",baseline,"--output",output],env=env,capture_output=True,check=True)
        raw=output.read_bytes()
    pin=hashlib.sha256(raw).hexdigest()
    install="""import base64,hashlib,sys,tarfile,io,os
from pathlib import Path
data=base64.b64decode(sys.stdin.buffer.read(),validate=True)
assert hashlib.sha256(data).hexdigest()==sys.argv[1]
dest=Path("/opt/saintvision/normal")
assert dest.parent.resolve()==dest.parent and dest.parent.stat().st_uid==0 and not dest.parent.stat().st_mode&0o022
os.umask(0o077)
dest.mkdir(mode=0o700)
with tarfile.open(fileobj=io.BytesIO(data)) as archive:
    for member in archive:
        name=Path(member.name)
        assert member.isfile() and not name.is_absolute() and ".." not in name.parts
        path=dest/name
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        with path.open("xb") as target:target.write(archive.extractfile(member).read())
        path.chmod(0o700 if member.mode&0o111 else 0o600)
assert any(dest.iterdir())
print(sys.argv[1])"""
    import shlex
    for pc in ("pc1","pc2","pc3","pc4"):
        rc,out=c["channels"][pc](shlex.join(["/usr/bin/python3","-IB","-c",install,pin]),base64.b64encode(raw).decode())
        require(rc==0 and out.strip()==pin,"normal installation")
    c["normal_package_pin"]=pin

def disk_read(text):
    fields=text.split()
    require(len(fields)==8,"disk count")
    for d,part,space in zip(("/srv","/var/lib/docker","/var","/"),fields[::2],fields[1::2]):
        require(part in (d+":/",d+":"+d) and re.fullmatch("[1-9][0-9]*",space),"disk read")

def main():
    job_channels.hosted()
    import sys
    report=sys.stdout
    start=time.monotonic()
    step="fixture"
    def phase(name,*details):
        nonlocal start,step
        if name=="DIAG":
            require(details[:1]==("ENROLL",),"unexpected diagnostics")
            print("EXPLORE_ENROLL_DIAG",flush=True,file=report)
            return
        require(not details and isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}",name),"phase label")
        now=time.monotonic()
        print("EXPLORE_DONE",step,round(now-start,3),flush=True,file=report)
        step=name
        start=now
    try:
        print("EXPLORATION_ONLY",preparation.BASE,"PC5_LINUX",flush=True)
        pins=json.loads(Path("pins.json").read_bytes())
        blocks={}
        for n,pin in pins.items():
            b=Path(n).read_bytes()
            require(hashlib.sha256(b).hexdigest()==pin,"block drift")
            label,part=n.rsplit(".",1)
            blocks[label,int(part)]=b.decode()
        repo=Path("../../product-source").resolve(strict=True)
        require(sp.check_output(["git","-c","safe.directory="+str(repo),"-C",str(repo),"rev-parse","HEAD"],text=True).strip()==preparation.BASE,"product")
        def quiet(func,*args):
            with open(os.devnull,"w") as stream,contextlib.redirect_stdout(stream),contextlib.redirect_stderr(stream):
                return func(*args)
        phase("pc3-host")
        quiet(fx.host)
        quiet(fx.cmd,"systemctl","mask","--runtime","nginx.service")
        quiet(fx.cmd,"apt-get","install","-yqq","--no-install-recommends","nginx","sshfs","less","lsof","gnupg","libnss3-tools","tmux","python3-cryptography","openssh-server")
        phase("images")
        from concurrent.futures import ThreadPoolExecutor
        def build(pc):
            body=fx.dockerfile(pc)
            if pc=="pc5":
                body+="\nRUN apt-get update && apt-get install -y --no-install-recommends libicu74 libssl3t64 && mkdir -p /opt/microsoft/powershell\n"
            if pc=="pc2":
                body+="\nRUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y libpam-systemd sudo python3-cryptography && useradd -m -s /bin/bash trialuser\n"
            if pc=="ubuntu24":
                body+="\nRUN /usr/bin/python3 -IB -c 'import hashlib,os,sys'\n"
            if pc=="pc1":
                require(body.count('"iptables":false,')==1,"engine config")
                body=body.replace('"iptables":false,','"iptables":false,"ip6tables":false,')
                body+="\nRUN useradd -m -s /bin/bash -G docker trialuser && echo 'trialuser ALL=(root) NOPASSWD: /usr/sbin/nft -s list ruleset, /usr/sbin/iptables-save, /usr/sbin/iptables-legacy-save' >/etc/sudoers.d/trialread && chmod 440 /etc/sudoers.d/trialread && visudo -cf /etc/sudoers\n"
            docker("build","-q","-t","trial-"+pc,"-",data=body)
        with ThreadPoolExecutor(3) as pool:list(pool.map(build,fx.RELEASE))
        phase("network")
        docker("network","create","--internal","trial-private")
        ids={}
        for p in fx.RELEASE:
            net=["--network","bridge","--hostname","localhost"] if p=="pc1" else ["--network","trial-private"]
            args=["--cgroupns=private","--privileged","--tmpfs","/run","--tmpfs","/tmp","-v","/etc","-v","/srv","-v","/opt","-v","/root","-v","/var/lib/docker"] if p in fx.ENGINES else []
            if p=="pc5":
                args+=["-v","trial-issuance:/etc/saintvision","-v","trial-issuance:/root/SaintVisionIssuance"]
            ids[p]=docker("run","-d","--name",p,*net,*args,"trial-"+p,*(["/sbin/init"] if p in fx.ENGINES else ["sleep","10800"]))
            if p!="pc1":docker("network","connect","bridge",ids[p])
        phase("pc1-init")
        for _ in range(60):
            state=docker("inspect","-f","{{.State.Running}}",ids["pc1"])
            require(state=="true","pc1 init")
            if sp.run(["docker","exec",ids["pc1"],"docker","info"],capture_output=True,timeout=15).returncode==0:break
            time.sleep(1)
        else:raise TimeoutError("pc1 engine")
        hostid=docker("info","-f","{{.ID}}")
        guestid=docker("exec",ids["pc1"],"docker","info","-f","{{.ID}}")
        require(hostid and guestid and hostid!=guestid,"engine isolation")
        m=fx.Machines()
        m.ids=ids
        for p in ("pc2","pc4"):
            for _ in range(60):
                if sp.run(["docker","exec",ids[p],"docker","info"],capture_output=True,timeout=15).returncode==0:break
                time.sleep(1)
            else:raise TimeoutError(p)
        require(len({hostid,*[docker("exec",ids[p],"docker","info","-f","{{.ID}}") for p in fx.ENGINES]})==4,"engine reuse")
        docker("exec",ids["pc4"],"useradd","-m","-s","/bin/bash","-G","docker",fx.USERS["pc4"])
        phase("fixture-keys")
        def local(pc,*a,data=None):return docker("exec","-i",ids[pc],*a,data=data)
        phase("pc5-linux-pwsh")
        ps=Path("/opt/microsoft/powershell/7")
        require((ps/"pwsh").is_file() and ps.resolve()==ps,"runner PowerShell")
        docker("cp",str(ps),ids["pc5"]+":/opt/microsoft/powershell/7")
        local("pc5","ln","-s",str(ps/"pwsh"),"/usr/bin/pwsh")
        require(local("pc5","/usr/bin/pwsh","-NoLogo","-NoProfile","-NonInteractive","-Command","$PSVersionTable.PSVersion.Major")=="7","PC5 Linux PowerShell")
        phase("pc5-keys")
        # An isolated point-to-point link avoids the built-in DNS NAT rules of a Docker bridge.
        # The runner's interfaces and firewall are never modified.
        def addr(pc):return {"pc1":"192.0.2.1","pc5":"192.0.2.2"}[pc]
        def reconnect():
            pids={p:docker("inspect","-f","{{.State.Pid}}",ids[p]) for p in ("pc1","pc5")}
            require(len(set(pids.values()))==2 and all(x.isdecimal() and int(x)>1 for x in pids.values()),"role pid")
            def ip(*args):
                result=sp.run(args,capture_output=True,timeout=10)
                require(result.returncode==0,"isolated link")
            ip("ip","link","add","name","trial1","netns",pids["pc1"],"type","veth","peer","name","trial5","netns",pids["pc5"])
            for pc,pid in pids.items():
                iface="trial"+pc[-1]
                ip("nsenter","-t",pid,"-n","ip","address","add",addr(pc)+"/30","dev",iface)
                ip("nsenter","-t",pid,"-n","ip","link","set",iface,"up")

        reconnect()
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
        ctx=dict(pc1_firewall_review=trial_firewall.check,users=dict(fx.USERS),preparation=blocks,prepare_inputs=cfg)
        phase("channels")
        job_channels.attach(ctx,ids)
        def surrogate(c,n,raw):
            if n=="224":
                phase("NB-224")
                result=quiet(fx.pc5(m,cfg),n)
                require(result is True,"PC5 Linux check")
                print("EXPLORE_PC5_LINUX_ONLY",n,flush=True)
                phase("NB-238a")
                return True
            if n=="194":
                phase("NB-194-PC5")
                return quiet(fx.pc5(m,cfg),n)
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
        orig_prompt=ctx["prompt"]
        def measured(fn,pc,body,steps,ordinary=False):
            tag=next((label for marker,label in (("BACKUP_ROUNDTRIP_OK","191a-2"),("BACKUP_HOST_OK","191a-1"),
                ("PC1_TOOLS_READY","243"),("SITE_TOOLS_READY","194-1"),("PG16_CLIENT_READY","238b-2"))
                if marker in body),None)
            if tag is None and not ordinary:
                for (number,part),source in blocks.items():
                    if number not in ("238a","226a","226b","226c","238b","134"):continue
                    identifiers=[line for line in source.splitlines() if len(line)>33 and "<" not in line and "{{" not in line]
                    if identifiers and max(identifiers,key=len) in body:
                        tag=number+"-"+str(part)
                        break
            if tag:
                new="NB-"+tag+"-"+pc+("-user" if ordinary else "")
                if new!=step:phase(new)
            elif pc=="pc3" and step=="NB-238a-1-ubuntu24":phase("NB-238a-target")
            rc,txt=fn(pc,body,steps)
            if tag=="191a-1":
                print("EXPLORE_191",pc,*[txt.count(s) for s in ("/usr/bin/age-keygen","/usr/bin/age","/usr/lib/postgresql/16/bin/pg_dump","PG16_CLIENT_READY")],flush=True)
            if tag:
                flags=("SIGNED_LIST_MATCH ","BACKUP_HOST_OK ","PG16_CLIENT_READY","시험 폴더 ","BACKUP_ROUNDTRIP_OK","Permission denied","Host key verification failed","Connection refused","not found","subsystem request failed","No such file","Bad owner","No route","timed out","Connection closed","Could not resolve","종료 코드 0")
                print("EXPLORE_RESULT",tag,pc,rc,"".join(str(int(x in txt)) for x in flags),flush=True)
            return rc,txt
        ctx["prompt"]=lambda pc,body,steps=():measured(orig_prompt,pc,body,steps)
        ctx["user_prompt"]=lambda pc,body,steps=():measured(trace,pc,body,steps,True)
        transfer=ctx["copy"]
        def timed_copy(*args):
            if args[0]=="ubuntu24":phase("NB-238a-transfer")
            return transfer(*args)
        ctx["copy"]=timed_copy
        ctx["pc1_os_install"]=fx.pc1_install(m)
        ctx["additions_review"]=lambda *args:quiet(fx.additions,*args)
        class Inputs(dict):
            def __missing__(self,k):
                if k=="setup" and step=="NB-242":
                    print("EXPLORE_ADMIN_SURROGATE_ONLY",flush=True)
                    phase("setup")
                    self[k],ctx["pc1_login_proof"]=quiet(fx.access,m,"trialuser",addr("pc1"),local("pc5","cat","/run/trial-login.pub"))
                    return self[k]
                if k=="deb_sha" and step=="NB-238a":
                    self["deb_version"],self[k]=quiet(fx.signed_package,m)
                    require(self[k]=="035f46ef7c74e717ee1136f6483640ddd7295b516086d5c1df9bf5f840044587" and self["deb_version"]=="16.16-0ubuntu0.24.04.1","PG16 pin")
                    return self[k]
                if k=="tool":
                    phase("wheel-transfer-inputs")
                    self.update(quiet(fx.preparation_inputs,m,repo,self["tree"],self["branch"]))
                    return self[k]
                raise KeyError(k)
        ctx["prepare_inputs"]=Inputs(cfg)
        phase("NB-225a")
        preparation.run(ctx)
        phase("normal-package")
        local("pc5","bash","-ec","install -d -m 755 /opt/saintvision; ln -s /root/issuance/venv /opt/saintvision/venv; test /opt/saintvision/venv/bin/python -ef /root/issuance/venv/bin/python")
        quiet(install_normal,repo,ctx)
        phase("owner-placement")
        # Linux trial only. The operational PC5 uses the Windows issuance environment.
        local("pc5","chmod","0700","/root/SaintVisionIssuance")
        import owner_prepare
        owner=json.loads(Path("input-pins.json").read_bytes())["owner"]
        def pinned(path,digest):
            data=Path(path).read_bytes()
            require(hashlib.sha256(data).hexdigest()==digest,"recovery kit pin")
            return data
        ctx["owner_sources"]=dict(files={n:pinned(Path("recovery")/n,h) for n,h in owner["files"].items()},
            access={n:pinned(Path("sv-access")/n,h) for n,h in owner["access"].items()},
            install=pinned("recovery/install.bash",owner["install"]).decode())
        ctx["address"]=dict(pc1=addr("pc1"),pc2=m.address("pc2"),pc3=cfg["firewall"]["pc3"],pc4=m.address("pc4"))
        ctx["pc5_seen"]={n:addr("pc5") if n=="pc1" else m.address("pc5") for n in ctx["address"]}
        require(quiet(owner_prepare.place,ctx,Path("/root/SaintVisionIssuance")) is True,"owner kit placement")
        require(ctx.get("owner_kit")==Path("/root/SaintVisionIssuance"),"owner kit path")
        print("OWNER_KIT_PLACED",flush=True,file=report)
        phase("PC2-inventory")
        import s1_s4
        require(quiet(s1_s4.inventory,ctx) is True,"PC2 inventory")
        phase("PG16-prepare")
        pg=ctx["prepared"]["pc3"]
        ref=sp.check_output([str(pg["python"]),"tools/ci_images.py","--ref","postgres:16-alpine"],
            cwd=pg["repo"],text=True,stderr=sp.PIPE,timeout=600).strip()
        require(re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}",ref),"PG digest")
        local("pc4","docker","pull","--platform","linux/amd64",ref)
        import tempfile
        results={}
        with tempfile.TemporaryDirectory(dir="/root") as temp:
            for pc,prefix in (("pc3",["docker"]),("pc4",["docker","exec",ids["pc4"],"docker"])):
                engine=docker if pc=="pc3" else lambda *args:local("pc4","docker",*args)
                engine("tag",ref,"postgres:16-alpine")
                image,=json.loads(engine("image","inspect","postgres:16-alpine"))
                require(image["Id"]==engine("image","inspect","-f","{{.Id}}",ref),"PG alias")
                with tempfile.TemporaryFile(dir=temp) as stream:
                    sp.run([*prefix,"image","save","postgres:16-alpine"],stdout=stream,stderr=sp.PIPE,check=True,timeout=240)
                    stream.seek(0)
                    results[pc]=pg_identity(image,ref,stream)
        require(results["pc3"][1:]==results["pc4"][1:],"PG image content mismatch")
        ctx["pg_ids"]={n:v[0] for n,v in results.items()}
        print("EXPLORE_PG_PINNED_CONFIG_LAYERS",len(set(ctx["pg_ids"].values())),flush=True)
        ctx["pg_ref"]=ref
        for p in ids:docker("network","disconnect","bridge",ids[p])
        import role_window
        role_window.install(ctx,m,reconnect)
        phase("S0-input")
        import sys,uuid
        pc3=ctx["prepared"]["pc3"]
        legacy=Path("../../legacy").resolve(strict=True)
        sp.run(["git","config","--global","--add","safe.directory",str(legacy)],check=True,capture_output=True)
        site,=pc3["python"].parent.parent.glob("lib/python*/site-packages")
        sys.path.insert(0,str(site))
        sys.path.extend(str(pc3["repo"]/part) for part in ("tools","services/control-plane/src","deploy/lan"))
        import s0_fixture as g,front_s0
        base=Path.cwd()
        priv=Path("/root/continuous")
        priv.mkdir(mode=0o700)
        ctx.update(product=preparation.BASE,private=priv,repo=pc3["repo"],python=pc3["python"],
                   kit=base,ref=base/"approved-ref.json",legacy_repo=legacy,issuer=g.ISSUER,
                   tenant=str(uuid.uuid4()),epoch=str(uuid.uuid4()),origin="https://127.0.0.1:18443",
                   source_image=g.OLD_DB,s0=blocks,old_runs_block=blocks["158",1])
        manifest=json.loads((base/"input-pins.json").read_bytes())
        require(manifest["product"]==ctx["product"],"input product")
        for n in ("db_stages.py","seed.py","front_s0.py","h2_front.py","legacy_api_trial.py"):
            require(hashlib.sha256((base/n).read_bytes()).hexdigest()==manifest["jobSources"][n],"source drift")
        login={n:blocks[n,2 if n=="200s" else 1] for n in manifest["login"]}
        require({n:hashlib.sha256(body.encode()).hexdigest() for n,body in login.items()}==manifest["login"],"login drift")
        move=json.loads((base/"blocks.json").read_bytes())
        require(len(move)==14 and [hashlib.sha256(s.encode()).hexdigest() for s in move]==manifest["move"]["commands"],"move drift")
        ctx.update(manifest=manifest,phase=phase,login_blocks=login,move_blocks=move,
            db_blocks={n:blocks[n,1] for n in ("T0","T1","222","230","231","232","233","234","240a","191b","228a","228b","163a","157","158")})
        ctx["parts"]=blocks
        ctx["db_blocks"].update({n:blocks[n,1] for n in "170a 215b 188c 188a 167 227 188b 136c 146 147a 171 195 145 147b 215a 148a 148b".split()})
        kit=priv/"kit"
        kit.mkdir(mode=0o700)
        for n in ("move.sh","move68.py","candidate-check.py","candidate-step.sh","before91.py","replace_guard.py"):
            raw=(base/n).read_bytes()
            require(hashlib.sha256(raw).hexdigest()==manifest["move"][n],"kit drift")
            target=kit/n
            target.write_bytes(raw)
            target.chmod(0o700 if n.endswith(".sh") else 0o600)
        ctx["kit"]=kit
        sys.path.insert(0,str(kit))
        require(quiet(front_s0.run,ctx,m,cfg["firewall"]["pc3"],phase) is ctx,"S0 handoff")
        phase("S1-input")
        result=quiet(s1_s4.run,ctx)
        require(isinstance(result,tuple) and result[0] is ctx,"S4 handoff")
        phase("S5-input")
        raise RuntimeError("next stage not supplied")
    except Exception as exc:
        import traceback
        frames=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__) if Path(t.filename).parent.resolve()==Path.cwd()]
        print("EXPLORE_FRAMES",*[str(n)+":"+str(i) for n,i in frames if re.fullmatch(r"[a-z0-9_]+[.]py",n)],flush=True)
        print("EXPLORE_STOP",step,round(time.monotonic()-start,3),type(exc).__name__,flush=True)
        raise SystemExit(1) from None

if __name__=="__main__":main()
