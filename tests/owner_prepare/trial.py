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

SERVER="""set -eu
mkdir -p /run/sshd
test -s /etc/ssh/ssh_host_ed25519_key || ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key
ss -Hltn 'sport = :22' | grep -q . || /usr/sbin/sshd -o PasswordAuthentication=no -o PermitRootLogin=no
cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub
"""
def access(c,m,seen):
    """Stand-in for A0 and A1: the field's own account() and rules, one-line pins and the tables that Test-NewLogin.ps1 writes."""
    k=c["owner_sources"]["access"]; account=re.search(r"(?ms)^account\(\) \{.*?^\}\n",k["sv-access.sh"].decode("utf8"))[0]
    def call(pc,script,data=None):
        rc,text=c["channels"][pc](script,data or ""); assert rc==0,(pc,rc); return text
    call("pc5","umask 077; mkdir /root/SvSsh; for n in issue owner; do ssh-keygen -q -t ed25519 -N '' -C synthetic -f /root/SvSsh/$n; done")
    key={n:call("pc5","cut -d' ' -f2 /root/SvSsh/"+n+".pub").strip() for n in ("issue","owner")}; sites={}; c["relay_public"]={n+".pub":"ssh-ed25519 "+v+"\n" for n,v in key.items()}
    for i in range(1,5):
        pc,slot="pc%d"%i,"node%d"%i; issue=i in (2,3)
        host=re.search("(?m)^(ssh-ed25519 \\S+)$",call(pc,SERVER))[1]; c.setdefault("relay_pins",{})[slot]=host
        call("pc5","umask 077; cat >"+str(FIVE/(slot+".known")),slot+" "+host+"\n")
        user="sv-issue" if issue else c["relay_users"][pc]
        sites[slot]=dict(host=c["address"][pc],user=user,port=22,alias=slot,knownHosts=str(FIVE/(slot+".known")),identity="/root/SvSsh/"+("issue" if issue else "owner"))
        v=o.variables(KEY=key["issue" if issue else "owner"],FROM=seen[pc],U=user,SLOT=slot)
        if issue:
            call(pc,account+v+"""set -eu; umask 022
account sv-issue "/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C sudo -n /opt/saintvision/issuance-transfer-$SLOT" "$KEY" "$FROM"
umask 077; cat >/root/rules; visudo -cf /root/rules; install -o root -g root -m 0440 /root/rules /etc/sudoers.d/sv-issue; rm /root/rules; visudo -c >/dev/null
""",k["sudoers-sv-issue-"+slot].decode())
        else:
            call(pc,v+"""set -eu; H="$(getent passwd "$U" | cut -d: -f6)"; install -d -o "$U" -g "$U" -m 700 "$H/.ssh"
printf 'from="%s",no-agent-forwarding,no-port-forwarding,no-X11-forwarding ssh-ed25519 %s sv-owner\\n' "$FROM" "$KEY" >"$H/.ssh/authorized_keys"
chown "$U:$U" "$H/.ssh/authorized_keys"; chmod 600 "$H/.ssh/authorized_keys"
""")
    for name,slots in (("issuance-transfer.json",("node2","node3")),("recovery-owners.json",("node1","node4"))):
        call("pc5","umask 077; cat >"+str(FIVE/name),json.dumps({n:sites[n] for n in slots},sort_keys=True,separators=(",",":")))

