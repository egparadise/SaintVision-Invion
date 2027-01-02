"""Disposable stand-ins for the preparation day and S0. Hosted runner only. Every value is synthetic.
The runner (Ubuntu 26.04) is PC3. PC1, PC2 and PC4 are system containers with an engine of their own; PC5 is Linux."""
from hashlib import sha256
from pathlib import Path
import json, os, re, secrets, shlex, subprocess as sp, time
from concurrent.futures import ThreadPoolExecutor

HERE=Path(__file__).resolve().parent
PRODUCT="825de23c349467ee959921bf426ded0194bdb7a8"
USERS={"pc1":"trialuser","pc3":"trialcopy","pc4":"trialrestore"}
BASE="systemd systemd-sysv dbus docker.io openssh-server openssh-client sudo procps iproute2 git jq curl openssl ca-certificates gnupg tar gzip findutils util-linux passwd adduser python3"
EXTRA={"pc1":"docker-compose-v2 nftables","pc2":"python3-cryptography","pc4":"perl","pc5":"python3-venv","ubuntu24":""}
RELEASE={"pc1":"26.04","pc2":"26.04","pc4":"24.04","pc5":"24.04","ubuntu24":"24.04"}
def pc1_release(env):
    if "EXPLORE_PC1_24" not in env:return "26.04"
    if not (env["EXPLORE_PC1_24"]=="1" and env.get("PACKAGE_KIND")=="rehearsal"
            and env.get("GITHUB_REF")=="refs/heads/ci/codex/field-linkage"):
        raise RuntimeError("PC1 24.04 is exploration only")
    return "24.04"
RELEASE["pc1"]=pc1_release(os.environ)
ENGINES=("pc1","pc2","pc4")

def need(ok,why):
    if not ok: raise RuntimeError("fixture: "+why)
def cmd(*a,data=None,limit=600,**kw):
    r=sp.run(list(map(str,a)),input=data,text=True,capture_output=True,timeout=limit,**kw)
    if r.returncode:
        last=(r.stderr.strip().splitlines() or [""])[-1]
        last=re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{32,}","#",last)[:160]
        print("FIXTURE_COMMAND",Path(str(a[0])).name,a[1] if len(a)>1 else "",r.returncode,last,flush=True)
        raise RuntimeError("fixture command")
    return r.stdout.strip()
def docker(*a,**kw): return cmd("docker",*a,**kw)
def dockerfile(pc):
    text="FROM ubuntu:"+RELEASE[pc]+"\nENV container=docker DEBIAN_FRONTEND=noninteractive\n"
    if pc=="ubuntu24": return text+"RUN apt-get update -qq && apt-get install -yqq --no-install-recommends ca-certificates python3\n"
    if pc=="pc5": return text+"RUN apt-get update -qq && apt-get install -yqq --no-install-recommends openssh-client openssl git ca-certificates python3 python3-venv procps\n"
    return text+("RUN apt-get update -qq && apt-get install -yqq --no-install-recommends "+BASE+" "+EXTRA[pc]+" && apt-get -yqq upgrade && mkdir -p /run/sshd /etc/docker"
        " && (command -v docker || apt-get install -yqq --no-install-recommends docker-cli)"
        " && echo '{\"storage-driver\":\"vfs\",\"iptables\":false,\"bridge\":\"none\",\"ip-forward\":false,\"ip-masq\":false}' >/etc/docker/daemon.json"
        " && systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target ssh.socket ssh.service && systemctl enable docker.service\n")

