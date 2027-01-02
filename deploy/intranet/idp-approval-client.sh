#!/usr/bin/env bash
# An operator invokes one stage at a time. No changes to the default browser flow.
# PRIVATE is an operator-owned 0700 directory retained through recovery.
set +x
approval() (
  set -euo pipefail
  umask 077
  : "${REALM:?}" "${ORIGIN:?}" "${OWNER_ID:?}" "${PRIVATE:?}"
  export REALM ORIGIN OWNER_ID PRIVATE IDP_ID REALM_ID S0_LOGIN_HOST
  python3 -I - "$1" <<'PY'
import json,os,re,secrets,subprocess,sys,fcntl
from pathlib import Path

realm,origin,uid,root=[os.environ[k] for k in ('REALM','ORIGIN','OWNER_ID','PRIVATE')]
cmd=sys.argv[1]
def require(ok):
    if not ok: raise SystemExit("STOP " + str(sys._getframe(1).f_lineno))
require(re.fullmatch(r'[a-zA-Z0-9_.-]+',realm) and re.fullmatch(r'[a-f0-9-]{36}',uid))
require(re.fullmatch(r'https://[A-Za-z0-9.-]+(:[0-9]+)?',origin))
p=Path(root)
require(p.is_absolute() and p.resolve()==p and p.is_dir() and p.stat().st_uid==os.getuid() and p.stat().st_mode&0o777==0o700)
lock=os.open(p,os.O_RDONLY)
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
cid=os.environ['IDP_ID']
rid=os.environ['REALM_ID']
require(re.fullmatch('[0-9a-f]{64}',cid) and rid)
identity=subprocess.run(['docker','inspect','--type','container','--format','{{.Id}} {{.State.Running}}',cid],
                        capture_output=True,timeout=15)
require(identity.returncode==0 and identity.stdout.strip().decode()==cid+' true')
host=os.environ.get("S0_LOGIN_HOST","")
require(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+",host))
hosts=subprocess.run(["docker","exec",cid,"cat","/etc/hosts"],capture_output=True,timeout=15,check=True)
require([row[0] for line in hosts.stdout.decode().splitlines() if (row:=line.split("#")[0].split()) and host in row[1:]]==["127.0.0.1"])
trust=subprocess.run(["docker","exec",cid,"sh","-c","test -s /run/public.jks && /opt/keycloak/bin/kcadm.sh config truststore --trustpass public-only /run/public.jks"],capture_output=True,timeout=90)
require(trust.returncode==0)
server="https://"+host+":8443"
def kc(op,path,*args,body=None):
    a=['docker','exec','-i',cid,'/opt/keycloak/bin/kcadm.sh',op,path,'--server',server,'--realm','master']
    if path!='serverinfo' and not path.startswith('realms/'): a+=['-r',realm]
    if body is not None: a+=['-f','-']
    result=subprocess.run(a+list(args),input=json.dumps(body).encode() if body is not None else b'',
                          capture_output=True,timeout=90)
    if result.returncode:raise SystemExit('STOP '+str(sys._getframe(2 if op=='get' else 1).f_lineno))
    if op=='get': return json.loads(result.stdout)
def get(path,*args):return kc('get',path,*args)
def one(rows):
    require(len(rows)<=1)
    return rows[0] if rows else None
def save(name,value):
    dest=p/name
    with dest.open('x') as f:
        json.dump(value,f)
        f.flush()
        os.fsync(f.fileno())
    os.fsync(lock)
def load(name):
    file=p/name
    require(file.is_file() and not file.is_symlink() and file.stat().st_uid==os.getuid() and file.stat().st_mode&0o777==0o600)
    return json.loads(file.read_bytes())
A='CONFIGURE_TOTP'
act='authentication/required-actions/'+A
user='users/'+uid
flows='authentication/flows'
def actions(): return get(user,'--fields','id,requiredActions').get('requiredActions',[])
def enrolled():return any(x['type']=='otp' for x in get(user+'/credentials','--fields','type'))
def client():return one(get('clients','-q','clientId=sv-approval'))
def flow():return one([x for x in get(flows) if x['alias']=='sv-approval-browser'])
def pending():
    offset=0
    while True:
        batch=get('users','-q','first='+str(offset),'-q','max=100','-q','briefRepresentation=false','--fields','id,requiredActions')
        if not batch:return False
        if any(x['id']!=uid and A in x.get('requiredActions',[]) for x in batch):return True
        offset+=len(batch)
def inspect():
    version=subprocess.run(['docker','exec',cid,'/opt/keycloak/bin/kc.sh','--version'],capture_output=True,timeout=45)
    if version.returncode or not re.search(rb'\bKeycloak 26\.8\.4(?:\s|$)',version.stdout):
        raise SystemExit('중단: PC3의 Keycloak 26.8.4를 확인하지 못했습니다. PC3를 먼저 26.8.4로 올리고 확인한 뒤 이번 판 설치를 시작하세요.')
    policy=get('realms/'+realm,'--fields','id,realm,browserFlow,otpPolicyType,otpPolicyCodeReusable')
    require(policy['id']==rid and policy['realm']==realm)
    require(policy['otpPolicyType']=='totp' and policy.get('otpPolicyCodeReusable') is False)
    return policy
key=[realm,origin,uid,cid,rid]
if cmd=='inspect' and not (p/'before').exists():
    require(not any(p.iterdir()) and not client() and not flow())
    original=get(act)
    require(original['defaultAction'] is False)
    save('before',dict(key=key,policy=inspect(),globalAction=original,required=actions(),registered=enrolled(),
                       marker='sv-approval-'+secrets.token_hex(12)))
s=load('before')
require(s['key']==key and s['policy']==inspect())
old=s['globalAction']
marker=s['marker']
def history():
    expected=old
    records=sorted(p.glob('global-*.json'))
    for i,path in enumerate(records):
        require(path.name=='global-%06d.json'%i)
        event=load(path.name)
        require(event['step'] in ('open','close','undo-global') and event['before']==expected)
        expected=event['after']
        require(expected==dict(old,enabled=not event['before']['enabled']))
        require(load(path.name+'.confirmed')==expected)
    return len(records),expected
def global_state():
    cur=get(act)
    require(cur==history()[1])
    return cur
def set_global(value):
    cur=global_state()
    if cur['enabled']!=value:
        name='global-%06d.json'%history()[0]
        target=dict(old,enabled=value)
        save(name,dict(step=cmd,before=cur,after=target))
        require(get(act)==cur)
        kc('update',act,'-n',body=target)
        require(get(act)==target)
        save(name+'.confirmed',target)
    require(global_state()==dict(old,enabled=value))
def set_actions(target):
    kc('update',user,'-n',body={'requiredActions':target})
    require(sorted(actions())==sorted(target))
def ours(obj,name):
    if obj:
        require(obj.get('description')==marker)
        if (p/name).exists():require(load(name)==obj['id'])
        else:save(name,obj['id'])
    return obj
def owned_flow():return ours(flow(),'flow')
def owned_client():return ours(client(),'client')
def ensure_steps(f,n):
    url=flows+'/'+f['alias']+'/executions'
    items=get(url)
    require(len(items)<=2)
    for pos,(provider,ref) in enumerate([('auth-username-password-form','pwd'),('auth-otp-form','otp')]):
        if len(items)<=pos:
            if pos>=n:break
            kc('create','authentication/executions',body=dict(parentFlow=f['id'],authenticator=provider,
               authenticatorFlow=False,requirement='REQUIRED',priority=10*(pos+1)))
            items=get(url)
        item=items[pos]
        require(item['providerId']==provider and item['requirement']=='REQUIRED')
        conf=dict(alias=marker+'-'+ref,config={'default.reference.value':ref,'default.reference.maxAge':'300'})
        if not item.get('authenticationConfig'):
            require(pos<n)
            kc('create','authentication/executions/'+item['id']+'/config',body=conf)
            item=get(url)[pos]
        actual=get('authentication/config/'+item['authenticationConfig'])
        require(all(actual.get(k)==v for k,v in conf.items()))
    require(len(items)>=n)
def mapper(name,kind,config):
    return dict(name=name,protocol='openid-connect',protocolMapper='oidc-'+kind+'-mapper',config=config)
flags={'access.token.claim':'true','id.token.claim':'false'}
maps=[mapper('sv-api-audience','audience',{**flags,'included.client.audience':'sv-api'}),
      mapper('client-id','hardcoded-claim',{**flags,'claim.name':'client_id','claim.value':'sv-approval','jsonType.label':'String'}),
      mapper('fresh-auth-time','usersessionmodel-note',{**flags,'user.session.note':'AUTH_TIME','claim.name':'auth_time','jsonType.label':'long','userinfo.token.claim':'false'}),
      mapper('fresh-auth-amr','amr',{**flags,'lightweight.claim':'false'}),
      mapper('approval-nonce','nonce-backwards-compatible',{})]
def spec(f):
    return dict(clientId='sv-approval',description=marker,protocol='openid-connect',publicClient=True,
        directAccessGrantsEnabled=False,standardFlowEnabled=True,implicitFlowEnabled=False,serviceAccountsEnabled=False,
        fullScopeAllowed=False,redirectUris=[origin+'/approval-callback'],webOrigins=[origin],
        defaultClientScopes=['basic','inv.api'],optionalClientScopes=[],protocolMappers=maps,
        attributes={'pkce.code.challenge.method':'S256','access.token.header.type.rfc9068':'true',
                    'use.refresh.tokens':'false','access.token.lifespan':'300'},
        authenticationFlowBindingOverrides={'browser':f['id']})
def compare(c,f):
    actual=get('clients/'+c['id'])
    for k,v in spec(f).items():
        if k=='attributes':require(all(actual[k].get(i)==a for i,a in v.items()))
        elif k=='protocolMappers':
            rows=actual[k]
            require(len(rows)==len(v))
            for m in v:
                row=one([x for x in rows if x['name']==m['name']])
                require(row and row['protocol']==m['protocol'] and row['protocolMapper']==m['protocolMapper'])
                config=row.get('config') or {}
                require(all(config.get(key)==value for key,value in m['config'].items()))
                require(all(key in m['config'] or value=='false' for key,value in config.items()))
        elif k=='defaultClientScopes':require(sorted(actual.get(k,[]))==sorted(v))
        elif k=='optionalClientScopes':require(not actual.get(k))
        else:require(actual.get(k)==v)
if cmd not in ('remove-client','remove-flow','undo-owner'):global_state()
if cmd=='inspect':
    current=global_state()
    print('enabled',current['enabled'],'owner_registered',enrolled(),'owner_pending',A in actions(),'others_pending',pending())
elif cmd in ('open','assign','close','flow','password','otp','client','enable'):
    require(os.environ.get('IMPACT_ACCEPTED')=='yes')
    if cmd=='open':
        require(not pending())
        if not enrolled() and not global_state()['enabled']:
            require(not owned_client())
            set_global(True)
    elif cmd=='assign':
        if not enrolled():
            require(global_state()['enabled'])
            a=actions()
            if A not in a:
                require(A not in s['required'] and not s['registered'])
                if not (p/'owner-intent').exists():save('owner-intent',True)
                set_actions(a+[A])
    elif cmd=='close':
        require(enrolled() and A not in actions() and not pending())
        set_global(False)
    else:
        require(enrolled() and A not in actions() and not global_state()['enabled'])
        f=owned_flow()
        if cmd=='flow' and not f:
            require(not (p/'flow').exists())
            kc('create',flows,body=dict(alias='sv-approval-browser',providerId='basic-flow',topLevel=True,builtIn=False,description=marker))
            f=owned_flow()
        require(f and f['topLevel'] and not f['builtIn'] and f['providerId']=='basic-flow')
        if cmd!='flow':ensure_steps(f,1 if cmd=='password' else 2)
        if cmd in ('client','enable'):
            c=owned_client()
            if not c:
                require(cmd=='client' and not (p/'client').exists())
                kc('create','clients',body=dict(spec(f),enabled=False))
                c=owned_client()
            compare(c,f)
            if cmd=='enable' and not c['enabled']:
                kc('update','clients/'+c['id'],'-n',body=dict(enabled=True))
                require(owned_client()['enabled'])
elif cmd=='remove-client':
    c=owned_client()
    if c:
        f=owned_flow()
        require(f)
        compare(c,f)
        if c['enabled']:
            kc('update','clients/'+c['id'],'-n',body=dict(enabled=False))
            require(not owned_client()['enabled'])
        kc('delete','clients/'+c['id'])
    require(not client())
elif cmd=='remove-flow':
    require(not client())
    f=owned_flow()
    if f:
        require(not f['builtIn'] and f['topLevel'] and f['alias']!=s['policy']['browserFlow'])
        require(not any(f['id'] in (x.get('authenticationFlowBindingOverrides') or {}).values() for x in get('clients')))
        kc('delete',flows+'/'+f['id'])
    require(not flow())
elif cmd=='undo-owner':
    a=actions()
    if (p/'owner-intent').exists() and A not in s['required'] and A in a:
        require(not enrolled())
        set_actions([x for x in a if x!=A])
    require(A in s['required'] or A not in actions())
elif cmd=='undo-global':
    if old['enabled']:
        c=client()
        require(not c or not c['enabled'])
    if history()[0]:
        if not old['enabled'] and global_state()['enabled']:require(not pending())
        set_global(old['enabled'])
    require(global_state()==old)
elif cmd=='verify':
    require(not client() and not flow() and global_state()==old)
    require(A in s['required'] or A not in actions())
else:require(False)
print('OK',cmd)
PY
)
[[ $# == 1 ]] || exit 2
case "$1" in
  inspect|open|assign|close|flow|password|otp|client|enable|remove-client|remove-flow|undo-owner|undo-global|verify) approval "$1" ;;
  *) exit 2 ;;
esac
