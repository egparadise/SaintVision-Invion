"""S13/S14 candidate. Public fields only. No product execution on the acceptance path."""
import argparse, base64, hashlib, json, os, re, shlex, stat, sys
from pathlib import Path

def require(x):
    if not x: raise ValueError('check')

def digest(data): return hashlib.sha256(data).hexdigest()

def unique(items):
    d=dict(items)
    require(len(d)==len(items))
    return d

def readfile(p):
    st=p.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not getattr(st,'st_file_attributes',0)&1024)
    return p.read_bytes()

def checked(data,pin):
    require(digest(data)==pin)
    return json.loads(data,object_pairs_hook=unique)

def encode(x):
    return (json.dumps(x,ensure_ascii=False,indent=1,sort_keys=True)+'\n').encode()

HEX='[0-9a-f]{64}'
UUID='[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
JOB='[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}'
PATH=r'/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+'
WIN=r'[A-Za-z]:\\(?:[A-Za-z0-9_.-]+\\)*[A-Za-z0-9_.-]+'
NODE='nod_[0-9A-HJKMNP-TV-Z]{26}'
NAME='[A-Za-z_][A-Za-z0-9_.-]{0,62}'
TIME=r'20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z'
B64='[A-Za-z0-9+/]{1,8190}={0,2}'
RULES={}
def rule(names,pattern):
    for name in names.split(): RULES[name]=pattern
rule('TENANT OPERATION EPOCH',UUID)
rule('NODE',NODE)
rule('IMAGES_SHA RECEIPT_SHA NB193_SHA API_SHA WORKER_SHA BINDINGS_SHA BASE SHA CHECK CONTAINER CURRENT GRANT_SHA REQUEST_SHA',HEX)
rule('BATCH NONCE',HEX)
rule('API_VOLUME WORKER_VOLUME LOGIN ACCOUNT SERVICE OPERATOR CP_USER',NAME)
rule('STATE NORMAL BUNDLE REQUEST SERVICE_FILE PASS_FILE FLOORS BACKUPS IDENTITY LAYOUT PY TREE DIR APPROVAL BINDINGS DSN_FILE ENV_FILE RECEIPT NB193 IMAGES ACCESS T SELECTED OLD LOGIN_CA OUT PROOFS COMMITS',PATH)
rule('PYTHON COPY REPO TOOL KEY',WIN)
rule('JOB',JOB)
rule('UNTIL EXPIRES',TIME)
rule('HOURS','4')
rule('SLOT','node[1-5]')
rule('ISOLATED WITHOUT','none|-')
rule('TURN USE','first|renewed')
rule('GATE','closed')
rule('IMAGE','sha256:'+HEX)
rule('ISSUER',r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9_.-]+)*')
rule('CP_HOST PC4_ADDR','[A-Za-z0-9][A-Za-z0-9.-]{0,252}')
rule('CP_PORT','[1-9][0-9]{0,4}')
rule('SIGNATURE','[0-9a-f]{128}')
rule('LINEAGE','founding')
rule('GRANT',B64)
rule('STEP','[a-z][a-z-]{0,20}')
rule('HOST_PIN KEY_PIN','SHA256:[A-Za-z0-9+/]{43}')
rule('HOST_LINE KEY_LINE PC4_LINE LINE','none')
SPECIAL={('10b','REQUEST'):B64,('10b','TOOL'):PATH+'/node_host_boot[.]py',
         ('142b','REQUEST'):HEX,('10a','SLOT'):'none',('173','NONCE'):'-',
         ('179','BUNDLE'):'none|'+PATH,('174','BATCH'):'-|'+HEX,
         ('272','JOB'):'-|'+JOB}
HUMAN=set('REQUEST_SHA NODE CONTAINER GRANT GRANT_SHA SIGNATURE SHA BATCH CURRENT JOB FLOORS NONCE RECEIPT_SHA IMAGES_SHA API_SHA WORKER_SHA BINDINGS_SHA BASE COMMITS PROOFS UNTIL HOST_LINE HOST_PIN KEY_LINE KEY_PIN LINE'.split())
FIELD=re.compile(rb"(?m)(?:^|[; \t])(\$?[A-Za-z][A-Za-z0-9_]*)[ \t]*=[ \t]*('(?:<[^'\n]+>(?:/node_host_boot\.py)?|)')")
HOLE=re.compile(rb"'(?:[^'\n]*?)<(?=[A-Za-z0-9_.\x80-\xff])[^<>'\n]+>[^'\n]*?'")

