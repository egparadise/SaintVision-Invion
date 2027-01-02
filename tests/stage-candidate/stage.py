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
    require(not HOLE.search(out) and b'{{C19' not in out)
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

def route():
    rows=[]
    def put(pc,k,mode='',target=0):
        rows.append(dict(seq=len(rows)+1,stage=phase,pc=pc,key=k,mode=mode,target=target))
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
    return fill(rec,values),values

# The adapter must retain the same terminal and independently prove host and stage.
# No terminal transport or live credentials are included in the acceptance kit.
def contract(row):
    k=row['key']
    return k in ('10a','10b','10c','236a','236b','273a','273b') or (k=='235c' and row['mode']=='stop')

def completion(row,v,result):
    rc,out,err,returned=result
    require(type(rc)==int and rc==0 and returned is True and type(out)==bytes and type(err)==bytes)
    require(len(out)<=32768 and len(err)<=2048)
    k=row['key']
    require(contract(row))
    ps=k in ('236b','235c','273a')
    nl=b'\r\n' if ps else b'\n'
    require(out.endswith(nl))
    lines=out[:-len(nl)].decode('utf8').split(nl.decode())
    require(all(x and x.isprintable() for x in lines))
    if not ps:require(lines.pop()=='종료 코드 0')
    if k!='10a':require(not err)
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
    if os.name=='posix':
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
            state='DONE' if (lane/('%03d.done'%r['seq'])).is_file() else 'UNKNOWN'
            print(r['seq'],r['key'],state)
            if state=='UNKNOWN':break
        raise RuntimeError('STOP inspect only')
    for row in rows:
        k=row['key'];rec=D[k]
        label='%s PC%d #%d NB-%s %s'%(phase,pc,row['seq'],k,row['mode'])
        try:
            require(host.boundary(row) is True) # preceding PC, clock, deadline and role
            if rec['manual']:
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
                require(raw==fill(rec,v))
                mark(lane,row,'started')
                if contract(row):
                    lines=completion(row,v,host.execute(row,raw))
                    host.present(row,lines)
                else:require(host.manual(row,raw) is True)
            require(host.proof(row) is True)
            mark(lane,row,'done')
        except (Exception,KeyboardInterrupt,SystemExit):
            raise RuntimeError('STOP '+label+'; no retry; check closure and evidence') from None
    return len(rows)
