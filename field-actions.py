"""Field adapters. The signed inputs bind independently obtained evidence to one generation."""
import argparse,datetime as dt,hashlib,json,os,re,smtplib,ssl,subprocess,sys,time
from email.message import EmailMessage
from pathlib import Path
from urllib import request,parse
def require(ok):
    if not ok:raise ValueError()
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def load(p):return json.loads(Path(p).read_text(encoding="utf-8-sig"))
def signed(c,role):
    spec=c["records"][role];p=Path(spec["file"])
    operator=c["operator_primary"].upper()
    require(re.fullmatch("[A-F0-9]{40}|[A-F0-9]{64}",operator) and spec["primary"].upper()!=operator)
    raw=p.read_bytes()
    status=subprocess.check_output(["gpgv","--status-fd","1","--keyring",str(Path(c["keyring"]).resolve()),spec["signature"],"-"],input=raw,stderr=subprocess.DEVNULL,timeout=8).decode("ascii",errors="replace")
    valid=[s.split() for s in status.splitlines() if s.startswith("[GNUPG:] VALIDSIG ")]
    require(len(valid)==1 and valid[0][-1]==spec["primary"] and bool(re.fullmatch("[A-Fa-f0-9]{40,64}",spec["primary"])))
    rec=json.loads(raw);now=time.time()
    require(rec["role"]==role and rec["generation"]==c["generation"] and rec["issued"]<=now<rec["until"] and rec["issued"]>=c["not_before"])
    keys={"candidate":("approval","cipher","database"),"new-browser-login":("login","logout"),
          "normal-release":("step12","loss","config_sha","restored","clock_ok"),"reopen":("decision","incident")}
    fields=keys.get(role)
    if role.startswith("audit-"):fields=("incident","start","end","changes","gaps","continuous")
    if role.startswith("stage-"):fields=("result",)
    require(fields and isinstance(rec["evidence"],list) and len(rec["evidence"])==1)
    h=rec["evidence"][0];require(re.fullmatch("[0-9a-f]{64}",h))
    blob=(Path(c["objects"])/h).read_bytes()
    require(hashlib.sha256(blob).hexdigest()==h)
    obj=json.loads(blob)
    require(obj["schema"]=="field-observation/1" and obj["role"]==role and obj["generation"]==rec["generation"])
    for name in fields:
        require(type(obj[name]) is type(rec[name]) and obj[name]==rec[name])
    if role.startswith("audit-"):
        require(type(obj["gaps"]) is int and type(obj["changes"]) is int and type(obj["continuous"]) is bool)
        require(obj["end"]>=obj["start"] and obj["entries"]==[] and obj["missing_intervals"]==[]
                and obj["changes"]==0 and obj["gaps"]==0 and obj["continuous"] is True)
    return rec
def fenced(c):
    res=json.loads(subprocess.check_output(c["target_command"],timeout=30,text=True))
    require(res["machine"]==c["target_machine"] and res["transaction"]==c["generation"] and res["closed"] is True and
            res["phase"] in ("unattempted","failed-before-opening") and re.fullmatch("[0-9a-f]{64}",res["journalHash"]))
    return res
def http(c,k):
    url=c[k];u=parse.urlsplit(url)
    require(u.scheme=="https" and not u.username and not u.password and not u.query)
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self,*args):return None
    op=request.build_opener(request.ProxyHandler({}),NoRedirect(),request.HTTPSHandler(context=ssl.create_default_context(cafile=c["ca"])))
    with op.open(url,timeout=7) as res:require(res.status==200);return json.load(res)
def notify(c,text):
    require(c["smtp_host"] in c["allowed_internal_relays"] and len(text)<512)
    msg=EmailMessage();msg["Subject"]="Login guard "+c["generation"];msg["From"]=c["from"];msg["To"]=c["to"]
    msg.set_content(text+"\nCheck both source hosts: sudo python3 -B /opt/idp-cutover/writer_probe.py /etc/idp-cutover/writer.json")
    with smtplib.SMTP(c["smtp_host"],c["smtp_port"],timeout=8) as s:
        s.starttls(context=ssl.create_default_context(cafile=c["ca"]));require(not s.send_message(msg))