def slots(k,raw):
    result=[]
    for m in FIELD.finditer(raw):
        name=m[1].decode().lstrip('$').upper()
        if m[2]==b"''" and k not in ('197','199b'):continue
        rule=SPECIAL.get((k,name),RULES.get(name))
        require(rule)
        src='person' if name in HUMAN or (name=='REQUEST' and k!='179') else 'card'
        if (k,name) in {('159','IMAGES'),('154','BINDINGS'),('155','ENV_FILE'),('142a','LAYOUT')}:src='file'
        result.append(dict(name=name,start=m.start(2),end=m.end(2),pattern=rule,
                           limit=8192 if rule==B64 else 512,source=src))
    require(len({i['name'] for i in result})==len(result))
    return result

def validate(s,v):
    require(type(v)==str and 0<len(v)<=s['limit'])
    require(re.fullmatch(r'[A-Za-z0-9_./:+\\=-]+',v) and re.fullmatch(s['pattern'],v))
    require(not any(x in ('.','..') for x in re.split(r'[/\\]',v)))
    if s['pattern']==B64:
        require(base64.b64encode(base64.b64decode(v,validate=True)).decode()==v)
    if s['pattern']==WIN:require(not any(x.endswith('.') for x in v.split('\\')))
    if s['name']=='CP_PORT':require(int(v)<=65535)

def restore(raw,done,edits):
    for i,j,start,end in reversed(edits):
        done=done[:i]+raw[start:end]+done[j:]
    require(done==raw)

def fill(rec,values):
    raw=rec['raw'].encode()
    require(digest(raw)==rec['sha'] and slots(rec['id'],raw)==rec['slots'] and len(rec['slots'])==rec['count'])
    require(not rec['manual'] and set(values)=={s['name'] for s in rec['slots']})
    pos=0; out=b''; edits=[]
    for s in rec['slots']:
        v=values[s['name']]
        validate(s,v)
        a,b=s['start'],s['end']
        require(pos<=a<b<=len(raw))
        out+=raw[pos:a]
        token=(shlex.quote(v) if rec['shell']=='bash' else "'"+v+"'").encode()
        edits.append((len(out),len(out)+len(token),a,b))
        out+=token;pos=b
    out+=raw[pos:]
    require(not re.search(rb'<[A-Za-z0-9_.\x80-\xff][^<>\n]*>',out) and b'{{C19' not in out)
    restore(raw,out,edits)
    return out

def entry(k,lang,b,file):
    raw=b.encode()
    fields=slots(k,raw)
    why={'175f':'PC4 removal receipt','175b':'SSH public line','175c':'SSH public line and embedded digest','261':'compound owner list',
         '199d':'interactive screen','199e':'interactive screen','T2':'terminal exports'}.get(k,'')
    if k=='197':why='mode-specific unused empty assignments'
    for m in HOLE.finditer(raw):
        if not any((s['start'],s['end'])==m.span() for s in fields):why=why or 'unregistered syntax'
    return dict(id=k,shell=lang,file=file,raw=b,sha=digest(raw),slots=fields,count=len(fields),manual=why)

PIN='970a2168bc2e35ce0b08c2704a22d63da0c4d599bced7a22d4896583b33e71d6'
def registry():
    return checked(readfile(Path(__file__).with_name('blocks.json')),PIN)

def terminal(k):
    if k in ('10a','10c','235b','142c'):return 'T0 T4'
    if k in ('272','140','141','144'):return 'T0 T1 T2 P'
    if k in ('197','159','154','155','199b','10b','179','273b','275','T2'):return 'T0 T1'
    if k in ('199d','199e'):return 'PC3 console'
    if k in ('246','167','227','236a','176','142a') or k.startswith('175'):return 'T0'
    return 'PS5.1'

