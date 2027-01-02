"""Private evidence preparation. No DB writes. No verdict is fabricated."""
import datetime as dt, json, os, sys, math, hashlib, subprocess as sp, stat, resource
from pathlib import Path
import psycopg

def need(x):
    if not x:raise ValueError('inconsistent input')

def load(p):
    s=p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_uid==os.getuid() and s.st_nlink==1 and not s.st_mode&0o077)
    return json.loads(p.read_bytes())

def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def write(p,v):
    with p.open('x') as f:
        json.dump(v,f,sort_keys=True);f.flush();os.fsync(f.fileno())

def verify(shots,goal):
    a,b,t,s=[shots[n] for n in ['before','after','target','still']]
    tm=lambda v:dt.datetime.fromisoformat(v)
    begin,fail,done,end=[tm(x['takenAt']) for x in (a,b,t,s)]
    need(isinstance(t.get('lastReplayAt'),str))
    replay=tm(t['lastReplayAt'])
    need(begin<=tm(goal)<fail<done<end and replay<=tm(goal))
    need(len({x['systemIdSha256'] for x in shots.values()})==1)
    need(len({x['instanceSha256'] for x in (a,b,s)})==1 and t['instanceSha256']!=a['instanceSha256'])
    need(t['timeline']>a['timeline']==b['timeline']==s['timeline'])
    need(all(x['inRecovery'] is False for x in shots.values()) and all(x['archiving'] is True for x in (a,b,s)))
    need(a['counts']!=b['counts'] or a['content']!=b['content'])
    for k in ('counts','content','authorisation','privileges'):
        need(a[k]==t[k] and b[k]==s[k])
    return math.ceil((fail-replay).total_seconds()),math.ceil((done-fail).total_seconds())

def main(mode,repo,folder,tenant,backup,base_sha,manifest,manifest_sha,*more):
    resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
    root,d,m=map(Path,[repo,folder,manifest])
    need(all(p.is_absolute() and p.resolve()==p for p in [root,d,m]))
    need(sha(m)==manifest_sha and not any(os.getenv(k) for k in ('CI','GITHUB_ACTIONS')))
    sys.path.insert(0,str(root/'tools'))
    import on_site_evidence as oe
    code='825de23c349467ee959921bf426ded0194bdb7a8'
    git=lambda *a:sp.check_output(['git','-C',root,*a],stderr=sp.DEVNULL).decode().strip()
    need(git('rev-parse','HEAD')==code and not git('status','--porcelain','--untracked-files=all'))
    dsn=os.environ['INV_READINESS_DSN']
    site=oe.Site(dsn,tenant);db=site.identity()
    need(not db['disposable'] and not db['recovering'])
    images=oe.approved_images(m,code,db)
    def now():
        with psycopg.connect(dsn) as c:
            c.execute('SET TRANSACTION READ ONLY')
            return c.execute('SELECT clock_timestamp()').fetchone()[0].isoformat()
    row=site.backup(backup)
    need(row and row['verified'] and row['offSite'] and row['kind']=='base' and row['bytes']>0)
    need(site.rows('SELECT checksum_sha256 FROM public.backup_records WHERE tenant_id=%s AND backup_id=%s',(tenant,backup))==[(base_sha,)])
    ident=[tenant,backup,base_sha,manifest_sha,db['system'],db['timeline'],db['revision'],db['epoch']]
    if mode=='before':
        need(not more);d.mkdir(mode=0o700)
        write(d/'start.json',dict(id=ident,at=now()))
    need(d.is_dir() and d.stat().st_uid==os.getuid() and not d.stat().st_mode&0o077)
    start=load(d/'start.json');need(ident==start['id'])
    def take(n):
        p=d/(n+'.json')
        sp.run([sys.executable,'-B',root/'tools/on_site_evidence.py','snapshot','--dsn-env','INV_READINESS_DSN','--out',p],check=True,capture_output=True,timeout=600)
        shot=load(p);oe._whole_database(shot,site.tables())
        need(shot['systemIdSha256']==db['system'] and shot['archiving'] is True)
        return shot
    if mode=='before':
        take('before');goal=now();write(d/'goal.json',dict(at=goal,before=sha(d/'before.json')))
        print('BEFORE_OK',goal);return
    goal=load(d/'goal.json');need(goal['before']==sha(d/'before.json'))
    if mode=='after':
        need(not more);before=load(d/'before.json');after=take('after')
        need(after['counts']['public.projects']==before['counts']['public.projects']+1)
        write(d/'failure.json',dict(after=sha(d/'after.json'),goal=sha(d/'goal.json')))
        print('AFTER_OK',after['takenAt']);return
    need(mode=='finish' and len(more)==1 and more[0]==sha(d/'target.json'))
    need(load(d/'failure.json')==dict(after=sha(d/'after.json'),goal=sha(d/'goal.json')))
    take('still')
    shots={n:load(d/(n+'.json')) for n in ('before','after','target','still')}
    rpo,db_elapsed=verify(shots,goal['at'])
    print('RPO_SECONDS',rpo,'DB_SNAPSHOT_SECONDS',db_elapsed)
    facts={n:dict(file=n+'.json',sha256=sha(d/(n+'.json'))) for n in shots}
    facts.update(backup=backup,targetTime=goal['at'])
    doc=dict(schemaVersion=oe.SCHEMA,item=oe.RECOVERY,codeSha=code,images=images,environment='production',syntheticData=False,systemIdSha256=db['system'],startedAt=start['at'],finishedAt=now(),facts=facts)
    write(d/(oe.RECOVERY+'.json'),doc)
    result=oe.judge(d,manifest=m,site=site,code_sha=code,committed=dt.datetime.fromisoformat(git('show','-s','--format=%cI',code)),now=dt.datetime.now(dt.timezone.utc),hosted=False)
    need(result[oe.RECOVERY]['status']=='PASS' and result[oe.RECOVERY]['automatic']['rpoSeconds']==rpo)
    print('PITR_EVIDENCE_CHECKED')
if __name__=='__main__':
    try:main(*sys.argv[1:])
    except Exception as e:
        print('STOP_EVIDENCE',type(e).__name__);sys.exit(2)