class Machines:
    """ids for job_channels.attach, plus the inputs each stage needs."""
    def start(self):
        roles=list(RELEASE)
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(lambda p:docker("build","-q","-t","trial-"+p,"-",data=dockerfile(p)),roles))
        docker("network","create","trial-private")
        self.ids={}
        for p in roles:
            if p in ENGINES:
                self.ids[p]=docker("run","-d","--name",p,"--network","trial-private","--cgroupns=private","--privileged","--tmpfs","/run","--tmpfs","/tmp",
                                   *sum((["-v",v] for v in ("/etc","/srv","/opt","/root","/var/lib/docker")),[]),"trial-"+p,"/sbin/init")
            else: self.ids[p]=docker("run","-d","--name",p,"--network","trial-private","trial-"+p,"sleep","10800")
        host=docker("info","-f","{{.ID}}")
        for p in ENGINES:
            for _ in range(90):
                r=sp.run(["docker","exec",self.ids[p],"docker","info","-f","{{.ID}}"],capture_output=True,text=True,timeout=20)
                if r.returncode==0 and r.stdout.strip(): break
                time.sleep(1)
            else: raise TimeoutError("engine "+p)
            need(r.stdout.strip()!=host,"shared engine "+p)
        return self.ids
    def on(self,pc,*a,data=None): return docker("exec","-i",self.ids[pc],*a,data=data)
    def sh(self,pc,text,data=None): return self.on(pc,"bash","-euc",text,data=data)
    def address(self,pc): return docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',self.ids[pc])
    def outside(self,on):
        """Package and source downloads need a way out during the preparation day only."""
        for pc in self.ids: docker("network","connect" if on else "disconnect","bridge",self.ids[pc])
    def give(self,pc,source,target,mode="0600"):
        """One file into a machine, root-owned."""
        self.sh(pc,"umask 077; mkdir -p -- "+shlex.quote(str(Path(target).parent))+"; cat >"+shlex.quote(str(target))+"; chmod "+mode+" "+shlex.quote(str(target)),data=Path(source).read_text("utf8"))
    def ssh_server(self,pc):
        self.sh(pc,"mkdir -p /run/sshd; test -s /etc/ssh/ssh_host_ed25519_key || ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key; /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no")
        return self.on(pc,"cat","/etc/ssh/ssh_host_ed25519_key.pub")