def main():
    hosted()
    start=time.monotonic()
    m=fx.Machines(); m.ids={}
    fx.docker("network","create","trial-private"); fx.docker("volume","create","five")
    for p in ("pc1","pc2","pc4","pc5"):
        text=fx.dockerfile(p)
        if p=="pc5":text+="RUN apt-get update -qq && apt-get install -yqq --no-install-recommends python3-cryptography\n"
        if p=="pc2":text+="RUN apt-get update -qq && apt-get install -yqq --no-install-recommends libpam-systemd python3-venv && useradd -m -s /bin/bash trialuser\n"
        fx.docker("build","-q","-t","trial-"+p,"-",data=text)
        more=["-v","five:/etc/saintvision","-v","five:"+str(FIVE)] if p=="pc5" else []
        m.ids[p]=fx.docker("run","-d","--name",p,"--network","trial-private","--tmpfs","/run","--tmpfs","/tmp",*more,*(["--cgroupns=private","--privileged",*sum((["-v",v] for v in ("/etc","/srv","/opt","/root","/var/lib/docker")),[])] if p=="pc2" else []),"trial-"+p,*(["/sbin/init"] if p=="pc2" else ["sleep","3600"]))
    for _ in range(90):
        if sp.run(["docker","exec",m.ids["pc2"],"docker","info"],capture_output=True,timeout=20).returncode==0:break
        time.sleep(1)
    else:raise TimeoutError("pc2 engine")
    print("MACHINES",round(time.monotonic()-start),flush=True)
    user=dict(pc1="trialuser",pc4="trialsetup")
    for p,u in user.items():m.sh(p,"useradd -m -s /bin/bash "+u)
    m.sh("pc4","apt-get --version >/dev/null")
    fx.docker("cp",str(REPO),m.ids["pc5"]+":/root/product"); m.sh("pc5","chown -R root:root /root/product; chmod -R go-w /root/product")
    # What NB-194 leaves on PC2 and PC3: the checkout, its two tool folders beside it, and on PC2 the real environment.
    m.sh("pc2","install -d -m 755 /opt/saintvision; chmod 755 /opt; mkdir -m 700 /root/key-code /root/private")
    fx.docker("cp",str(REPO),m.ids["pc2"]+":/opt/saintvision/repo")
    beside="chown -R root:root repo; chmod -R go-w repo; mkdir -p deploy; cp -R repo/tools tools; cp -R repo/deploy/lan deploy/lan"
    for name,text in (("folders",beside),("venv","python3 -IB -m venv venv"),("package","venv/bin/python -Im pip -q install cryptography==50.0.1")):
        done=sp.run(["docker","exec","-i",m.ids["pc2"],"bash","-euc","cd /opt/saintvision; "+text],capture_output=True,text=True,timeout=300)
        if done.returncode:
            print("SETUP_FAILED",name,done.returncode,re.sub(r"(?:\d{1,3}\.){3}\d{1,3}","#",(done.stdout+done.stderr)[-900:]),flush=True)
            raise SystemExit("setup of the test machine")
    for n in ("sv-keytime.sh","pc2_code_check.py"):m.sh("pc2","umask 077; cat >/root/key-code/"+n,data=(HERE/n).read_text("utf8"))
    for p in ("pc1","pc4","pc5"):m.sh(p,"mkdir -p /opt/saintvision/venv/bin; ln -s /usr/bin/python3 /opt/saintvision/venv/bin/python")
    for d in ("/opt","/etc"):os.chmod(d,0o755)
    probe=os.umask(0); os.umask(probe)
    Path("/opt/saintvision/venv/bin").mkdir(parents=True)
    print("SEEN pc3 umask %03o, tool folder %o"%(probe,os.stat("/opt/saintvision").st_mode&0o7777),flush=True)
    # The field folder is root-owned and not writable by others; the block itself refuses anything else.
    for d in ("/opt/saintvision","/opt/saintvision/venv","/opt/saintvision/venv/bin"):os.chmod(d,0o755)
    Path("/opt/saintvision/venv/bin/python").symlink_to("/usr/bin/python3")
    sp.run(["cp","-r",str(REPO),"/opt/saintvision/repo"],check=True)
    sp.run("umask 022; cd /opt/saintvision; "+beside,shell=True,check=True)
    sp.run("/usr/bin/python3 -c 'import cryptography' || { apt-get -qq update; apt-get install -yqq python3-cryptography; }",shell=True,check=True)
    os.umask(0o077); TRUST.mkdir(parents=True); os.chmod("/etc/saintvision",0o755)
    m.sh("pc2","umask 077; mkdir -p "+str(TRUST))
    key=lambda path:"mkdir -p "+str(path.parent)+"; openssl genpkey -algorithm ed25519 | openssl pkcs8 -topk8 -v2 aes-256-cbc -passout pass:"+secrets.token_hex(16)+" -out "+str(path)+"; "
    m.sh("pc2","umask 077; "+"".join(key(Path("/var/lib/saintvision-issuance")/n/"encrypted.key") for n in ("root","issuer")))
    m.sh("pc5","umask 077; "+"".join(key(FIVE/n) for n in ("bootstrap/encrypted.key","transfer/encrypted.key","writer-operator/operator.pk8","approval-mode/writer-operator/operator.pk8")))
    c=dict(relay_users=user,users=dict(pc4="nobody"),tenant=TENANT,epoch=EPOCH,trust=TRUST,middle=dict(repos=dict(pc2="/opt/saintvision/repo",pc3="/opt/saintvision/repo",pc5="/root/product"),dirs=dict(pc2="/root/private"),access="/root/key-code"),middle_blocks={},
           later=dict(home5=FIVE),later_blocks={(n,1):t for n,t in json.loads((HERE/"blocks.json").read_bytes()).items()},owner_sources=o.collect(HERE/"kit",HERE/"sv-access"),
           address={**{p:m.address(p) for p in ("pc1","pc2","pc4")},"pc3":fx.docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private")})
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
    def shown():
        text=m.sh("pc2","/usr/bin/python3 -ISB /root/key-code/pc2_code_check.py inventory trialuser")
        return re.fullmatch("INVENTORY_ONLY ([0-9a-f]{64})",text)[1]
    timers=lambda:set(m.sh("pc2","systemctl list-units --type=timer,socket,service --state=active --no-legend --plain | awk '{print $1}' | grep -E '^(apt-|cron|unattended|snapd|dpkg|fwupd|.*timer$)' || true").split())
    free=lambda:m.sh("pc2","test ! -e /var/lib/sv-keytime/held && echo FREE")=="FREE"
    def stopped(why):
        try:o.run(c)
        except RuntimeError as e:assert why in str(e),str(e)
        else:raise AssertionError("went on")
        assert free() and timers()==before_units and "owner_custody" not in c
        assert not m.sh("pc2","ls /etc/saintvision/node-transition-approval/issuance/sealed")
    try:
        bare=shown()
        assert o.place(c,FIVE) is True
        kit=shown(); assert kit!=bare        # so the list has to be taken after the kit
        entry=c["owner_sources"]["entry"]; blank="<PC2는 node2, PC3은 node3>"
        for slot,want in (("node2",0),("node3",1),("node4",2)):
            rc,text=c["channels"]["pc2"](entry.replace(blank,slot),""); assert rc==want and ("TRANSFER_ENTRY_READY node2" in text)==(want==0),(slot,rc)
        assert shown()==kit
        m.sh("pc2","cp -a /opt/saintvision/issuance-transfer-node2 /root/was; echo >>/opt/saintvision/issuance-transfer-node2")
        rc,text=c["channels"]["pc2"](entry.replace(blank,"node2"),""); assert rc==1 and "READY" not in text
        m.sh("pc2","cp -a /root/was /opt/saintvision/issuance-transfer-node2; test -z \"$(ls -A /opt/saintvision | grep '^.entry')\"")
        assert shown()==kit; print("RESULT entry: again the same, other slot and other content refused",flush=True)
        access(c,m,{p:m.address("pc5") for p in ("pc1","pc2","pc3","pc4")})
        check=shown(); assert check!=kit        # and after A1 on PC2
        print("RESULT the code list changes with A1 on PC2",flush=True)
        refused=0
        for path,change in [(str(FIVE/n),e) for n in ("issuance-transfer.json","recovery-owners.json") for e in ("s/\"host\":\"[^\"]*\",//","s/\"port\":22,//","s/\"port\":22/\"port\":2222/","s/\"host\":\"/&1/")]+[(str(FIVE/"node4.known"),"d"),(str(FIVE/"node2.known"),"s/node2 ssh-ed25519 AAAA/&B/"),("/root/SvSsh/owner","d"),("/root/SvSsh/issue","d")]:
            m.sh("pc5","cp -p "+path+" /root/was; sed -i '"+change+"' "+path+"; ! cmp -s "+path+" /root/was")
            try:o.run(c)
            except RuntimeError as e:assert str(e)=="pc5 command",str(e); refused+=1
            else:raise AssertionError("went on with "+path)
            m.sh("pc5","cp -p /root/was "+path+"; rm /root/was")
        m.sh("pc2","test ! -e /var/lib/sv-keytime/held && test ! -e "+str(TRUST/"issuance")); m.sh("pc5","test ! -e "+str(FIVE/"issuance"))
        assert refused==12; print("RESULT tables, pins and keys: 12 changes refused before the lock and the seal",flush=True)
        folder=c["owner_sources"]["folder"]
        rc,_=c["channels"]["pc1"](folder,""); assert rc==2
        rc,_=c["channels"]["pc4"]("runuser -l trialsetup -c 'mkdir -m 755 sv-recovery'",""); assert rc==0
        rc,text=c["channels"]["pc4"](cmd("runuser","-l","trialsetup","-c",folder),""); assert rc==1 and "READY" not in text
        m.sh("pc4","rmdir /home/trialsetup/sv-recovery"); print("RESULT folder: root and open folder refused",flush=True)
        c["middle"]["code_check"]=dict(T="/root/key-code/pc2_code_check.py",CHECK="0"*64,OPERATOR="trialuser")
        before_units=timers(); assert before_units
        stopped("NB-227"); print("RESULT other-code: nothing sealed, lock taken back, timers",len(before_units),flush=True)
        c["middle"]["code_check"]["CHECK"]=check
        fx.docker("exec","-d",m.ids["pc2"],"python3","-c","import time;open('/proc/self/comm','w').write('atd');time.sleep(3000)")
        m.sh("pc2","for i in 1 2 3 4 5; do ! pgrep -x atd >/dev/null || exit 0; sleep 1; done; exit 1")
        stopped("not clear"); print("RESULT not-clear: nothing sealed, lock taken back",flush=True)
        m.sh("pc2","pkill -x atd")
        assert o.run(c) is True
        assert free() and timers()==before_units and shown()==check
        print("RESULT sealed inside the key use; the code list is unchanged",flush=True)
    except BaseException:
        hide=lambda t:re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|AAAA[A-Za-z0-9+/=]+","#",t)
        for pc,rc,text in seen[-3:]:print("SEEN",pc,rc,hide(text),flush=True)
        raise
    # The same program started as written in the procedure, in a shell that did not get NB-T1.
    m.sh("pc2","env -u PYTHONDONTWRITEBYTECODE python3 /opt/saintvision/owner_custody.py nothing >/dev/null 2>&1 || true")
    made_by=m.sh("pc2","find /opt/saintvision/tools /opt/saintvision/deploy -name __pycache__ | wc -l")
    print("RESULT without-NB-T1: list changed",shown()!=check,"cache folders",made_by,flush=True)
    made=c["owner_custody"]
    assert len(set(made.values()))==3
    print("RESULT prepared",round(time.monotonic()-start),flush=True)
    # A second preparation and a second origin are refused, and nothing already kept changes.
    before=m.sh("pc4","sha256sum /home/trialsetup/sv-recovery/*")
    try:o.run(c)
    except RuntimeError as e:assert "already prepared" in str(e)
    else:raise AssertionError("prepared twice")
    done=sp.run(["/usr/bin/python3","/opt/saintvision/owner_custody.py","origin",TENANT,EPOCH,made["pc2"],made["pc5"]],capture_output=True,text=True)
    assert done.returncode==1 and done.stderr.startswith("STOP: owner recovery not confirmed"),done
    assert m.sh("pc4","sha256sum /home/trialsetup/sv-recovery/*")==before
    print("RESULT second-refused",flush=True)
    # Both copies open with nothing but the tool's own format, and hold no readable key.
    for pc,u,role in (("pc4","trialsetup","pc2"),("pc1","trialuser","pc5")):
        text=m.sh(pc,"stat -c '%a %U' /home/"+u+"/sv-recovery /home/"+u+"/sv-recovery/*; ! grep -l 'PRIVATE KEY' /home/"+u+"/sv-recovery/*")
        assert text.splitlines()==["700 "+u,"600 "+u],text
        box=json.loads(m.sh(pc,"cat /home/"+u+"/sv-recovery/*")); assert (box["role"],box["tenant"])==(role,TENANT)
    print("RESULT copies-private",flush=True)
    # The transfer login gives no shell, and the key does not work from another address.
    line="ssh -F none -T -n -i /root/SvSsh/issue -oBatchMode=yes -oIdentitiesOnly=yes -oStrictHostKeyChecking=yes -oHostKeyAlias=node2 -oUserKnownHostsFile=/root/SaintVisionIssuance/node2.known -oGlobalKnownHostsFile=none sv-issue@"+c["address"]["pc2"]
    text=m.sh("pc5",line+" id 2>&1 || true"); assert "uid=" not in text and "STOP: transfer not confirmed" in text,text
    m.sh("pc1","mkdir -p /root/SvSsh /root/SaintVisionIssuance")
    for n in ("SvSsh/issue","SaintVisionIssuance/node2.known"):m.sh("pc1","umask 077; cat >/root/"+n,data=m.on("pc5","cat","/root/"+n)+"\n")
    text=m.sh("pc1",line+" id 2>&1 || true"); assert "Permission denied" in text,text
    print("RESULT login-limited",flush=True)
    log=sp.run(["bash","-c","cat /etc/saintvision/node-transition-approval/issuance/recovery/*/origin.json"],capture_output=True,text=True).stdout
    assert json.loads(log)==dict(tenant=TENANT,epoch=EPOCH,pc2=made["pc2"],pc5=made["pc5"])
    print("RESULT origin; OWNER_TRIAL_DONE 13",round(time.monotonic()-start),flush=True)
main()