def route():
    rows=[]
    def put(pc,k,mode='',target=0):
        rows.append(dict(seq=len(rows)+1,stage=phase,pc=pc,setup=terminal(k),key=k,mode=mode,target=target))
    def boot(i,clear):
        if clear:put(i,'235b','clear',i)
        put(i,'10a','',i);put(3,'10b','',i);put(5,'235a','',i);put(i,'10c','',i)
    def off():
        put(5,'261','look');put(5,'261','look');put(5,'235c','stop')
    def back():
        put(5,'235c','start');put(5,'261','back')
    def restart(first):
        put(3,'154','first' if first else 'renewed');put(3,'197','source');put(3,'155','closed')
    phase='S13'
    put(3,'197','preview');put(3,'197','install');put(3,'159')
    restart(True)
    for k in ('199b','199d','199d.ps','199e','199e.ps'): put(5 if k.endswith('.ps') else 3,k)
    off()
    for i in range(1,5):boot(i,False)
    back()
    phase='request'
    put(5,'279')
    for i in range(1,5):put(i,'235b','alone',i)
    put(5,'174','observe');put(3,'246');put(3,'272','new');put(3,'179','request')
    off();put(5,'273a');put(5,'274','request');put(5,'274','confirm')
    boot(2,True)
    put(2,'235b','pause',2);put(2,'167','hold');put(2,'227');put(2,'273b')
    put(5,'274','issue');put(2,'275');put(2,'167','release');put(2,'235b','resume',2)
    put(5,'235c','start');put(2,'235b','alone',2);put(5,'261','back')
    put(5,'274','import');put(5,'174','observe');put(3,'179','before')
    put(3,'272','import');put(3,'T2');put(3,'179','after')
    phase='install'
    put(5,'174','round',1);put(5,'174','first')
    for i in range(1,6):
        put(i,'236a' if i<5 else '236b','',i)
        if i>1:put(5,'174','round',i)
        put(5,'139','',i);put(3,'140','',i)
    put(3,'141')
    phase='close'
    put(4,'176');put(3,'175a');put(4,'175b');put(3,'175c')
    for i in range(1,6):
        put(4,'142a','',i);put(5,'142b','',i)
        put(i,'142c' if i<5 else '173','finalize',i)
    put(3,'175d');put(4,'175e');put(3,'175f');put(3,'144');restart(False)
    phase='register'
    off()
    for i in range(1,5):boot(i,True)
    back()
    return rows

def fixed(row):
    k,m,i=row['key'],row['mode'],row['target']
    f={}
    if k in ('235b','235c','272','274','174','167','173'):f['STEP']=m
    if k=='10a':f.update(LINEAGE='founding',SLOT='none')
    if k=='154':f['USE']=m
    if k=='155':f['GATE']='closed'
    if k in ('235a','139','140','142b'):f['SLOT']='node'+str(i)
    if k in ('236a','236b'):f['HOURS']='4'
    if k=='174':
        f['WITHOUT']='-'
        if m=='observe':f['BATCH']='-'
    if k=='272':
        f['TURN']='first'
        if m=='new':f['JOB']='-'
    if k=='179' and m!='after':f['BUNDLE']='none'
    if k=='142a':f['ISOLATED']='none'
    if k=='173':f['NONCE']='-'
    return f

def sources(row,rec):
    const=fixed(row)
    require(set(const)<={s['name'] for s in rec['slots']})
    return {s['name']:('fixed' if s['name'] in const else s['source']) for s in rec['slots']}

def render(row,rec,public,ask,show):
    fields=sources(row,rec)
    require(set(public)=={k for k,src in fields.items() if src in ('file','card')})
    values=fixed(row)
    for s in rec['slots']:
        name=s['name'];src=fields[name]
        if src=='person':values[name]=ask(name)
        elif src!='fixed':
            require(public[name]['source']==src and set(public[name])=={'source','value'})
            values[name]=public[name]['value']
        validate(s,values[name])
        if src!='person':show(name,src,values[name])
    if rec['id'] in ('10b','10c','235a'):
        field,check={'10b':('REQUEST','REQUEST_SHA'),'10c':('GRANT','GRANT_SHA'),'235a':('GRANT','SHA')}[rec['id']]
        require(digest(base64.b64decode(values[field],validate=True))==values[check])
    if row['key']=='272':
        require(re.fullmatch(HEX,values['NONCE']) and (row['mode']=='new' or re.fullmatch(JOB,values['JOB'])))
    if row['key']=='174' and row['mode']!='observe':require(re.fullmatch(HEX,values['BATCH']))
    if row['key']=='179' and row['mode']=='after':require(values['BUNDLE']!='none')
    return fill(rec,values),values

# The adapter must retain the same terminal and independently prove host and stage.
# No terminal transport or live credentials are included in the acceptance kit.
def contract(row):
    k=row['key']
    return k in ('10a','10b','10c','236a','236b','273a','273b') or (k=='235c' and row['mode']=='stop')