def host():
    """This runner as a fresh PC3: no PostgreSQL of its own, official package list, Compose 5.7.0."""
    need(os.geteuid()==0 and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","hosted root")
    need('VERSION_ID="26.04"' in Path("/etc/os-release").read_text(),"PC3 release")
    Path("/etc/apt/sources.list.d/ubuntu.sources").write_text("".join(
        f"Types: deb\nURIs: http://{h}.ubuntu.com/ubuntu/\nSuites: {s}\nComponents: main universe restricted multiverse\nSigned-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n\n"
        for h,s in (("archive","resolute resolute-updates"),("security","resolute-security"))))
    apt=["apt-get","-o","Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources","-o","Dir::Etc::sourceparts=-","-qq","-y"]
    env=dict(os.environ,DEBIAN_FRONTEND="noninteractive")
    cmd(*apt,"update",env=env)
    have=[p for p in ("postgresql-client-18","postgresql-18","postgresql-client-common","libpq5") if sp.run(["dpkg","-s",p],capture_output=True).returncode==0]
    if have: cmd(*apt,"purge",*have,env=env)
    need(not any(Path("/usr/lib/postgresql").glob("*/bin/*")),"old PostgreSQL remains")
    cmd(*apt,"install","--no-install-recommends","fuse3","python3-venv",env=env)
    for p in ("/opt","/srv","/etc"):
        sp.run(["setfacl","-b","-k",p],capture_output=True); os.chmod(p,0o755)
    plug=Path("/usr/libexec/docker/cli-plugins/docker-compose")
    plug=plug if plug.exists() else Path("/usr/local/lib/docker/cli-plugins/docker-compose")
    plug.parent.mkdir(parents=True,exist_ok=True)
    new=plug.with_name("new-compose")
    cmd("curl","-fsSL","--retry","3","https://github.com/docker/compose/releases/download/v5.7.0/docker-compose-linux-x86_64","-o",new)
    need(sha256(new.read_bytes()).hexdigest()=="7758048ad38e580f22559603312874fec8bb638d021a9e64182385fc17cc12a2","Compose download")
    new.chmod(0o755); new.replace(plug)
    for spare in Path("/").glob("home/*/.docker/cli-plugins/docker-compose"): spare.unlink()
    Path("/root/.docker/cli-plugins/docker-compose").unlink(missing_ok=True)
    need(docker("compose","version","--short").removeprefix("v")=="5.7.0","Compose version")
    cmd("useradd","-m","-s","/bin/bash",USERS["pc3"])
    # The runner's /home hands down an ACL that overrides umask. A fresh PC3 has none.
    mine="/home/"+USERS["pc3"]; cmd("setfacl","-R","-b","-k",mine); os.chmod(mine,0o750)

def wheels(m,repo):
    """One approved folder per Python. Built where that Python is, listed once, copied by stream."""
    def build(run,put,version):
        need(run("python3 -IB -c 'import sys; print(str(sys.version_info.major)+chr(46)+str(sys.version_info.minor))'")==version,"wheel producer")

        for f in ("requirements-backend.txt","requirements-test.txt","requirements-core.txt"): put(f)
        run("python3 -m venv /var/wheel-maker && mkdir -p /srv/wheels && cd /srv/wheel-source && /var/wheel-maker/bin/python -Im pip -q download --only-binary=:all: -d /srv/wheels -r requirements-backend.txt 'setuptools>=77' wheel"
            " && cd /srv/wheels && export LC_ALL=C && sha256sum -- *.whl >SHA256SUMS && chown -R root:root . && chmod 755 . && chmod 644 *")
        return run("sha256sum </srv/wheels/SHA256SUMS").split()[0]
    local=lambda t:cmd("bash","-euc",t)
    Path("/srv/wheel-source").mkdir(parents=True,exist_ok=True)
    def here(f): (Path("/srv/wheel-source")/f).write_bytes((repo/f).read_bytes())
    with ThreadPoolExecutor(2) as pool:
        new=pool.submit(build,local,here,"3.14")
        old=pool.submit(build,lambda t:m.sh("pc5",t),lambda f:m.give("pc5",repo/f,"/srv/wheel-source/"+f),"3.12")
        new,old=new.result(),old.result()
    def copy(source,target):
        a=sp.Popen([*source,"tar","-C","/srv","-cf","-","wheels"],stdout=sp.PIPE)
        b=sp.run(["docker","exec","-i",m.ids[target],"bash","-euc","tar -C /srv --no-same-owner -xf -; chmod 755 /srv/wheels"],stdin=a.stdout,capture_output=True,timeout=300)
        a.stdout.close(); need(a.wait()==0 and b.returncode==0,"wheels to "+target)
    result={"pc3":("/srv/wheels",new)}
    for pc in ("pc1","pc2","pc4"):
        modern=RELEASE[pc]=="26.04"
        expected="(3, 14)" if modern else "(3, 12)"
        need(RELEASE[pc] in ("24.04","26.04") and m.sh(pc,"python3 -IB -c 'import sys; print(sys.version_info[:2])'")==expected,"wheel target "+pc)
        copy([] if modern else ["docker","exec",m.ids["pc5"]],pc)
        result[pc]=("/srv/wheels",new if modern else old)
    return result

def first_key(m,user,addr):
    """Does PC5's first key enter PC1? Only a refusal by PC1 is a no. Anything else that goes wrong is an error."""
    def enters(ctx):
        r=sp.run(["docker","exec",m.ids["pc5"],"ssh","-F","none","-T","-i","/run/login","-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes","-oHostKeyAlgorithms=ssh-ed25519",
                  "-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none","-oConnectTimeout=10",user+"@"+addr,"echo IN"],capture_output=True,text=True,timeout=40)
        if r.returncode==0 and r.stdout=="IN\n": return True
        need(r.returncode==255 and "Permission denied (" in r.stderr,"PC1 did not answer the first key")
        return False
    return enters

def access(m,user,addr,registered):
    """The owner's kit in the ordinary account's folder. Names and keys as the setup tool asks for them."""
    home="/home/"+user+"/sv-access"
    m.sh("pc5","umask 077; cd /run; for n in read relay; do ssh-keygen -q -t ed25519 -N '' -C synthetic -f $n-key; done; openssl genpkey -algorithm ed25519 -out first-key.pem; openssl pkey -in first-key.pem -pubout -out first.pub")
    pin=m.sh("pc5","openssl pkey -pubin -in /run/first.pub -outform DER | sha256sum").split()[0]
    for f in sorted((HERE/"sv-access").iterdir()): m.give("pc1",f,home+"/"+f.name,"0644")
    def put(name,text): m.sh("pc1","cat >"+home+"/"+name,data=text.strip()+"\n")
    put("agent-old.pub"," ".join(registered.split()[:2]))
    for a,b in (("read-key.pub","agent-read.pub"),("relay-key.pub","relay.pub")): put(b," ".join(m.on("pc5","cat","/run/"+a).split()[:2]))
    put("bootstrap.pub",m.on("pc5","cat","/run/first.pub")); put("bootstrap.spki-sha256",pin)
    m.sh("pc1",f"chown -R {user}:{user} {home}; chmod 700 {home}; chmod 644 {home}/*; echo '{user} ALL=(ALL:ALL) NOPASSWD: ALL' >/etc/sudoers.d/trialsetup; chmod 440 /etc/sudoers.d/trialsetup; visudo -c >/dev/null")
    def proof(ctx):
        """PC5 really comes in with both new keys. The forced commands decide what runs."""
        ssh=lambda who,key,word:sp.run(["docker","exec",m.ids["pc5"],"ssh","-F","none","-T","-i","/run/"+key,"-oBatchMode=yes","-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes",
             "-oHostKeyAlgorithms=ssh-ed25519","-oUserKnownHostsFile=/run/known","-oGlobalKnownHostsFile=none","-oConnectTimeout=10",who+"@"+addr,word],capture_output=True,text=True,timeout=40)
        a,b=ssh("sv-read","read-key","disk"),ssh("sv-relay","relay-key","id")
        return a.returncode==0 and "Avail" in a.stdout and b.returncode==64 and "refused" in b.stderr
    return dict(script=home+"/sv-access.sh",pin=pin,script_sha=sha256((HERE/"sv-access/sv-access.sh").read_bytes()).hexdigest()),proof

def transfer(m):
    """PC3's ordinary account reaches PC4's with its own key and a pinned host key."""
    u3,u4=USERS["pc3"],USERS["pc4"]
    m.sh("pc4",f"id {u4} 2>/dev/null || useradd -m -s /bin/bash -G docker {u4}; install -d -o {u4} -g {u4} -m 700 /home/{u4}/.ssh /home/{u4}/saintvision-share")
    key=m.ssh_server("pc4"); home="/home/"+u3; ip=m.address("pc4")
    cmd("bash","-euc",f"umask 077; cd {home}; mkdir -m 700 .ssh out; setfacl -b -k .ssh out; chmod 700 .ssh out; ssh-keygen -q -t ed25519 -N '' -C synthetic -f .ssh/copy; cat >known; printf 'Host trial-pc4\\n HostName {ip}\\n User {u4}\\n' >.ssh/config; chown -R {u3}:{u3} .ssh out known; chmod 600 .ssh/copy .ssh/config known",data=ip+" "+" ".join(key.split()[:2])+"\n")
    for name,mode in ((".ssh","700"),("out","700"),(".ssh/copy","600"),(".ssh/config","600"),("known","600")):
        need(cmd("stat","-c","%U:%a",home+"/"+name)==u3+":"+mode,"PC3 account "+name)
    m.sh("pc4",f"umask 077; cat >/home/{u4}/.ssh/authorized_keys; chown {u4}:{u4} /home/{u4}/.ssh/authorized_keys",data=Path(home+"/.ssh/copy.pub").read_text())
    return dict(P4="trial-pc4",OUT=home+"/out",DEST=f"/home/{u4}/saintvision-share",KNOWN=home+"/known",KEY=home+"/.ssh/copy")

def preparation_inputs(m,repo,tree,branch,*,standalone_admin=True,defer_pc1=False):
    """Everything preparation.run reads except the key registration, the firewall review and the names of the channels."""
    tool="/root/field/check_field_additions.py"
    raw=HERE/"check_field_additions.py"
    for pc in ("pc2","pc4"): m.give(pc,raw,tool)
    Path(tool).parent.mkdir(mode=0o700,exist_ok=True); Path(tool).write_bytes(raw.read_bytes()); os.chmod(tool,0o600)
    for pc in (("pc2","pc4") if defer_pc1 else ("pc1","pc2","pc4")): m.sh(pc,"install -d -o root -g root -m 0755 /opt/saintvision; chmod 755 /opt /srv")
    Path("/opt/saintvision").mkdir(mode=0o755); os.chmod("/opt/saintvision",0o755)
    # The person at PC1 is an administrator. Typing the password at the prompt is not rehearsed.
    if standalone_admin:m.sh("pc1","echo '"+USERS["pc1"]+" ALL=(ALL:ALL) NOPASSWD: ALL' >/etc/sudoers.d/trialadmin; chmod 440 /etc/sudoers.d/trialadmin; visudo -c >/dev/null")
    return dict(sha=PRODUCT,tree=tree,branch=branch,tool={pc:tool for pc in ("pc1","pc2","pc3","pc4")},wheels=wheels(m,repo),transfer=transfer(m),
                pc5=dict(repo="/root/issuance/product",python="/root/issuance/venv/bin/python",tool="/root/issuance/product/tools/founding_prepare.py"))

def signed_package(m):
    """The digest a second person reads from Ubuntu's signed list, apart from the block's own download."""
    text=m.sh("ubuntu24","apt-get -qq update; apt-cache show postgresql-client-16 | awk '/^Version: /{v=$2} /^SHA256: /{print v,$2; exit}'")
    need(re.fullmatch(r"16\.\S+ [0-9a-f]{64}",text),"signed list")
    return text.split()

WANTED=dict(pc2={"age","python3-venv"},pc3={"age","python3-venv","sshfs","tmux"},pc3pg={"postgresql-client-16"},pc4={"age","postgresql-client-16","python3-pip-whl"})
def additions(ctx,role,lines):
    """Stand-in for the installer's owner: only new packages, and nothing that the role does not ask for or need."""
    if role=="pc1":
        items=[x.split() for x in lines if x.startswith("ADD ")]
        wanted={"age","python3-pip-whl","python3-setuptools-whl",{"26.04":"python3.14-venv","24.04":"python3.12-venv"}[RELEASE["pc1"]]}
        if not items or any(len(x)!=4 or x[1] not in wanted or not re.fullmatch("[a-f0-9]{64}",x[3]) for x in items):return None
        pins=re.findall(r"(?m)^CHECK_ADDITIONS pc1 ([0-9a-f]{64})$","\n".join(lines))
        return pins[0] if len(pins)==1 else None
    new=[x.split()[1] for x in lines if x.startswith("Inst ")]
    print("ADDITIONS",role,len(new),flush=True)
    if not new or not set(new)<=WANTED[role]|{"libpq5","postgresql-client-common","python3-pip-whl","python3-setuptools-whl","libevent-core-2.1-7t64","libutempter0","libfuse3-4"}|{x for x in new if re.match(r"python3\.1\d-venv$",x)}:
        print("ADDITIONS_UNEXPECTED",role,sorted(new),flush=True); return None
    found=re.findall(r"(?m)^CHECK_ADDITIONS "+role+r" ([0-9a-f]{64})$","\n".join(lines))
    return found[0] if len(found)==1 else None

def pc5(m,ctx_inputs):
    """What the PC5 blocks leave behind, on Linux. This never counts as a run of the Windows blocks."""
    def later(n):
        if n=="224": return m.sh("pc5","python3 -ISB -c 'import sys,venv,ensurepip,ssl;print(sys.version_info[:2])'")=="(3, 12)"
        if n=="194":
            m.sh("pc5","umask 077; mkdir -p /root/issuance; cd /root/issuance; git init -q source; cd source; git fetch -q --depth 1 https://github.com/egparadise/SaintVision-Invion.git "+PRODUCT+"; git checkout -q --detach FETCH_HEAD; test \"$(git rev-parse HEAD)\" = "+PRODUCT+
                 "; git checkout-index --all --prefix=/root/issuance/product/; python3 -Im venv /root/issuance/venv; P=/root/issuance/venv/bin/python; cp -r ../product/services/control-plane ../build"
                 "; $P -Im pip -q install --no-index --find-links /srv/wheels -r ../product/requirements-backend.txt; $P -Im pip -q install --no-index --find-links /srv/wheels --no-deps ../build; $P -Im pip check >/dev/null; $P -IB -c 'import inv,cryptography,psycopg'")
            return True
        if n in ("199a",): return True
        return False
    return later
