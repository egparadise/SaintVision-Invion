"""Hosted, synthetic, run from the beginning. Never print terminal buffers."""
from pathlib import Path
import subprocess as sp, time, re, base64, hashlib, json
import preparation, job_channels, trial_firewall, prepare_fixture as fx
import contextlib,os
from continuity import require

def checkout_sample(repo,point,report):
    """Emit counts only. No names, command output, or automatic cleanup."""
    import stat
    def read(*args):
        return sp.check_output(["git","--no-optional-locks","-C",str(repo),*args],stderr=sp.DEVNULL)
    paths={p for sub in ("tools","services/control-plane/src","contracts/proposed/fleet5-node-ca-founding")
           for p in (repo/sub,*(repo/sub).parents)}
    info=[p.lstat() for p in paths]
    status=read("status","--porcelain","-z","--untracked-files=all","--ignored","--",".",":(top,exclude)fieldtrial")
    rows=[x for x in status.split(b"\0") if x]
    tracked=read("ls-files","-v","-z").split(b"\0")
    print("EXPLORE_CHECKOUT",point,"head",int(read("rev-parse","HEAD").decode().strip()==preparation.BASE),
          "wrong-owner",sum(i.st_uid!=0 for i in info),"writable",sum(bool(i.st_mode&0o022) for i in info),
          "not-dir",sum(not stat.S_ISDIR(i.st_mode) for i in info),
          "flags",sum(bool(x) and not x.startswith(b"H ") for x in tracked),
          "ignored",sum(x.startswith(b"!! ") for x in rows),"untracked",sum(x.startswith(b"?? ") for x in rows),
          "bytecode",sum(b"__pycache__/" in x for x in rows),"status-records",len(rows),file=report,flush=True)

def key_window(start,end):
    require(0<=start<=end,"invalid key interval")
    return end-start,max(0,min(end,86400_000000)-start)

def wal_sample(c,point,report):
    require(point in ("before-move","after-move","before-0091","after-0091","capacity","keys-start","keys-end"),"sample")
    with c["connect"]["new"]() as db:
        row=db.execute("""SELECT (extract(epoch FROM stats_reset)*1000000)::bigint,
            (extract(epoch FROM clock_timestamp()-stats_reset)*1000000)::bigint,
            wal_bytes::bigint,(SELECT sum(pg_database_size(oid))::bigint FROM pg_database),
            pg_size_bytes(current_setting('wal_segment_size'))
            FROM pg_stat_wal""").fetchone()
    require(row and len(row)==5 and all(type(v) is int and 0<=v<10**19 for v in row),"WAL counters")
    reset,age,written,cluster,segment=row
    previous=c.get("wal_previous")
    require(age>0 and cluster>0 and segment>0 and reset>0 and
        (not previous or (reset==previous[0] and age>=previous[1] and written>=previous[2])),"WAL discontinuity")
    c["wal_previous"]=row
    if point=="keys-start":
        require("key_start_us" not in c,"duplicate key start")
        c["key_start_us"]=age
    elif point=="keys-end":
        length,overlap=key_window(c.pop("key_start_us"),age)
        print("EXPLORE_KEYS duration_us",length,"first_day_overlap_us",overlap,
              "stats_age_us",age,flush=True,file=report)
    print("EXPLORE_WAL",point,"reset_us",reset,"elapsed_us",age,"bytes",written,
          "delta",written-previous[2] if previous else 0,"cluster",cluster,"segment",segment,
          flush=True,file=report)

def docker(*args,data=None):
    r=sp.run(["docker",*args],input=data,text=True,capture_output=True,timeout=360)
    if r.returncode:
        categories=("group operator exists","failed to solve","failed to fetch","network sandbox","network is unreachable",
                    "failed to create endpoint","failed to create network","iptables","failed to set up","failed to resolve",
                    "no space left","cannot connect","connection refused","timed out","permission denied","failed to mount",
                    "not found","no such file","temporary failure","too many requests","error getting credentials","tls handshake",
                    "failed to create shim","failed to start daemon","failed to create task","failed to create lease","buildkit",
                    "failed to read dockerfile","failed to authorize","connection reset","no route to host","unexpected status")
        print("EXPLORE_DOCKER",args[0],r.returncode,[k for k in categories if k in r.stderr.lower()],flush=True)
        raise ValueError("container step")
    return r.stdout.strip()

def service_active(unit):
    result=sp.run(["systemctl","is-active","--quiet",unit],capture_output=True,timeout=15)
    require(result.returncode in (0,3),"cannot check SSH service")
    return result.returncode==0

