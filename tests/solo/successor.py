"""Hosted isolated Linux roles. Only fixed result codes leave the runner."""
from s9_s13 import *
from installation_access import session
import os,shutil,subprocess as sp,contextlib
HERE=Path(__file__).parent
BASE_DIR=H.parent
OLD_PUBLIC=BASE_DIR/'founding-public-full'
S3=BASE_DIR/'founding-public'
OUT=H/'plan-full'
blocks=json.loads((HERE/'extra.json').read_bytes())
def setup(c):
    hosted()
    source=c['public']
    S3.mkdir(mode=0o700)
    OLD_PUBLIC.mkdir(mode=0o700)
    for f in source.iterdir():
        if f.is_dir():
            assert f.name in ('root','issuer')
            continue
        if f.name=='history.json':continue
        assert b'PRIVATE KEY' not in f.read_bytes()
        for dest in (S3,OLD_PUBLIC):install(dest/f.name,f.read_bytes())
    closure=c['trust']/'issuance/bootstrap'/c['tenant']/'closure.json'
    assert pin(closure)==c['closure_pin']
    install(OLD_PUBLIC/'history.json',json.dumps(dict(history=json.loads(closure.read_bytes())['body']['history']),sort_keys=True,separators=(',',':')).encode())
    install(OLD_PUBLIC/'root.pem',(c['private']/'root.pem').read_bytes())
    c['public']=OLD_PUBLIC
    install(Path('/root/pin364.py'),(HERE/'pin364.py').read_bytes())
    (c['trust']/'issuance/founding-plan').mkdir(mode=0o700,exist_ok=True)
    for i in range(1,6):
        pc='pc'+str(i)
        f='node'+str(i)+'.json'
        src=c['private']/'s3/node3/public' if i==3 else Path('/root/local-node/public')
        dest=Path('/root/SaintVisionIssuance') if i==5 else BASE_DIR
        target=dest/'founding-node/public'/f
        rc,out=c['channels'][pc]('set -eu; umask 077; '+cmd(PY,'-IB','-c',INSTALL,src/f,target,pin(S3/f)),'')
        assert rc==0
    c['db_log']('CHECK_PUBLIC_AND_LOCAL_FIVE')
def short(c):
    # Separate operation created entirely in memory. The reference product output is never edited.
    import uuid
    from datetime import timedelta
    import founding_prepare as fp
    from s9_closure import verify
    import s9_s13
    s9_s13.attach(c)
    assert verify(c)
    ref=c['private']/'reference-plan'
    sp.run([PY,'-B',c['repo']/'tools/founding_prepare.py','plan','--public',OLD_PUBLIC,'--evidence',c['evidence'],'--dsn-file',c['dsn_file'],'--requester',c['requester'],'--out',ref],capture_output=True,check=True)
    plan,usage,legacy=[fp.parse((ref/k).read_bytes()) for k in ('plan.json','use01b.json','legacy.json')]
    start=fp.gate.utc(plan['expires'])-timedelta(hours=4)
    op=str(uuid.uuid4())
    for item in (plan,usage,legacy):item['operation']=op
    plan['use01b']['recordDigest']=digest(fp.canonical(usage))
    end=start+timedelta(minutes=108)
    plan['expires']=end.isoformat()
    expiry=(end+timedelta(hours=43)).isoformat()
    plan['renewal'].update(controlExpiry=expiry,nodeExpiries=dict.fromkeys(SLOTS,expiry))
    fp.gate.renewal_times(plan,datetime.now(timezone.utc))
    OUT.mkdir(mode=0o700)
    for name,item in zip(('plan','use01b','legacy'),(plan,usage,legacy),strict=True):
        install(OUT/(name+'.json'),fp.canonical(item))
    path=OUT/'plan.json'
    reg=Later(c).authority('register',path)
    assert c['read_registered'](reg)==path.read_bytes()
    c['db_log']('CHECK_EXPLORATION_ONLY_108_MINUTES')
    return OUT,reg
