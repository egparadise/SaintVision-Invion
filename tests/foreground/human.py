"""Human-confirmed, foreground only."""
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


HERE=Path(__file__).resolve().parent
PLAN='252830f492406e213e4e84d0ca073a39cc8f6645ed439a4c2b6e1353d5846a38'
REG='970a2168bc2e35ce0b08c2704a22d63da0c4d599bced7a22d4896583b33e71d6'
def load():
    return checked(readfile(HERE/'plan.json'),PLAN),checked(readfile(HERE/'blocks.json'),REG)
def fields(row,rec):
    for slot in rec['slots']:
        name=slot['name']
        if name not in row['fields']:continue
        if row['key']=='197' and name=='OLD':
            slot=dict(slot,pattern='absent' if row['stage']=='S13' else HEX)
        if row['key']=='197' and name=='SELECTED':slot=dict(slot,pattern='sha256:'+HEX)
        yield slot
def fill(r,b,values):
    raw=b['raw'].encode()
    require(not r['manual'] and digest(raw)==b['sha'] and len(b['slots'])==b['count'])
    require(list(t['name'] for t in fields(r,b))==r['fields'] and set(values)==set(r['fields']))
    require(all(values[n]==v for n,v in r['fixed'].items()))
    out=b'';pos=0;edits=[]
    for t in fields(r,b):
        v=values[t['name']]
        validate(t,v)
        a,c=t['start'],t['end']
        require(pos<=a<c<=len(raw))
        out+=raw[pos:a]
        tok=(shlex.quote(v) if b['shell']=='bash' else "'"+v+"'").encode()
        edits.append((len(out),len(out)+len(tok),a,c))
        out+=tok;pos=c
    out+=raw[pos:]
    require(not re.search(rb'<[A-Za-z0-9_.\x80-\xff][^<>\n]*>',out) and b'{{C19' not in out)
    restore(raw,out,edits)
    for k,(data,h) in {'10b':('REQUEST','REQUEST_SHA'),'10c':('GRANT','GRANT_SHA'),'235a':('GRANT','SHA')}.items():
        if r['key']==k:require(digest(base64.b64decode(values[data],validate=True))==values[h])
    if r['key']=='272' and r['mode']=='import':require(re.fullmatch(JOB,values['JOB']))
    if r['key']=='174' and r['mode']!='observe':
        require(values['BATCH']=='-' if r['mode'] in ('gather','seal') else re.fullmatch(HEX,values['BATCH']))
    if r['key']=='179' and r['mode']=='after':require(values['BUNDLE']!='none')
    return out
def say(*a):print(*a,file=sys.stderr,flush=True)
def ask(prompt):
    say(prompt)
    return input()
def lookup(v):
    if type(v)==str:return '카드',v
    require(set(v)=={'path','field'} and Path(v['path']).is_absolute())
    p=Path(v['path'])
    require(p.suffix=='.json' and p.stat().st_size<=1048576)
    return '공개 결과 '+str(p)+' / '+v['field'],json.loads(readfile(p),object_pairs_hook=unique)[v['field']]
def prepare(r,b,card):
    require(not r['manual'] and set(card)==set(r['fields'])-set(r['fixed'])-set(r['why']))
    v={}
    for t in fields(r,b):
        name=t['name']
        if name in r['why']:v[name]=ask(name+' · '+r['why'][name]+' (직접 입력)')
        else:
            src,v[name]=('고정',r['fixed'][name]) if name in r['fixed'] else lookup(card[name])
            validate(t,v[name])
            say(name,src,v[name])
    return fill(r,b,v)
def lane(rows,pc,phase):
    return [r for r in rows if r['pc']==pc and r['phase']==phase]
def run():
    op,pc,phase,path,pin,state,seq,rc=sys.argv[1:]
    rows,reg=load()
    steps=lane(rows,int(pc),phase)
    require(steps and sys.stdin.isatty() and sys.stderr.isatty())
    folder=Path(state)/(phase+'-pc'+pc)
    if op=='open':
        if folder.exists():
            for step in steps:
                label=str(step['seq'])
                say(label,step['key'],'완료' if (folder/(label+'.done')).exists() else '상태 미확인' if (folder/label).exists() else '미시작')
            raise ValueError
        require(Path(state).is_absolute() and not Path(state).is_symlink())
        checked(readfile(Path(path)),pin)
        folder.mkdir(mode=0o700)
        say('이 창의 준비:',steps[0]['setup'],'· 다른 창 설정과 섞지 마세요.')
        print(' '.join(str(x['seq']) for x in steps));return
    r=next(x for x in steps if str(x['seq'])==seq)
    b=reg[r['key']]
    done=folder/(seq+'.done')
    started=folder/seq
    say(phase,'PC'+pc,'#'+seq,'NB-'+r['key'],r['mode'],r['action'],('node'+str(r['target'])) if r['target'] else '')
    try:
        require(not done.exists() and all((folder/(str(x['seq'])+'.done')).exists() for x in steps if x['seq']<r['seq']))
        if op=='finish':
            say('종료 코드',rc if not r['manual'] else '별도 창에서 확인')
            require(started.is_file() and rc=='0')
            checks=r['expected'].split(' 및 ')
            if r['key']=='T2':checks=['NORMAL= 경로','STATE= 경로','BUNDLE= 경로','중단이나 오류 표시 없음']
            say('다음 항목을 모두 확인하세요.')
            for check in checks:say('  •',check)
            require(ask('모두 맞습니까? 맞으면 YES')=='YES')
            done.touch(exist_ok=False);return
        require(op=='prepare' and not started.exists())
        data=checked(readfile(Path(path)),pin)
        require((data['pc'],data['phase'],data['plan'])==(int(pc),phase,PLAN))
        require(set(data['rows'])=={str(x['seq']) for x in steps})
        say('터미널 준비',r['setup'],'· 중단 시',r['stop'])
        if r['wait']:
            if r.get('barrier',True):require(ask(r['wait']+' Enter')=='')
            else:say(r['wait'])
        if r['manual']:
            require(data['rows'][seq]=={})
            say('별도 창에서 직접 붙일 예정입니다. 아직 실행하지 마세요.',r['manual'],b['file'],b['sha'])
            body=b'MANUAL'
        else:
            require(b['shell']==('powershell' if os.name=='nt' else 'bash'))
            body=prepare(r,b,data['rows'][seq])
        if r['word']:require(ask('직접 결정 · '+r['action']+' 진행하려면 '+r['word'])==r['word'])
        require(ask('준비한 창과 대상이 맞으면 Enter, 다른 입력은 중단')=='')
        started.touch(exist_ok=False)
        if r['manual']:say('지금 별도 창에서 직접 붙이고 실행 결과와 종료 코드를 확인하세요.')
        print(base64.b64encode(body).decode())
    except (Exception,KeyboardInterrupt):
        say('STOP',seq,r['stop']);raise
if __name__=='__main__':
    try:run()
    except (Exception,KeyboardInterrupt):
        say('STOP · 다시 실행하지 말고 상태부터 확인하세요.');sys.exit(1)