def ssh_service_ready(c):
    job_channels.hosted()
    if not service_active("ssh.service"):
        require(c.get("relay_tables_ready") is True,"no verified relay")
        from relay_prepare import run,round_command
        require(run(c,"pc5",round_command(c,"probe"))=="FOUR_LISTS","approved SSH read")
        require(service_active("ssh.service"),"SSH service inactive after read")
    return True

def first_key_result(result,ip):
    if result.returncode==0:
        require(result.stdout=="FIRST_KEY_OK\n" and not result.stderr,"unexpected login output")
        return True
    require(result.returncode==255 and not result.stdout and result.stderr.strip()==
            f"trialuser@{ip}: Permission denied (publickey).","not a proven key rejection")
    return False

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
    place_normal(c,raw,("pc1","pc2","pc3","pc4"))

def pc1_inventory(c,make):
    src=c["preparation"]
    c["phase"]("NB-254-make" if make else "NB-254-again")
    require(("pc1_inventory_pin" in c) != make,"PC1 inventory order")
    wheels,digest=c["prepare_inputs"]["wheels"]["pc1"] if make else ("none","none")
    step="make" if make else c["pc1_inventory_pin"]
    raw=src["254",1].replace("{{C19_COMMIT}}",preparation.BASE).replace("{{C19_RENEWAL_BUNDLE_SHA256}}",c["normal_package_pin"])
    body=preparation.render(raw,STEP=step,WHEELS=wheels,LIST_SHA=digest,TAR="/root/renewal-package.tar" if make else "none")
    text=preparation.terminal(c,src)("pc1",body,["종료 코드 0"])
    if make:
        require(len(re.findall(r"(?m)^TOOLS_FILES [1-9][0-9]*$",text))==1,"PC1 file count")
        pin,=re.findall(r"(?m)^TOOLS_SHA256 ([a-f0-9]{64})$",text)
        c["pc1_inventory_pin"]=pin
    else:
        require(re.findall(r"(?m)^PC1_PLACED_OK ([a-f0-9]{64})$",text)==[step],"PC1 inventory differs")

def place_normal(c,raw,roles):
    pin=hashlib.sha256(raw).hexdigest()
    receive="""import base64,hashlib,sys,os
from pathlib import Path
data=base64.b64decode(sys.stdin.buffer.read(),validate=True)
assert hashlib.sha256(data).hexdigest()==sys.argv[1]
os.umask(0o077)
with Path(sys.argv[2]).open("xb") as out:out.write(data)
print(sys.argv[1])"""
    import shlex
    path="/root/renewal-package.tar"
    src=c["preparation"]
    block=src["250",1]
    require(hashlib.sha256(block.encode()).hexdigest()=="03e4d743a5aa8298159531ec3dbc11a2bc7e45aec6f7bf70c1f8a5f77f13f6c3","NB-250 pin")
    body=preparation.render(block.replace("{{C19_RENEWAL_BUNDLE_SHA256}}",pin),TAR=path)
    paste=preparation.terminal(c,src)
    for pc in roles:
        c["phase"]("NB-250-"+pc)
        rc,out=c["channels"][pc](shlex.join(["/usr/bin/python3","-IB","-c",receive,pin,path]),base64.b64encode(raw).decode())
        require(rc==0 and out.strip()==pin,"normal transfer")
        text=paste(pc,body,["RENEWAL_PACKAGE_READY "+pin,"종료 코드 0"])
        require(len(re.findall(r"(?m)^RENEWAL_PACKAGE_PLACED [1-9][0-9]*$",text))==1,"initial package installation")
    c["normal_package_pin"]=pin
    target=Path("/opt/saintvision/repo/fieldtrial")
    for pc in roles:
        c["phase"]("NB-252a-"+pc)
        rc,_=c["channels"][pc]("mkdir -m755 -- "+str(target),"")
        require(rc==0,"fieldtrial folder")
        for name in ("s12.py","s14.py","renewal_step.py","cut_stop.py","node_record_trial.py","departure_note.py"):
            if pc!="pc3" and name=="departure_note.py":continue
            raw=(Path(name) if name=="node_record_trial.py" else Path("fieldtrial")/name).read_bytes()
            h=hashlib.sha256(raw).hexdigest()
            require(all(h+"  "+name in src[n,1] for n in ("252a","252b")),"field tool pin")
            rc,out=c["channels"][pc](shlex.join(["/usr/bin/python3","-IB","-c",receive,h,str(target/name)]),base64.b64encode(raw).decode())
            require(rc==0 and out.strip()==h,"field tool transfer")
        paste(pc,preparation.render(src["252a",1],PC=pc.upper(),SHA=preparation.BASE),["FIELD_TOOLS_HIDDEN "+pc.upper(),"종료 코드 0"])
        if pc=="pc1":pc1_inventory(c,True)
    def verify(pc):
        text=paste(pc,preparation.render(src["252b",1],PC=pc.upper(),SHA=preparation.BASE),["commit "+preparation.BASE,"종료 코드 0"])
        require(len(re.findall(r"(?m)^FIELD_TOOLS_OK "+pc.upper()+r" [0-9]{8}T[0-9]{6}Z$",text))==1,"field tool result")
        record,=re.findall(r"(?m)^FIELD_TOOLS_RECORD (/etc/saintvision/field-tools/[a-zA-Z0-9-]+) ([a-f0-9]{64})$",text)
        file,digest=record
        rc,actual=c["channels"][pc]("sha256sum <"+shlex.quote(file),"")
        require(rc==0 and actual.split()==[digest,"-"] and all(file!=previous[1] for previous in c.get("field_tool_records",[])),"field check record")
        c.setdefault("field_tool_records",[]).append((pc,*record))
        return True
    c["verify_field_tools"]=verify

