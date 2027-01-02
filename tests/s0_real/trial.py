"""The preparation day, or S0 after it, on one disposable machine. Only marks are printed."""
import json, os, re, subprocess as sp, sys, time, traceback
from pathlib import Path
HERE=Path(__file__).resolve().parent; sys.path.insert(0,str(HERE))
REF="refs/heads/ci/claude/s0-real"
assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_ACTIONS"]=="true" and os.environ["GITHUB_REF"]==REF and os.geteuid()==0
import job_channels, pc1_access, preparation, s0, prepare_fixture as f, s0_fixture as g
say=lambda *a:print(*a,flush=True)
start=time.monotonic()
def at(name):
    global start
    say("DONE",name,round(time.monotonic()-start,1)); start=time.monotonic()
ran=[]
hide=lambda s:re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{32,}|SHA256:\S+|AAAA\S+|[\w-]+\.ts\.net","#",s)[:200]
def why_trip(real,pc,script):
    """After NB-191a's round trip has failed: the same text again with each line shown, then ssh's own reasons. Never counted as a run."""
    head="( start || exit\nP4="
    assert script.count(head)==1
    rc,text=real(pc,script.replace(head,"( start || exit\nset -x\nP4="))
    for line in text.replace("\r","").splitlines()[-30:]: say("  TRACE",hide(line))
    rc,text=real(pc,"ssh -v -n -T -o BatchMode=yes -o IdentitiesOnly=yes -i ~/.ssh/copy -o StrictHostKeyChecking=yes -o GlobalKnownHostsFile=/dev/null -o UserKnownHostsFile=$HOME/known trial-pc4 'id -u; ls -ld saintvision-share'")
    for line in text.replace("\r","").splitlines()[-30:]: say("  CLIENT",hide(line))
def watched(ctx):
    """Name each block as it ends. Values stay out of the log; a stop shows only the block's own refusal line."""
    names={re.sub(r"\s+","",v)[-120:]:k for k,v in {**ctx.get("preparation",{}),**ctx.get("s0",{})}.items() if k[0] not in ("T0","T1")}
    real=ctx["prompt"]
    def prompt(pc,script,steps=()):
        rc,text=real(pc,script,steps)
        flat=re.sub(r"\s+","",script)
        label=[k for part,k in names.items() if part in flat]
        ran.append((script,rc,text.replace("\r","").splitlines()))
        say("BLOCK",pc,"+".join(k[0]+"."+str(k[1]) for k in label) or "helper","code",rc)
        if rc:
            for line in text.splitlines()[-25:]:
                if re.search("중단|STOP|rror|refused|denied|not found|No such|Unable|E: |종료 코드",line): say("  SAID",re.sub(r"(?:\d{1,3}\.){3}\d{1,3}|[0-9a-f]{32,}|[\w-]+\.ts\.net","#",line)[:180])
        if rc and "echo BACKUP_ROUNDTRIP_OK" in script: why_trip(real,pc,script)
        return rc,text
    ctx["prompt"]=ctx["paste"]=prompt
    ctx["user_prompt"]=lambda pc,script,steps=():prompt(pc+"-user",script,steps)