def execute(c,action,args):
    g=c["generation"]
    if action=="target":return fenced(c)
    if action in ("archive","launchers","writer"):
        k={"archive":"engine.py","launchers":"launch-inventory.py","writer":"writer_probe.py"}[action]
        return json.loads(subprocess.check_output([sys.executable,"-B",str(Path(__file__).parent/"cutover-backup"/k),c[action+"_config"]],timeout=45))
    if action=="candidate":
        e=signed(c,"candidate");a=load(Path(c["release_dir"])/"approval.json")
        require(e["approval"]==sha(Path(c["release_dir"])/"approval.json") and a["backup"]==e["cipher"])
        subprocess.run([sys.executable,"-I","-B",str(Path(__file__).with_name("release_gate.py")),c["release_dir"],e["approval"],e["database"]],stdout=subprocess.DEVNULL,check=True,timeout=25)
        return dict(transaction=g,cipher=e["cipher"],verified=True)
    if action=="return":
        e=signed(c,"new-browser-login");require(e["logout"] is True and e["login"] is True and time.time()-e["issued"]<120)
        require(http(c,"discovery")["issuer"]==c["issuer"])
        # Protected read plus unauthenticated negative control, not a port-only test.
        tool=Path(__file__).parent/"field-supplement/api_probe.py"
        proof=json.loads(subprocess.check_output([sys.executable,"-I","-B",str(tool),c["api_config"],"old"],timeout=20))
        require(proof["authenticated"] is True and proof["ready"] is True)
        return dict(transaction=g,login=True,attested=['browser login/logout'],measured=['issuer','authenticated API','readiness'])
    if action in ("notify","owner-alert"):
        notify(c," ".join(args) or "Inspect the maintenance window now");return dict(relayAccepted=True,ownerReceived='unverified')
    if action=="stage":
        stage=args[0];e=signed(c,"stage-"+stage);require(time.time()-e["issued"]<=10 and e["result"]=="verified")
        return dict(stage=stage,generation=g,verified=True,basis='signed attestation and matching evidence file')
    require(len(args)>=2 and args[0]==g and bool(re.fullmatch("[0-9a-fA-F-]{36}",args[1])))
    ans=dict(generation=g,nonce=args[1])
    if action=="recovery":
        auth=signed(c,"reopen");require(auth["decision"]=="reopen" and sha(c["gateway_config"])==c["freeze_sha"])
        signers=set()
        for host in ("archive","source","target"):
            role="audit-"+host;e=signed(c,role);signers.add(c["records"][role]["primary"])
            require(e["start"]<=c["publication_utc"] and time.time()-90<=e["end"]<=time.time() and
                    type(e["changes"]) is int and e["changes"]==0 and e["gaps"]==0 and e["continuous"] is True and e["incident"]==auth["incident"])
        require(len(signers)==3)
        return dict(ans,measured=['freeze configuration hash','three audit files and event counts'],attested=['audit coverage','owner decision'],completeSincePublication=True,allThreeAccountLedgersUnchanged=True,freezeConfigurationVerified=True,ownerApproved=True)
    if action=="normal":
        if "-VerifyListening" in args:
            require(http(c,"discovery")["issuer"]==c["issuer"] and sha(c["gateway_config"])==c["normal_sha"])
            return dict(ans,healthy=True)
        e=signed(c,"normal-release");require(e["step12"]=="closed" and e["loss"]=="accepted" and e["config_sha"]==c["normal_sha"] and
            e["restored"]==c["latest_cutover_hash"] and e["clock_ok"] is True)
        return dict(ans,measured=['signed record and evidence file match'],attested=['restore','clock','loss acceptance','step closure'],step12Closed=True,latestRestoreVerified=True,ownerAcceptedLoss=True,normalRouteReviewed=True,clockVerified=True)
    raise ValueError()
if __name__=="__main__":
    try:print(json.dumps(execute(load(sys.argv[1]),sys.argv[2],sys.argv[3:])))
    except Exception:sys.exit("FIELD_EVIDENCE_UNAVAILABLE")