def disk_read(text):
    fields=text.split()
    require(len(fields)==8,"disk count")
    for d,part,space in zip(("/srv","/var/lib/docker","/var","/"),fields[::2],fields[1::2]):
        require(part in (d+":/",d+":"+d) and re.fullmatch("[1-9][0-9]*",space),"disk read")

def main(relay_only=False):
    job_channels.hosted()
    import sys
    report=sys.stdout
    import guard_link
    guard=guard_link.create(report)
    complete=False
    start=time.monotonic()
    deadline=start+10800
    step="fixture"
    def phase(name,*details):
        nonlocal start,step
        if name=="DIAG":
            require(details[:1]==("ENROLL",),"unexpected diagnostics")
            print("EXPLORE_ENROLL_DIAG",flush=True,file=report)
            return
        require(not details and isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,60}",name),"phase label")
        guard.stage(name)
        now=time.monotonic()
        print("EXPLORE_DONE",step,round(now-start,3),flush=True,file=report)
        step=name
        start=now
    try:
        guard.begin(Path(os.environ["RUNNER_TEMP"])/"rehearsal-origin.json")
        guard_link.register(guard,Path.cwd())
        if relay_only:print("RELAY_ONLY_LINUX_FIXTURE",flush=True)
        else:print("EXPLORATION_ONLY",preparation.BASE,"PC5_LINUX","26_4_7_TO_26_8_4_NB251",flush=True)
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
        quiet(fx.cmd,"apt-get","install","-yqq","--no-install-recommends","nginx","less","lsof","gnupg","libnss3-tools","tmux","python3-cryptography","openssh-server")
        phase("images")
        from concurrent.futures import ThreadPoolExecutor
        def build(pc):
            body=fx.dockerfile(pc)
            if relay_only and pc in ("pc1","pc4","pc5"):
                body+="\nRUN apt-get update && apt-get install -yqq --no-install-recommends python3-cryptography\n"
            if pc=="pc5":
                body+="\nRUN apt-get update && apt-get install -y --no-install-recommends libicu74 libssl3t64 nginx iproute2 docker.io && (command -v docker || apt-get install -yqq --no-install-recommends docker-cli) && mkdir -p /opt/microsoft/powershell\n"
            if pc=="pc5": body+='\nRUN apt-get update && apt-get install -yqq --no-install-recommends systemd systemd-sysv dbus && mkdir -p /etc/docker && echo \'{"storage-driver":"vfs","iptables":false,"ip6tables":false,"bip":"198.18.5.1/24","ip-forward":false,"ip-masq":false}\' >/etc/docker/daemon.json && systemctl enable docker.service && systemctl mask nginx.service\n'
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
            if p=="pc4" and not relay_only:
                require(os.path.ismount("/srv/trial-wal-far"),"WAL trial filesystem")
                args+=["--mount","type=bind,src=/srv/trial-wal-far,dst=/mnt/trial-wal-far"]
            if p=="pc5":
                # Disposable PC5 uses systemd for cgroup delegation. nginx is masked. Keep the trial keys in this container across stops.
                args+=["--privileged","--cgroupns=private","-v","/var/lib/docker","-v","trial-issuance:/etc/saintvision","-v","trial-issuance:/root/SaintVisionIssuance"]
            init=["/sbin/init"] if p in fx.ENGINES else ["sleep","10800"]
            if p=="pc5":
                args+=["--tmpfs","/run","--tmpfs","/tmp"]
                init=["/sbin/init"]
            ids[p]=docker("run","-d","--name",p,*net,*args,"trial-"+p,*init)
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
        for p in ("pc2","pc4","pc5"):
            for _ in range(60):
                if sp.run(["docker","exec",ids[p],"docker","info"],capture_output=True,timeout=15).returncode==0:break
                time.sleep(1)
            else:raise TimeoutError(p)
        require(len({hostid,*[docker("exec",ids[p],"docker","info","-f","{{.ID}}") for p in (*fx.ENGINES,'pc5')]})==5,"engine reuse")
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
        key=pub("pc5","/run/trial-login","pc1","/etc/trial-register.pub")
        cfg=dict(sha=preparation.BASE,tree=Path("tree").read_text().strip(),branch="ci/codex/s11-link",
                 registration=dict(KEY_FILE="/etc/trial-register.pub",KEY_FP=key,HOST_FP=host,FROM=addr("pc5")))
        cfg["firewall"]=dict(pc3=docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private"),ports="34501,34502")
        ctx=dict(pc1_firewall_review=trial_firewall.check,users=dict(fx.USERS),preparation=blocks,prepare_inputs=cfg)
        phase("channels")
        job_channels.attach(ctx,ids)
        guard_link.seal(guard,ctx,ids,fx.RELEASE)
        print("EXPLORE_PC1_ONLY",fx.RELEASE["pc1"],flush=True,file=report)
        def enters(c):
            if not c.get("s0_result"):phase("NB-225a-key-test" if step=="NB-242" else "NB-225a-revocation")
            require(c is ctx and local("pc5","ssh-keygen","-lf","/run/trial-login.pub").split()[1]==key,"first key drift")
            ip=addr("pc1")
            result=sp.run(["docker","exec",ids["pc5"],"env","LC_ALL=C","ssh","-F","none","-i","/run/trial-login",
                "-l","trialuser","-T","-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes",
                "-oHostKeyAlgorithms=ssh-ed25519","-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none",
                "-oConnectTimeout=10",ip,"echo FIRST_KEY_OK"],capture_output=True,text=True,timeout=20)
            return first_key_result(result,ip)
        ctx["pc1_first_key_enters"]=enters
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
            again=c.get("pc1_access")=="REMOVED"
            check="again" if again else "first"
            encoded=base64.b64encode(("PORTS=34501,34502\nCHECK="+check+"\n"+script).encode()).decode()
            lines=local("pc5","ssh","-F","none","-i","/run/trial-login","-l","trialuser","-T",
                        "-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes",
                        "-oHostKeyAlgorithms=ssh-ed25519","-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none",
                        "-oConnectTimeout=10",addr("pc1"),"echo "+encoded+" | base64 -d | bash").splitlines()
            require(lines[-1]=="END","incomplete")
            rows=[x.split("|",3) for x in lines if x.startswith("R|")]
            require(len(rows)==11 and sorted(int(x[1]) for x in rows)==list(range(11,22)),"row count")
            for _,number,state,_ in rows:
                allowed={"19":("PLACED",) if again else ("OK",),"15":("OK",) if again else ("OK","INSTALL"),"18":("VALUE",),"21":("VALUE",)}
                require(state in allowed.get(number,("OK",)),"NB-225b item "+number)
                print("ITEM",int(number),state,flush=True,file=report)
            if any(x[2] in ("UNREAD","DIFF") for x in rows):return False
            details={x[1]:x[3] for x in rows}
            if not again:
                missing=re.fullmatch(r"missing now: to install:(.*?) not needed on PC1:.*",details["15"])
                require(missing is not None,"NB-225b missing list")
                c["pc1_missing"]=missing[1].split()
                require(bool(c["pc1_missing"])==(dict((n,state) for _,n,state,_ in rows)["15"]=="INSTALL"),"NB-225b missing state")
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
        m.give("pc1",Path.cwd()/"pc1_additions.py","/root/pc1_additions.py")
        ctx["additions_review"]=lambda *args:quiet(fx.additions,*args)
        class Inputs(dict):
            def __missing__(self,k):
                if k=="deb_sha" and step=="NB-238a":
                    self["deb_version"],self[k]=quiet(fx.signed_package,m)
                    require(self[k]=="035f46ef7c74e717ee1136f6483640ddd7295b516086d5c1df9bf5f840044587" and self["deb_version"]=="16.16-0ubuntu0.24.04.1","PG16 pin")
                    return self[k]
                if k=="tool":
                    phase("wheel-transfer-inputs")
                    self.update(quiet(lambda:fx.preparation_inputs(m,repo,self["tree"],self["branch"],standalone_admin=False)))
                    return self[k]
                raise KeyError(k)
        ctx["prepare_inputs"]=Inputs(cfg)
        phase("NB-225a")
        if relay_only:
            import pc1_access,relay_prepare as relay
            ctx.update(phase=phase,pc1_recheck=pc1_access.first_access,owner_kit=relay.ROOT)
            paste=preparation.terminal(ctx,blocks)
            preparation.first_read(ctx,blocks,paste)
            require(enters(ctx) is True,"initial PC1 key")
            paste("pc1",preparation.render(blocks["225a",1],STEP="remove",**cfg["registration"]),
                  ["PC1_KEY_REMOVED","종료 코드 0"],[("종이의 값과 같으면 REMOVE 를 적으세요: ","REMOVE")],True,False)
            require(enters(ctx) is False,"removed key")
            ctx["pc1_access"]="REMOVED"
            phase("relay-runtime")
            archive=sp.check_output(["git","-c","safe.directory="+str(repo),"-C",str(repo),"archive","HEAD","tools","deploy/lan"],stderr=sp.PIPE)
            root=Path("/opt/saintvision/repo")
            def relay_runtime(pc):
                prefix=[] if pc=="pc3" else ["docker","exec","-i",ids[pc]]
                for args,data in [(["install","-d","-m755","/opt/saintvision",root,"/opt/saintvision/venv/bin"],None),
                                  (["tar","-xf","-","-C",root],archive),
                                  (["ln","-s","/usr/bin/python3","/opt/saintvision/venv/bin/python"],None)]:
                    sp.run(prefix+args,input=data,capture_output=True,check=True,timeout=60)
            for pc in ("pc2","pc3","pc4","pc5"):relay_runtime(pc)
            ctx["prepared"]={"pc5":{"repo":root}}
            local("pc5","chmod","700",str(relay.ROOT))
            local("pc5","ssh-keygen","-q","-t","ed25519","-N","","-C","sv-screen","-f","/root/trial-screen")
            private=Path("/root/continuous")
            private.mkdir(mode=0o700)
            screen=private/"screen.pub"
            screen.write_text(local("pc5","cat","/root/trial-screen.pub")+"\n","ascii")
            screen.chmod(0o600)
            ctx.update(private=private,screen_public=screen,screen_key_pin=local("pc5","ssh-keygen","-lf","/root/trial-screen.pub").split()[1])
            for p in ids:docker("network","disconnect","bridge",ids[p])
            for p in ("pc2","pc4"):quiet(m.ssh_server,p)
            if not any(service_active(n) for n in ("ssh.socket","ssh.service")):
                quiet(fx.cmd,"systemctl","start","ssh.socket")
            gateway=cfg["firewall"]["pc3"]
            local("pc5","python3","-I","-c","import socket,sys; s=socket.create_connection((sys.argv[1],22),5); assert s.recv(64).startswith(b'SSH-2.0-'); s.close()",gateway)
            ctx["address"]=dict(pc1=addr("pc1"),pc2=m.address("pc2"),pc3=gateway,pc4=m.address("pc4"))
            ctx["pc5_seen"]={n:addr("pc5") if n=="pc1" else m.address("pc5") for n in ctx["address"]}
            phase("relay-first-three")
            require(quiet(relay.first_three,ctx) is True and set(ctx["relay_pins"])=={"node1","node2","node3"},"relay first three")
            # Short fixture only. No NB-194 installation or inventory evidence.
            phase("relay-only-late-pc1-runtime")
            relay_runtime("pc1")
            phase("relay-resume")
            require(quiet(relay.last_and_probe,ctx) is True and len(ctx["relay_pins"])==4,"relay four")
            phase("relay-complete")
            print("RELAY_ONLY_COMPLETE FOUR_LISTS",flush=True)
            return
        preparation.run(ctx)
        ctx["approved_outbox"]=(ctx["users"]["pc3"],Path(ctx["prepare_inputs"]["transfer"]["OUT"]))
        require(ctx.get("pc1_access")=="REMOVED","initial key still authorized")
        print("EXPLORE_ADMIN_SURROGATE_ONLY",flush=True)
        phase("NB-190c-module")
        sp.run([str(ctx["prepared"]["pc3"]["python"]),"-I","-B","-c","from inv.generated.models import NodeExecutionLimitsV2"],check=True,capture_output=True,timeout=60)
        ctx["phase"]=phase
        phase("release-images")
        import trial_image_inputs
        quiet(trial_image_inputs.receive,ctx,m,ctx["prepared"]["pc3"]["repo"])
        phase("normal-package")
        local("pc5","bash","-ec","install -d -m 755 /opt/saintvision; ln -s /root/issuance/venv /opt/saintvision/venv; test /opt/saintvision/venv/bin/python -ef /root/issuance/venv/bin/python")
        ctx['phase']=phase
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
            **{k:pinned("recovery/"+k+".bash",owner[k]).decode() for k in ("install","entry","folder")})
        ctx["address"]=dict(pc1=addr("pc1"),pc2=m.address("pc2"),pc3=cfg["firewall"]["pc3"],pc4=m.address("pc4"))
        ctx["pc5_seen"]={n:addr("pc5") if n=="pc1" else m.address("pc5") for n in ctx["address"]}
        require(quiet(owner_prepare.place,ctx,Path("/root/SaintVisionIssuance")) is True,"owner kit placement")
        require(ctx.get("owner_kit")==Path("/root/SaintVisionIssuance"),"owner kit path")
        print("OWNER_KIT_PLACED",flush=True,file=report)
        import s1_s4
        phase("pin364-before-cut")
        import s9_s13
        binding=json.loads(Path("input-pins.json").read_bytes())["foundingPin"]["beforeCut"]
        target=Path("/root/pin364.py")
        digest="62b907296656d78b3dc02d4bbbe5277cd6c1146e61dbdf09dfd916925c7f632c"
        require(binding==dict(pc="pc3",path=str(target),uid=0,mode="0600",links=1,sha256=digest),"364 binding")
        s9_s13.install(target,pinned(Path("pin364.py"),digest))
        st=target.lstat()
        require(target.is_file() and not target.is_symlink() and st.st_uid==0 and st.st_nlink==1
                and st.st_mode & 0o7777==0o600,"364 file")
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
                versions=[v.partition("=")[2] for v in image["Config"]["Env"] if v.startswith("PG_VERSION=")]
                require(len(versions)==1 and re.fullmatch(r"16[.]16(?:[-+].+)?",versions[0]),"0074 PostgreSQL version")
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
        quiet(m.ssh_server,"pc2")
        gateway=cfg["firewall"]["pc3"]
        # The runner image may leave the packaged service socket-activated.
        if not any(service_active(n) for n in ("ssh.socket","ssh.service")):
            quiet(fx.cmd,"systemctl","start","ssh.socket")
        hostkey=Path("/etc/ssh/ssh_host_ed25519_key.pub")
        require(hostkey.is_file() and not hostkey.is_symlink() and hostkey.read_text().startswith("ssh-ed25519 "),"PC3 host public key")
        local("pc5","python3","-I","-c","import socket,sys; s=socket.create_connection((sys.argv[1],22),5); assert s.recv(64).startswith(b'SSH-2.0-'); s.close()",gateway)
        print("EXPLORE_PC5_PC3_SSH_READY",flush=True)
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
                   kit=base,driver=base,ref=base/"approved-ref.json",legacy_repo=legacy,issuer=g.ISSUER,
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
        ctx.update(wal_sample=lambda point:wal_sample(ctx,point,report),current_phase=lambda:step,image_mode="approved",login_upgrade=True,manifest=manifest,phase=phase,login_blocks=login,move_blocks=move,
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
        print("EXPLORE_NODE_DOUBLE_BUILD_OK",preparation.BASE,g.pin(g.TRIAL_NODE/"inv-node"),file=report,flush=True)
        import s11_link
        quiet(s11_link.prepare5,ctx,m)
        phase("S1-input")
        checkout_sample(ctx["repo"],"S1-input",report)
        def relay(c,finish):
            require(c is ctx and c.get("s0_result") and "pc1_setup" not in c,"relay context")
            require(("pc2_review" in c)==finish,"relay order")
            require(hashlib.sha256((base/"relay_prepare.py").read_bytes()).hexdigest()==manifest["jobSources"]["relay_prepare.py"],"relay source")
            import relay_prepare
            fn=relay_prepare.finish if finish else relay_prepare.install
            return fn(c,m) is True
        def recheck(c):
            require(c is ctx and c["s0_result"]["admin_cleared"] is True,"PC1 recheck order")
            require(hashlib.sha256((base/"pc1_access.py").read_bytes()).hexdigest()==manifest["jobSources"]["pc1_access.py"],"PC1 source")
            import pc1_access
            phase("S3-PC1-recheck")
            require(pc1_access.first_access(c) is True and c.get("pc1_access")=="REGISTERED","PC1 recheck failed")
            pc1_inventory(c,False)
            phase("S3-PC1-setup")
            return True
        ctx["ssh_service_ready"]=ssh_service_ready
        ctx["pc1_recheck"]=recheck
        ctx.update(relay_install=lambda c:relay(c,False),relay_finish=lambda c:relay(c,True))
        result=quiet(s1_s4.run,ctx)
        require(isinstance(result,tuple) and result[0] is ctx,"S4 handoff")
        phase("S5-input")
        checkout_sample(ctx["repo"],"S5-input",report)
        import continuous_job,s5_s8,trial_screen
        from snapshot_gate import bind_backup
        require(ctx["owner_kit"]==Path("/root/SaintVisionIssuance") and ctx["relay_tables_ready"] is True,"S4 relay")
        ctx["middle_blocks"]={tuple(n.split(".")):pinned(base/"middle"/n,h).decode() for n,h in manifest["middle"].items()}
        ctx["job_deadline"]=deadline
        for pc in ("pc1","pc2","pc4"):
            ctx["middle"].setdefault("dirs",{})[pc]=Path("/root/continuous-middle")
            local(pc,"mkdir","-m","0700","/root/continuous-middle")
        resources=ctx["s0_result"]["resources"]
        capacity={"NODE"+str(i):resources["node"+str(i)] for i in range(1,6)}
        ctx.setdefault("later",{}).update(capacity=dict(capacity))
        def review_limits(text,pin):
            rows=[x for x in text.splitlines() if re.match(r"^node[1-5] [|]",x)]
            require(len(rows)==5 and all(row.startswith(k.lower()+" | "+v+" | ") for row,(k,v) in zip(rows,capacity.items())),"S0 resource drift")
            args=dict(capacity,PUBLIC=ctx["config_dir"]/"renewal-public.json",STEP="table",TABLE_SHA="none",OUT="none")
            again=s5_s8.Middle(ctx).block("190c","pc3","NODE_LIMITS_OK table",**args)
            return re.findall(r"(?m)^TABLE_SHA256 ([a-f0-9]{64})$",again)==[pin] and rows==[x for x in again.splitlines() if re.match(r"^node[1-5] [|]",x)]
        ctx["approve_limits"]=review_limits
        ctx["surrogates"].append("Synthetic limits review against S0 resources and a second reading")
        bind_backup(ctx)
        evidence=dict(zip(result[1][1],result[1][2],strict=True))
        for path,digest in ctx["s0_result"]["originals"].values():
            require(evidence.setdefault(path,digest)==digest,"inconsistent S0 and S3 pins")
        import s9_s13
        requests=["CP.csr","chain.pem",*(s+".csr" for s in s9_s13.SLOTS)]
        for name in requests:
            source=ctx["public"]/name
            require(source.resolve(strict=True)==source and source.is_file(),"S3 issuance input")
            digest=s5_s8.pin(source)
            require(evidence.setdefault(source,digest)==digest,"inconsistent issuance pins")
        require(ctx["chain_sha"]==evidence[ctx["public"]/"chain.pem"],"S3 chain drift")
        ctx["middle"].update(postgres=ctx["pg_ids"]["pc4"],pg_digest=ctx["pg_digest"],pins=evidence)
        gate=ctx["workspace_gate"]
        gate.check(gate.version)
        with trial_screen.browser(ctx,m) as current:
            require(current is ctx,"browser context")
            phase("S5-S8")
            continuous_job.connect(ctx,s5_s8.run,result[1])
            gate.after_kill()
            phase("S8-owner")
            checkout_sample(ctx["repo"],"S8-owner",report)
            ctx["later"]["home5"]=ctx["owner_kit"]
            import s9_s13
            for name in ("s9_blocks.py","s9_closure.py","s9_s13.py"):
                pinned(base/name,manifest["jobSources"][name])
            ctx["later_blocks"]={}
            for name,digest in manifest["later"].items():
                label,i=name.split(".")
                source=base/name if (label,int(i)) in blocks else base/"later"/name
                ctx["later_blocks"][label,int(i)]=pinned(source,digest).decode()
            require(continuous_job.part_pins(ctx["later_blocks"])==manifest["later"],"later source drift")
            marker="ISSUANCE_FOLDERS_READY node3 5"
            folders=s1_s4.paste(ctx,"pc3","271a",dict(TENANT=ctx["tenant"]),marker)
            require([line for line in folders.splitlines() if line.startswith("ISSUANCE_FOLDERS_READY")]==[marker],"271a PC3")
            ctx["pc3_issuance_ready"]=ctx["tenant"]
            require(owner_prepare.run(ctx) is True,"owner custody")
            def db_log(label,*unused):
                if label in ("CHECK_S13_SERVERS_FIVE_ONLINE_CLOSED","CHECK_S13_BOOT_FOUR_NODE5_ON","CHECK_PC5_BOOT_CALL","S13_LINUX_EMPTY_ENGINE_WINDOWS_K1_UNVERIFIED"):
                    print(label,file=report,flush=True)
            ctx["db_log"]=db_log
            quiet(s11_link.prepare8,ctx,s9_s13.Later(ctx))
            phase("S9-input")
            tool=Path("/root/s9/plan47.py")
            tool.parent.mkdir(mode=0o700)
            s9_s13.install(tool,pinned(base/"plan47.py",manifest["fieldTools"]["plan47/plan47.py"]))
            st=tool.lstat()
            require(tool.is_file() and not tool.is_symlink() and st.st_uid==0 and st.st_nlink==1
                    and st.st_mode & 0o7777==0o600,"plan47 file")
            ctx["later"]["plan47"]=tool
            phase("S9-plan")
            checkout_sample(ctx["middle"]["repos"]["pc3"],"S9-plan",report)
            out,registered=quiet(continuous_job.start_plan,ctx)
            phase("S9-issue")
            s5_s8.room(ctx)
            folder=priv/"s3"
            for name in requests:
                source=ctx["public"]/name
                data=pinned(source,evidence[source])
                dest=folder/name
                if name.endswith(".csr") and name!="CP.csr":
                    s1_s4.send_text(ctx,"pc2",data,dest,evidence[source])
                require(s1_s4.remote(ctx,"pc2","sha256sum <"+str(dest)).split()==[evidence[source],"-"],"PC2 issuance drift")
            rollback=tool.parent/"begin_rollback.py"
            s9_s13.install(rollback,pinned(base/rollback.name,manifest["rollbackTool"]))
            rollback.chmod(0o700)
            ctx["later"].update(transfer_key=ctx["key_files"]["transfer"],chain=folder/"chain.pem",
                csr={slot:folder/(slot+".csr") for slot in ("CP",*s9_s13.SLOTS)},final=priv/"founding-final",
                backup=priv/"s11-backup",stopped=priv/"s11-stopped",
                rollback=dict(OWNER=ctx["founding_owner"],ROLLBACK=rollback,TOOL_PYTHON=s5_s8.PY))
            later=s9_s13.Later(ctx)
            quiet(later.issue,out,registered)
            phase("S11-backup")
            quiet(later.stop_and_backup)
            import linux_boot_probe
            checked=linux_boot_probe.bind(ctx,later)
            require(quiet(s11_link.run,ctx,later,out,registered) is ctx,"S13 context")
            require(checked==list(s9_s13.SLOTS[:-1]),"Linux checks")
            print("S13_LINKED_SAME_LEDGER LINUX_PC5 NO_S14 WINDOWS_K1_UNVERIFIED",file=report,flush=True)
            phase("S14-input")
            raise RuntimeError("next stage not supplied")
    except Exception as exc:
        import traceback
        frames=[]
        cause=exc
        for _ in range(6):
            frames.extend((Path(t.filename).name,t.lineno) for t in traceback.extract_tb(cause.__traceback__)
                          if Path(t.filename).parent.resolve()==Path.cwd())
            nested=cause.__cause__ or cause.__context__
            if nested is None:break
            cause=nested
        # Never print command arguments, terminal buffers or exception messages.
        category=type(cause).__name__
        if category in ("EOF","TIMEOUT","CalledProcessError","RuntimeError","ValueError","KeyError","AssertionError","FileNotFoundError","PermissionError","TypeError"):
            print("EXPLORE_CAUSE",category,flush=True)
        print("EXPLORE_FRAMES",*[str(n)+":"+str(i) for n,i in frames if re.fullmatch(r"[a-z0-9_]+[.]py",n)],flush=True)
        print("EXPLORE_STOP",step,round(time.monotonic()-start,3),type(exc).__name__,flush=True)
        raise SystemExit(1) from None
    else:
        complete=not relay_only
    finally:
        # A partial run (including relay-only) cannot claim an acceptance pass.
        if guard.finish(complete=complete) is not True:
            raise SystemExit(1) from None

if __name__=="__main__":
    import sys
    require(sys.argv[1:] in ([],["--relay-only"]),"mode")
    main(sys.argv[1:]==["--relay-only"])