def main(mode):
    blocks={tuple([k.rsplit(".",1)[0],int(k.rsplit(".",1)[1])]):v for k,v in json.loads((HERE/"blocks.json").read_bytes()).items()}
    repo,legacy=Path(os.environ["CLEAN"]),Path(os.environ["LEGACY"])
    for p in (repo,legacy): sp.run(["git","config","--global","--add","safe.directory",str(p)],check=True)
    f.host(); at("host")
    m=f.Machines(); ids=m.start(); at("machines")
    ctx=dict(users=dict(f.USERS),answer=lambda who:{"login-admin":SECRET[0]}[who])
    SECRET=[None]
    if mode!="s0": m.outside(True)
    for pc,user in f.USERS.items():
        if pc!="pc3": m.sh(pc,"id "+user+" 2>/dev/null || useradd -m -s /bin/bash -G docker "+user)
    job_channels.attach(ctx,ids)
    if mode=="trip":
        # Only NB-191a's round trip between the two ordinary accounts, for a quick answer. The preparation job runs it in its place.
        values=f.transfer(m); ctx["preparation"]={("191a",2):blocks["191a",2]}; watched(ctx)
        rc,text=ctx["user_prompt"]("pc3",blocks["T0",1]+"\n"+preparation.render(blocks["191a",2],**values),())
        assert rc==0 and "BACKUP_ROUNDTRIP_OK" in text.replace("\r","").splitlines(),"round trip"
        say("TRIP_PASS"); return
    if mode!="s0":
        cfg=f.preparation_inputs(m,repo,f.cmd("git","-C",repo,"rev-parse","HEAD^{tree}"),REF.removeprefix("refs/heads/")); at("inputs")
        host=m.ssh_server("pc1"); addr=m.address("pc1")
        m.sh("pc5","umask 077; ssh-keygen -q -t ed25519 -N '' -C synthetic -f /run/login; cat >/run/known",data=addr+" "+" ".join(host.split()[:2])+"\n")
        mine=m.on("pc5","cat","/run/login.pub"); m.sh("pc1","cat >/run/register.pub; chmod 644 /run/register.pub",data=mine+"\n")
        print_of=lambda pc,p:m.on(pc,"ssh-keygen","-lf",p).split()[1]
        cfg["registration"]=dict(KEY_FILE="/run/register.pub",KEY_FP=print_of("pc5","/run/login.pub"),HOST_FP=print_of("pc1","/etc/ssh/ssh_host_ed25519_key.pub"),FROM=m.address("pc5"))
        cfg["firewall"]=dict(pc3=f.docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private"),ports="34501,34502")
        cfg["deb_version"],cfg["deb_sha"]=f.signed_package(m)
        later=f.pc5(m,cfg)
        def pc5(c,n,raw):
            say("SURROGATE",n); return True if n=="225b" else later(n)   # NB-225b ran for real in its own trial
        ctx.update(preparation={k:v for k,v in blocks.items()},prepare_inputs=cfg,pc5_surrogate=pc5,pc1_first_key_enters=f.first_key(m,f.USERS["pc1"],addr),pc1_firewall_review=lambda c,t:"== nft" in t,
                   pc1_os_install=f.pc1_install(m),additions_review=f.additions)
        watched(ctx); at("keys")
        preparation.run(ctx); m.outside(False); at("preparation"); say("PREPARATION_PASS",len(ctx["surrogates"]),"PC1",ctx["pc1_access"])
        # Only what this rehearsal owns of S3: the same key again. The setup tool belongs to the relay step.
        assert pc1_access.first_access(ctx) is True and ctx["pc1_access"]=="REGISTERED"; at("S3 first access"); say("S3_ACCESS_PASS")
    else:
        f.cmd("bash","-euc","install -d -m755 /opt/saintvision; git clone -q --no-hardlinks "+str(repo)+" /opt/saintvision/repo; cd /opt/saintvision/repo; git checkout -q --detach "+f.PRODUCT+"; chown -R root:root .; python3 -m venv ../venv; ../venv/bin/pip -q install -r requirements-backend.txt; cp -r services/control-plane /var/cp; ../venv/bin/pip -q install /var/cp; chmod 755 /srv")
        for pc in f.ENGINES: m.sh(pc,"chmod 755 /opt /srv")
        ctx["prepared"]=True; at("pc3 tools only")
    if mode=="prep": return
    address=f.docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private")
    ctx["s0_inputs"],SECRET[0],other=g.inputs(m,repo,legacy,"/opt/saintvision/venv/bin/python",address); at("S0 inputs")
    ctx.update(s0=blocks,s0_review=g.review,pc5_surrogate=lambda c,n,raw:(say("SURROGATE",n),True)[1],pc5_resource=g.pc5_resource(m),pc5_login_dns=g.pc5_names(m,address))
    watched(ctx)
    # Someone else is still waiting to register a phone: S0 must refuse, and the administrator must still be signed out.
    other(True)
    try: s0.run(ctx)
    except RuntimeError as e: assert "S0 terminal pc3" in str(e),e
    else: raise AssertionError("another person's waiting registration was accepted")
    # Counted only if NB-200t itself read one waiting person, and NB-166 then signed the administrator out.
    (_,_,seen),(_,rc166,last)=ran[-2:]
    assert "PORTAL_MATCH 1 OTHER_OTP_PENDING 1" in seen and "OK S0_LOGIN" not in seen and rc166==0 and "ADMIN_SESSION_CLEARED" in last,"stopped elsewhere"
    assert "s0_result" not in ctx and sp.run(["docker","exec","sv-idp","test","-e","/opt/keycloak/.keycloak/kcadm.config"]).returncode==1
    say("REFUSED another person waiting, administrator signed out"); other(False)
    for n in ("read","checked"): ctx["s0_inputs"]["old_db"][n]+="2"
    s0.run(ctx); at("S0")
    r=ctx["s0_result"]; assert len(r["records"])==4 and len(r["resources"])==5 and r["admin_cleared"]
    say("S0_PASS",r["wal_reference"],sorted(r["records"]),sorted(r["resources"]))
if __name__=="__main__":
    try: main(sys.argv[1])
    except BaseException as e:
        say("STOP",type(e).__name__,re.sub(r"[0-9a-f]{32,}","#",str(e))[:120],*(f"{Path(x.filename).name}:{x.lineno}" for x in traceback.extract_tb(e.__traceback__))); sys.exit(1)