def paste(t,pc,script,mark,steps=(),fail=False):
    c=t.c
    env=render(t.b['T1',1],REPO=t.f['repos'][pc],PRIVATE=t.f['dirs'][pc],APPROVED_SHA=BASE)
    rc,out=c['paste'](pc,'\n'.join(('set -e',t.b['T0',1],env,script)),steps)
    if bool(rc)!=fail or mark not in out:
        reasons=['product checkout','owner / mode','wrong PC','중단:', 'ValueError','NameError','TypeError','FileNotFoundError','PermissionError','ModuleNotFoundError','Traceback','not found','engine or gate','node_approval_server start','node_approval_server target','node_fleet_founding succeed','founding_prepare assemble','계획','서버','경로','승인','STOP ','/ container','/ mount','폴더','시간']
        c['db_log']('DIAG_SUCCESSION',pc,rc,[i for i,x in enumerate(reasons) if x in out])
        raise RuntimeError('terminal')
    return out
def action(t,number,mark,*args):
    base=render(blocks['340'][0],PREVIOUS=t.previous,PREVIOUS_SHA=t.previous_sha,EVIDENCE=t.c['evidence'])
    if number:
        it=iter(args)
        body=re.sub(r"'<[^'\n]+>'",lambda m:shlex.quote(str(next(it))),blocks['340'][number])
        assert next(it,None) is None
        # The earlier terminal already ran look. Restore the identical function in this shell.
        base=base.rsplit('sv_succession look',1)[0]+body
    with (contextlib.nullcontext() if number in (3,7) else session(t.c)):
        text=paste(t,'pc3',base,mark)
    t.c['db_log']('CHECK_SUCCESSION',number)
    return text
def archive(t):
    c=t.c
    gate=render(blocks['347'][0],PREVIOUS=t.path,PIN=t.sha)
    paste(t,'pc3',gate,'NOT_EXPIRED',fail=True)
    c['db_log']('CHECK_BEFORE_EXPIRY_REFUSED')
    assert not Path('/run/sv-install-db').exists()
    for pc in ('pc1','pc2','pc3','pc4','pc5'):
        paths=t.call(pc,"find /etc/saintvision/handover -name limits -prune -o -printf '%y %m %u %g %n %f\\n'")
        for row in paths.splitlines():
            kind,mode,owner,group,links,name=row.split(' ',5)
            good=owner==group=='root' and ((kind=='d' and mode=='700') or (kind=='f' and links=='1' and (mode=='600' or (name.endswith('.tar') and not int(mode,8)&0o022))))
            if not good:
                c['db_log']('DIAG_PREWAIT_MODE',pc,int(name=='proof.json'),int(name=='plan-signatures.json'),int(kind=='d'))
                raise RuntimeError('unsafe input')
    c['db_log']('CHECK_ALL_FIVE_BEFORE_WAIT')
    started=time.monotonic()
    time.sleep(max(0,t.until-time.time()+2))
    assert time.monotonic()-started>3600
    action(t,0,'앞 창설 switched')
    def gates():
        out=paste(t,'pc3',gate,'STOPPED BLOCKED EXPIRED')
        return {k:one('^GATE '+k+r' (\S+)$',out) for k in SLOTS}
    def slot(k,step,expected='none'):
        pc='pc'+k[-1]
        code=blocks['347'][1]
        if pc=='pc5':
            code=code.replace('else "node[1-4]"','else "node5"').replace('root=Path("/etc/saintvision")','root=Path("/root/SaintVisionIssuance")')
        out=paste(t,pc,render(code,STEP=step,GATE=tickets[k],EXPECT=expected),'FILES_SHA256' if step=='look' else 'RECOVERY_NAMES_FREE')
        value=one('^NB-347 '+k+' '+t.op+' FILES_SHA256 ('+HEX+')',out)
        if step=='keep':assert value==expected and 'RECOVERY_NAMES_FREE '+k+' '+t.op+' '+value in out
        return value
    tickets=gates()
    pins={k:slot(k,'look') for k in SLOTS}
    tickets=gates()
    for k in SLOTS:
        slot(k,'keep',pins[k])
        if k=='node3':slot(k,'keep',pins[k])
    # Archive the Linux transport mirror of PC5 separately. The real PC5 role is already archived.
    mirror=c['private']/'pc5-public/handover'
    for name in ('plan-full','bundles','history-full'):
        if (mirror/name).exists():
            dest=mirror.parent/('kept-'+t.op+'-'+name)
            assert not dest.exists()
            (mirror/name).rename(dest)
    c['require_idle']=True
    try:t.carry()
    finally:c['require_idle']=False
    assert not OUT.exists() and not (H/'bundles').exists()
    c['db_log']('CHECK_EXPIRED_ARCHIVE_FOUR_LINUX_AND_PC5_PORT_REPLAY')