LINKS=''.join('Created symlink /etc/systemd/system/'+name+'.wants/saintvision-node.service -> /etc/systemd/system/saintvision-node.service.\n' for name in ('multi-user.target','docker.service')).encode()
def completion(row,v,result):
    rc,out,err,returned,encoding=result
    require(type(rc)==int and rc==0 and returned is True and type(out)==bytes and type(err)==bytes)
    require(len(out)<=32768 and len(err)<=2048)
    k=row['key']
    require(contract(row))
    ps=k in ('236b','235c','273a')
    require(encoding in (('cp949','utf-8') if ps else ('utf-8',)))
    nl=b'\r\n' if ps else b'\n'
    require(out.endswith(nl))
    lines=out[:-len(nl)].decode(encoding).split(nl.decode())
    require(all(x and x.isprintable() for x in lines))
    if not ps:require(lines.pop()=='종료 코드 0')
    if k=='10c' and err:
        require(err==LINKS)
    elif k!='10a':require(not err)
    if k=='235c': require(lines==['PC5_NODE_OFF'])
    elif k in ('273a','273b'):
        require(lines==['CURRENT_READY node%d %s %s'%(row['pc'],v['JOB'],v['CURRENT'])])
    elif k in ('236a','236b'):
        require(len(lines)==2 and re.fullmatch('NODE_BEFORE '+v['CONTAINER']+r' running [0-9T:.-]{19,35}Z',lines[0]))
        require(re.fullmatch('INSTALL_WINDOW_OK '+('PC5' if ps else NAME)+' 4시간',lines[1]))
    elif k=='10c':require(lines==['BOOT_REGISTERED'])
    else:
        if k=='10a':
            require(len(lines)==4 and re.fullmatch('저장: '+PATH+'/request[.]json',err.decode().removesuffix('\n')) and err.endswith(b'\n'))
            require(re.fullmatch('노드 '+NODE,lines[0]) and re.fullmatch('컨테이너 '+HEX,lines[1]))
            prefix='BOOT_REQUEST'
        else:
            require(len(lines)==3 and re.fullmatch(r'만료 [0-9T:Z.+-]{19,40}',lines[0]))
            prefix='BOOT_GRANT'
        require(re.fullmatch(prefix+' '+B64,lines[-2]))
        content=base64.b64decode(lines[-2].split()[1],validate=True)
        require(lines[-1]==prefix+'_SHA '+digest(content))
        if k=='10a':
            obj=json.loads(content,object_pairs_hook=unique)
            require('노드 '+obj['node']==lines[0] and '컨테이너 '+obj['container']==lines[1])
    return lines

def package(root,pin):
    root=Path(root)
    require(not root.is_symlink() and root.is_dir() and not getattr(root.stat(),'st_file_attributes',0)&1024)
    manifest=readfile(root/'SHA256SUMS')
    require(digest(manifest)==pin)
    files=set()
    for l in manifest.decode('ascii').splitlines():
        require(re.fullmatch(HEX+r'  [a-z][a-z0-9_.-]{0,60}',l))
        h,name=l.split('  ')
        require(name not in files and digest(readfile(root/name))==h)
        files.add(name)
    require(files=={'stage.py','blocks.json'} and {p.name for p in root.iterdir()}==files|{'SHA256SUMS'})
    if os.name=='nt':
        import subprocess
        cmd=r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
