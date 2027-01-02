"""The real recovery kit over real SSH on one disposable runner. The six keys are synthetic. No product data, no renewal."""
from pathlib import Path
import json,os,re,secrets,subprocess as sp,sys,time
sys.path.insert(0,str(Path(__file__).resolve().parent))
import job_channels,owner_prepare as o,prepare_fixture as fx
from s5_s8 import cmd

REF="refs/heads/ci/claude/owner-prepare"
def hosted():
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_REF"]==REF and os.geteuid()==0
job_channels.hosted=o.hosted=hosted
HERE=Path(__file__).resolve().parent
REPO=Path(os.environ["PRODUCT_TREE"])
TENANT,EPOCH="11111111-1111-4111-8111-111111111111","22222222-2222-4222-8222-222222222222"
TRUST=Path("/etc/saintvision/node-transition-approval")
FIVE=Path("/root/SaintVisionIssuance")

def main():
    hosted()
    start=time.monotonic()
    m=fx.Machines(); m.ids={}
    fx.docker("network","create","trial-private"); fx.docker("volume","create","five")
    for p in ("pc1","pc2","pc4","pc5"):
        text=fx.dockerfile(p)
        if p=="pc5":text+="RUN apt-get update -qq && apt-get install -yqq --no-install-recommends python3-cryptography\n"
        fx.docker("build","-q","-t","trial-"+p,"-",data=text)
        more=["-v","five:/etc/saintvision","-v","five:"+str(FIVE)] if p=="pc5" else []
        m.ids[p]=fx.docker("run","-d","--name",p,"--network","trial-private","--tmpfs","/run","--tmpfs","/tmp",*more,"trial-"+p,"sleep","3600")
    print("MACHINES",round(time.monotonic()-start),flush=True)
    user=dict(pc1="trialuser",pc4="trialrestore")
    for p,u in user.items():m.sh(p,"useradd -m -s /bin/bash "+u)
    m.sh("pc4","apt-get --version >/dev/null")
    for p in ("pc2","pc5"):
        fx.docker("cp",str(REPO),m.ids[p]+":/root/product"); m.sh(p,"chown -R root:root /root/product; chmod -R go-w /root/product")
    local=Path("/root/product"); sp.run(["cp","-r",str(REPO),str(local)],check=True); sp.run("chown -R root:root /root/product; chmod -R go-w /root/product",shell=True,check=True)
    for p in ("pc1","pc2","pc4","pc5"):m.sh(p,"mkdir -p /opt/saintvision/venv/bin; ln -s /usr/bin/python3 /opt/saintvision/venv/bin/python")
    for d in ("/opt","/etc"):os.chmod(d,0o755)
    probe=os.umask(0); os.umask(probe)
    Path("/opt/saintvision/venv/bin").mkdir(parents=True)
    print("SEEN pc3 umask %03o, tool folder %o"%(probe,os.stat("/opt/saintvision").st_mode&0o7777),flush=True)
    # The field folder is root-owned and not writable by others; the block itself refuses anything else.
    for d in ("/opt/saintvision","/opt/saintvision/venv","/opt/saintvision/venv/bin"):os.chmod(d,0o755)
    Path("/opt/saintvision/venv/bin/python").symlink_to("/usr/bin/python3")
    sp.run("/usr/bin/python3 -c 'import cryptography' || { apt-get -qq update; apt-get install -yqq python3-cryptography; }",shell=True,check=True)
    os.umask(0o077); TRUST.mkdir(parents=True); os.chmod("/etc/saintvision",0o755)
    m.sh("pc2","umask 077; mkdir -p "+str(TRUST))
    key=lambda path:"mkdir -p "+str(path.parent)+"; openssl genpkey -algorithm ed25519 | openssl pkcs8 -topk8 -v2 aes-256-cbc -passout pass:"+secrets.token_hex(16)+" -out "+str(path)+"; "
    m.sh("pc2","umask 077; "+"".join(key(Path("/var/lib/saintvision-issuance")/n/"encrypted.key") for n in ("root","issuer")))
    m.sh("pc5","umask 077; "+"".join(key(FIVE/n) for n in ("bootstrap/encrypted.key","transfer/encrypted.key","writer-operator/operator.pk8","approval-mode/writer-operator/operator.pk8")))
    c=dict(users=user,tenant=TENANT,epoch=EPOCH,trust=TRUST,middle=dict(repos={p:"/root/product" for p in ("pc2","pc3","pc5")}),middle_blocks={},
           later=dict(home5=FIVE),later_blocks={},owner_sources=o.collect(HERE/"kit",HERE/"sv-access"),
           address={**{p:m.address(p) for p in m.ids},"pc3":fx.docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private")})
    job_channels.attach(c,m.ids)
    seen=[]
    for name in ("channels",):
        for pc,call in list(c[name].items()):
            def watch(script,stdin,call=call,pc=pc):
                rc,text=call(script,stdin)
                if rc:seen.append((pc,rc,text[-900:]))
                return rc,text
            c[name][pc]=watch
    paste=c["paste"]
    def typed(pc,script,steps=()):
        rc,text=paste(pc,script,steps); seen.append((pc,rc,text))
        return rc,text
    c["paste"]=typed
    try:assert o.run(c) is True
    except BaseException:
        hide=lambda t:re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|AAAA[A-Za-z0-9+/=]+","#",t)
        for pc,rc,text in seen[-3:]:print("SEEN",pc,rc,hide(text),flush=True)
        raise
    made=c["owner_custody"]
    assert len(set(made.values()))==3
    print("RESULT prepared",round(time.monotonic()-start),flush=True)
    # A second preparation and a second origin are refused, and nothing already kept changes.
    before=m.sh("pc4","sha256sum /home/trialrestore/sv-recovery/*")
    try:o.run(c)
    except RuntimeError as e:assert "already prepared" in str(e)
    else:raise AssertionError("prepared twice")
    done=sp.run(["/usr/bin/python3","/opt/saintvision/owner_custody.py","origin",TENANT,EPOCH,made["pc2"],made["pc5"]],capture_output=True,text=True)
    assert done.returncode==1 and done.stderr.startswith("STOP: owner recovery not confirmed"),done
    assert m.sh("pc4","sha256sum /home/trialrestore/sv-recovery/*")==before
    print("RESULT second-refused",flush=True)
    # Both copies open with nothing but the tool's own format, and hold no readable key.
    for pc,u,role in (("pc4","trialrestore","pc2"),("pc1","trialuser","pc5")):
        text=m.sh(pc,"stat -c '%a %U' /home/"+u+"/sv-recovery /home/"+u+"/sv-recovery/*; ! grep -l 'PRIVATE KEY' /home/"+u+"/sv-recovery/*")
        assert text.splitlines()==["700 "+u,"600 "+u],text
        box=json.loads(m.sh(pc,"cat /home/"+u+"/sv-recovery/*")); assert (box["role"],box["tenant"])==(role,TENANT)
    print("RESULT copies-private",flush=True)
    # The transfer login gives no shell, and the key does not work from another address.
    line="ssh -F none -T -n -i /root/SvSsh/issue -oBatchMode=yes -oIdentitiesOnly=yes -oStrictHostKeyChecking=yes -oHostKeyAlias=sv-node2-issue -oUserKnownHostsFile=/root/SvSsh/known-sv-node2-issue -oGlobalKnownHostsFile=none sv-issue@"+c["address"]["pc2"]
    text=m.sh("pc5",line+" id 2>&1 || true"); assert "uid=" not in text and "STOP: transfer not confirmed" in text,text
    m.sh("pc1","mkdir -p /root/SvSsh",); 
    for n in ("issue","known-sv-node2-issue"):m.sh("pc1","umask 077; cat >/root/SvSsh/"+n,data=m.on("pc5","cat","/root/SvSsh/"+n)+"\n")
    text=m.sh("pc1",line+" id 2>&1 || true"); assert "Permission denied" in text,text
    print("RESULT login-limited",flush=True)
    log=sp.run(["bash","-c","cat /etc/saintvision/node-transition-approval/issuance/recovery/*/origin.json"],capture_output=True,text=True).stdout
    assert json.loads(log)==dict(tenant=TENANT,epoch=EPOCH,pc2=made["pc2"],pc5=made["pc5"])
    print("RESULT origin; OWNER_TRIAL_DONE 5",round(time.monotonic()-start),flush=True)
main()