def proof(t,data,sha):
    src=t.five/'downloads'/t.op
    t.write5(src/'proof.json',data)
    code=blocks['321'].replace('from node_bootstrap_windows import TRUST, secure','from node_transition_approval import secure, TRUST')
    code=code.replace("HOME = TRUST / 'handover'", "HOME = Path('/root/SaintVisionIssuance') / 'handover'")
    for _ in range(2):
        t.call('pc5','umask 077; '+t.py5('-c',code,t.repo5,src,sha),'PROOF_READY node5 '+digest(data))
    t.c['db_log']('CHECK_NB321_LINUX_BODY_REPLAY')
def registration(t):
    (doc,req,nb,end),=db(t.c,"""SELECT d.document_id::text,r.request_id::text,r.not_before,r.expires_at
        FROM inv.single_documents d JOIN inv.single_requests r ON r.tenant_id=d.tenant_id AND r.kind='document'
        AND r.ref=d.purpose||'/'||d.operation::text AND r.digest=d.sha256 AND r.approval_mode_version=d.approval_mode_version
        WHERE d.tenant_id=%s AND d.operation=%s AND d.purpose='founding-succeed' AND d.sha256=%s""",t.c['tenant'],t.op,t.sha)
    return dict(documentId=doc,requestId=req,sha256=t.sha,notBefore=nb.isoformat(),expires=end.isoformat())