foreach($p in @((Get-Item -LiteralPath .)) + @(Get-ChildItem -Force -LiteralPath .)){
 $acl=Get-Acl -LiteralPath $p.FullName
 if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) {exit 31}
 $rules=$acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])
 if (-not $rules.Count) {exit 32}
 foreach ($a in $rules) {
  if ($a.AccessControlType -eq 'Allow' -and $a.IdentityReference.Value -ne $sid.Value -and
      ([int]$a.FileSystemRights -band 0xD0156)) {exit 33}
 }
}
'ACL_OK'
"""
        shell=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
        r=subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',cmd],cwd=root,capture_output=True,timeout=20)
        if r.returncode or r.stderr or r.stdout.strip()!=b'ACL_OK':
            raise ValueError('ACL check '+str(r.returncode)+' stderr='+str(bool(r.stderr)))
    elif os.name=='posix':
        for p in [root,*root.iterdir()]:
            require(p.stat().st_uid==0 and stat.S_IMODE(p.stat().st_mode)==(0o700 if p==root else 0o600))

def card(path,pin,row,src):
    data=checked(readfile(path),pin)
    require(set(data)=={'registry','seq','pc','source','values'})
    require((data['registry'],data['seq'],data['pc'],data['source'])==(PIN,row['seq'],row['pc'],src))
    return {k:dict(value=v,source=src) for k,v in data['values'].items()}

def mark(root,row,state):
    p=root/('%03d.%s'%(row['seq'],state))
    with p.open('xb') as f:
        f.flush();os.fsync(f.fileno())
    if os.name=='posix':
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)

# Pinned to the first five-node route. A waiting receipt never substitutes for closure.
WAITS={9:'SCREEN_READY',57:'PC2_READY',71:'FIRST_READY'}
def prerequisites(row):
    i=row['seq']
    if i==10:return ['SCREEN_READY','FIVE_BLOCKED']
    if i==11:return ['SCREEN_OFF']
    if i==12:return ['SCREEN_LOCAL_CLOSED']
    if i==58:return ['PC2_READY']
    if 59<=i<=61:return ['RENEWAL_SIGNED','GET_DONE','ISSUE_RETURNED']
    if i in (99,102,105,108):
        slot=(i-96)//3
        return ['FIRST_READY','FIRST_ALIVE','PROOF_NODE'+str(slot),'ARCHIVED_NODE'+str(slot)]
    if 72<=i<=110:return ['FIRST_READY','FIRST_ALIVE']
    if i==114:return ['NO_MEASURE_ACCESS','FIRST_FILES_DONE','FIRST_RETURNED']+['ARCHIVED_NODE'+str(j) for j in range(1,5)]
    if i==115:return ['FIVE_FINALIZED','THREE_SERVERS_STOPPED']
    if row['stage']=='register':return ['SERVER_READY','STORE_LOCAL_OR_UPLOAD_COMPLETE']
    return []

def checkpoint(host,row):
    require(host.setup(row)==row['setup'])
    require(host.recheck(row) is True)
    for name in prerequisites(row):require(host.evidence(row,name) is True)

def session(phase,pc,root,host):
    """One local lane. Caller provides a trusted foreground terminal, never a command string."""
    D=registry()
    rows=[r for r in route() if r['stage']==phase and r['pc']==pc]
    require(rows and type(pc)==int)
    lane=root/(phase+'-pc'+str(pc))
    try:lane.mkdir(mode=0o700)
    except FileExistsError:
        require(lane.is_dir() and not lane.is_symlink())
        for r in rows:
            state='DONE' if (lane/('%03d.done'%r['seq'])).is_file() else ('WAITING' if (lane/('%03d.waiting'%r['seq'])).is_file() else ('UNKNOWN' if (lane/('%03d.started'%r['seq'])).is_file() else 'NOT_STARTED'))
            print(r['seq'],r['key'],state)
            if state in ('NOT_STARTED','UNKNOWN'):break
        raise RuntimeError('STOP inspect only')
    for row in rows:
        k=row['key'];rec=D[k]
        label='%s PC%d #%d NB-%s %s'%(phase,pc,row['seq'],k,row['mode'])
        try:
            require(host.setup(row)==row['setup'] and host.boundary(row) is True) # preceding PC, clock, deadline and role
            if rec['manual']:
                require(host.permit(row) is True)
                checkpoint(host,row)
                mark(lane,row,'started')
                require(host.manual(row,None) is True)
            else:
                expected=sources(row,rec);public={}
                for src in ('card','file'):
                    if src in expected.values():
                        p,pin=host.origin(row,src)
                        data=card(p,pin,row,src)
                        require(set(data)=={n for n,x in expected.items() if x==src})
                        public.update(data)
                raw,v=render(row,rec,public,host.ask,host.show)
                require(host.permit(row) is True)
                checkpoint(host,row)
                require(raw==fill(rec,v))
                mark(lane,row,'started')
                if contract(row):
                    lines=completion(row,v,host.execute(row,raw))
                    host.present(row,lines)
                else:require(host.manual(row,raw) is True)
            require(host.proof(row) is True)
            state='waiting' if row['seq'] in WAITS else 'done'
            if state=='waiting':require(host.evidence(row,WAITS[row['seq']]) is True)
            mark(lane,row,state)
        except (Exception,KeyboardInterrupt,SystemExit):
            raise RuntimeError('STOP '+label+'; no retry; check closure and evidence') from None
    return len(rows)

# Only the rehearsal integrator supplies a transport. This module never opens a connection.
NOTICES={
 '155':'새 서버를 켭니다. 옛 서버로 돌아가지 않습니다. 배정 차단을 확인하세요.',
 '10c':'이 노드의 자동 부팅을 등록합니다. 만료와 노드 자리를 확인하세요.',
 '235c':'PC5 노드 상태를 바꿉니다. 원래 컨테이너 목록과 새 신호를 확인하세요.',
 '235b':'노드 감독 또는 전원을 변경합니다. 전원 중단 시 자동 복귀하지 않을 수 있습니다.',
 '235a':'PC5에서 해당 자리의 부팅 허가를 직접 서명하세요. 60초 미만이면 중단하세요.',
 '272':'현재 작업을 먼저 확인하세요. 기존 요청을 다시 만들지 마세요.',
 '274':'PC3에서 적은 작업 번호와 두 해시를 직접 대조하세요. 확인과 GET은 원래 창에서 합니다.',
 '275':'PC2에서 인증서를 발급합니다. 작업 번호와 현재 구성을 확인하고 직접 서명하세요.',
 '139':'이 노드에 새 인증서를 설치합니다. ROUND READY와 기한을 확인하세요.',
 '141':'서버 인증서를 전환합니다. 다섯 설치 기록이 모두 있어야 합니다.',
 '142a':'노드 마감 허가를 요청합니다. 여기서부터 5분입니다.',
 '142b':'해당 노드의 마감에 직접 서명하세요. PC4 요청과 일치해야 합니다.',
 '142c':'기존 인증서의 사용을 끝냅니다. 이 자리의 허가가 도착했는지 확인하세요.',
 '173':'PC5 노드의 기존 인증서 사용을 끝냅니다. 허가를 확인하세요.',
 '144':'갱신을 마감합니다. 남은 증명 전부와 임시 접속 제거를 먼저 확인하세요.',
 '175c':'임시 접속을 허용합니다. 그만두더라도 175d와 175e로 닫고 175f를 확인하세요.',
 '261':'목록의 컨테이너만 본인이 조작하세요. 복귀 전 새 신호를 확인하세요.'}
class Foreground:
    """Production-shaped console interface. Requires verified local host bindings."""
    def __init__(self,adapter,approved_pin):
        package(Path(__file__).resolve().parent,approved_pin)
        require(sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty())
        self.adapter=adapter
    def boundary(self,row):
        print(row['stage'],'PC',row['pc'],'#',row['seq'],'NB-'+row['key'],row['mode'],'node',row['target'] or '-')
        return self.adapter.ready(row)
    def setup(self,row):return self.adapter.terminal_setup(row)
    def recheck(self,row):return self.adapter.ready(row)
    def evidence(self,row,name):return self.adapter.evidence(row,name)
    def origin(self,row,src):return self.adapter.pinned_origin(row,src)
    def ask(self,name):
        print(name,'원본 화면 또는 별도 기록에서 직접 입력하세요. 암호와 일회용 번호를 넣지 마세요.')
        return input()
    def show(self,name,src,value):print(src,name,value)
    def permit(self,row):
        k=row['key']
        if k in NOTICES:
            print(NOTICES[k])
            if input('진행하려면 해당 NB 번호만 입력하세요. 취소는 Enter입니다. ')!=k:return False
        return True
    def execute(self,row,body):return self.adapter.terminal(row,body)
    def present(self,row,lines):
        for line in lines:print(line)
    def manual(self,row,body):
        print('여기서 수동으로 붙이기. 원래 창에서만 암호·서명·동의를 입력하세요.')
        if body is None:print('정본에서 해당 PC와 모드를 선택하세요.')
        else:print(body.decode('utf8'),end='')
        return self.adapter.manual_result(row)
    def proof(self,row):return self.adapter.after(row)

def report():
    import collections
    d=registry()
    for phase in dict.fromkeys(r['stage'] for r in route()):
        tally=collections.Counter()
        for r in route():
            if r['stage']!=phase:continue
            k=r['key'];rec=d[k]
            tally['calls']+=1
            tally['confirm']+=int(k in NOTICES)
            if rec['manual']:tally['original']+=1
            else:
                tally['checked' if contract(r) else 'manual-filled']+=1
                tally.update(sources(r,rec).values())
        print(phase,dict(tally))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['report','inspect','check'])
    parser.add_argument('--pin')
    args=parser.parse_args()
    if args.action=='check':
        package(Path(__file__).parent,args.pin)
        registry()
        print('PACKAGE_OK')
    elif args.action=='report':report()
    else:
        D=registry()
        for row in route():
            rec=D[row['key']]
            print(row,rec['manual'] or sources(row,rec))