def run(t):
    c,l=t.c,t.l
    t.previous,t.previous_sha=t.path,t.sha
    old=t.doc
    before={p.name:pin(p) for p in OLD_PUBLIC.iterdir()}
    t.nb("149",marker="NODE_BUNDLES_READY",APPROVAL=t.path,STATE=c["state"],OUT=H/"bundles")
    t.carry()
    action(t,0,'앞 창설 switched')
    paste(t,'pc3',render(blocks['206'],PREVIOUS=t.path,PREVIOUS_SHA=t.sha,STATE=c['state'],PUBLIC=OLD_PUBLIC,EVIDENCE=c['evidence'],REQUESTER=c['requester']),'RECOVERY_CONDITIONS_OK')
    archive(t)
    text=t.nb('220a',marker='PLAN47_READY',DSN=c['dsn_file'],PUBLIC=OLD_PUBLIC,EVIDENCE=c['evidence'],REQUESTER=c['requester'],PREVIOUS=t.path)
    path=OUT/'plan.json'
    plan=json.loads(path.read_bytes())
    sha=pin(path)
    assert sha!=old['planDigest'] and 'PLAN_SHA256 '+sha in text and plan['operation']!=t.op
    t.op=plan['operation']
    t.until=expires(plan['expires'])
    result=t.nb('220b',marker='PLAN47_REGISTERED',DSN=c['dsn_file'],OPERATION=t.op,CONFIRM=sha)
    reg,=[json.loads(r) for r in result.splitlines() if r.startswith('{')]
    assert reg['sha256']==sha
    t.successor=True
    action(t,1,'APPROVAL_ONLY_READY leaf-issuance',sha)
    t.approve(path,reg,True)
    action(t,3,'APPROVAL_ONLY_STOPPED leaf-issuance','leaf-issuance')
    t.carry()
    folder=t.five/'handover/plan-full'
    sig=folder/'plan-signatures.json'
    t.talk("pc5",t.py5(CA+"/sign_issuance.py","transfer","--plan",folder/"plan.json","--key",l["transfer_key"],
          "--proof",folder/"proof.json","--reviewed-sha256",sha,"--output",sig),
          [("Key passphrase: ",c["answer"]("transfer"))])
    sigpin=t.call('pc5',cmd('sha256sum',sig)).split()[0]
    t.carry()
    action(t,4,'PLAN_READY full',sha,sigpin)
    home=c['trust']/'founding'/t.op
    for name in ('plan.json','legacy.json','use01b.json','plan-signatures.json'):
        t.call('pc2',cmd(PY,'-IB','-c',INSTALL,OUT/name,home/name,pin(OUT/name)))
    t.nb("167","pc2","KEY_USE_CLEAR",STEP="hold",ACCESS=t.f["access"])
    try:
        t.nb("227","pc2",**t.f["code_check"])
        for slot in ("CP",*SLOTS):
            t.talk("pc2",cmd(PY,"-B",t.f["repos"]["pc2"]/CA/"prepare_leaf.py",slot,"--operation",t.op,
                 "--csr",l["csr"][slot],"--chain",l["chain"],"--issuer-key",t.f["issuer_key"],"--output",OUT/(slot+".pem")),
                 [("Key passphrase: ",c["answer"]("issuer"))],"Founding leaf issued.")
    finally:t.nb("167","pc2","RELEASED",STEP="release",ACCESS=t.f["access"])
    t.carry()
    paste(t,'pc3',blocks['310'],'LEAVES_READY '+t.op+' 6')
    time.sleep(1.1)
    assembled=action(t,5,'SUCCESSOR_ASSEMBLED',sha)
    t.path=BASE_DIR/'founding-plans'/t.op/'successor/founding.json'
    t.sha=pin(t.path)
    assert t.sha in assembled
    t.doc=json.loads(t.path.read_bytes())
    assert t.doc['predecessor']['digest']==t.previous_sha and t.doc['planDigest']==sha
    def leaves(doc):
        return {doc['controlCertificate'],*(v['leaf'] for v in doc['members'].values())}
    assert len(leaves(t.doc))==6 and leaves(t.doc).isdisjoint(leaves(old))
    action(t,6,'APPROVAL_ONLY_READY founding-succeed',sha,t.sha)
    second=registration(t)
    t.approve(t.path,second,False)
    action(t,3,'APPROVAL_ONLY_STOPPED founding-succeed','founding-succeed')
    l['stopped']=c['private']/'successor-stop'
    t.new_evidence()
    t.stop_window('after')
    action(t,7,'SUCCESSOR_SWITCHED',sha,t.sha)
    action(t,0,'SUCCESSOR_SWITCHED')
    t.status('switched')
    rc,_=c['channels']['pc3'](cmd(PY,'-B',c['repo']/'tools/node_founding_status.py','--approval',t.previous,'--dsn-file',c['dsn_file'],'--expect','switched','--json'),'')
    assert rc and before=={p.name:pin(p) for p in OLD_PUBLIC.iterdir()}
    assert pin(t.previous)==t.previous_sha and pin(home/'plan.json')==sha
    assert (c['state']/'control-cert.pem').read_bytes()==(home/'material/control-cert.pem').read_bytes()
    c.update(founding_pin=t.sha,founding_file=t.path,founding_operation=t.op)
    c['db_log']('CHECK_SUCCESSOR_PUBLISHED_OLD_REFUSED_SIX_CHANGED')
    return min(t.until,t.stop_limit)
def final(t):
    c=t.c
    body=render(blocks['364'],OP=t.op,PIN=t.sha)
    for marker in ('PLACED','SAME'):
        paste(t,'pc3',body,'FOUNDING_PIN '+marker+' '+t.doc['planDigest'],[(SURE,lambda m:m[1]+' '+m[2])])
    p=c['trust']/'issuance/founding-plan'/c['tenant']
    assert p.read_bytes()==(t.doc['planDigest']+'\n').encode()
    for slot in ('CP',*SLOTS):
        record=c['trust']/'issuance/spent'/(t.doc['planDigest']+'-'+slot)
        assert json.loads(t.call('pc2',cmd('cat',record)))==dict(slot=slot,planSha256=t.doc['planDigest'])
    c['db_log']('CHECK_364_SUCCESSOR_PIN_AND_SIX_SPENT')

