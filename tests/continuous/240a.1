( start || exit
OUT='<NB-231의 새 자료 폴더>'
PIN='<NB-231의 data-services.json 승인 SHA256>'
STEP='<create 또는 check>'
filled "$OUT" "$PIN" "$STEP"
[[ $EUID = 0 && $STEP =~ ^(create|check)$ && $PIN =~ ^[0-9a-f]{64}$ ]]
env -i PATH=/usr/bin:/bin /opt/saintvision/venv/bin/python -IB - "$OUT" "$PIN" "$STEP" <<'PY'
import hashlib,json,os,re,stat,subprocess,sys,psycopg
from pathlib import Path
def need(ok):
    if not ok: raise SystemExit("중단: 승인 파일, 로컬 게시, DB 또는 대상 경로 불일치")
def protected(p,directory=False):
    s=p.lstat()
    need(p.is_absolute() and p.resolve(strict=True)==p and s.st_uid==0)
    need(s.st_mode==0o40700 if directory else s.st_mode==0o100600 and s.st_nlink==1)
    for parent in p.parents:
        st=parent.lstat()
        need(st.st_uid==0 and not st.st_mode&0o022)
def sync(d):
    fd=os.open(d,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)
def docker(*args):
    return subprocess.check_output(['/usr/bin/docker',*args],stderr=subprocess.DEVNULL,timeout=12,text=True).strip()
def main():
    os.umask(0o077)
    out=Path(sys.argv[1]); target=Path('/root/sv-backup-db')
    protected(out,True)
    meta=out/'data-services.json'; config=out/'server.env'
    protected(meta); protected(config)
    raw=meta.read_bytes()
    need(hashlib.sha256(raw).hexdigest()==sys.argv[2])
    doc=json.loads(raw); pg=doc['postgres']
    rows=config.read_text().splitlines()
    def field(k):
        found=[x.split('=',1)[1] for x in rows if x.startswith(k+'=')]
        need(len(found)==1)
        return found[0]
    need(field('INV_RELEASE_COMPOSE_PROJECT')==doc['project'] and field('INV_POSTGRES_VOLUME')==pg['volume'])
    secret=field('POSTGRES_PASSWORD')
    need(re.fullmatch('[0-9a-f]{64}',secret))
    probe='{{.Id}} {{.Image}} {{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}} {{.State.Running}} {{json .NetworkSettings.Ports}}'
    cid,image,volume,running,ports=docker('inspect','--type','container','--format',probe,'saintvision-postgres').split(' ',4)
    need([cid,image,volume,running]==[pg['container'],pg['image'],pg['volume'],'true'])
    need(json.loads(ports)=={'5432/tcp':[{'HostIp':'127.0.0.1','HostPort':'5432'}]})
    query="SELECT system_identifier::text||':'||oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()"
    actual=docker('exec',cid,'psql','-XAtw','-U','postgres','-d','saintvision','-c',query)
    need(re.fullmatch(r'[0-9]+:[0-9]+',actual))
    service=target/'service.conf'; pwd=target/'pass'
    values={service:b'[sv_backup]\nhost=127.0.0.1\nport=5432\ndbname=saintvision\nuser=postgres\npassfile=/root/sv-backup-db/pass\noptions=-c default_transaction_read_only=on\n',pwd:('127.0.0.1:5432:saintvision:postgres:'+secret+'\n').encode()}
    if sys.argv[3]=='create':
        target.mkdir(mode=0o700)
        sync(target.parent)
        for path,data in values.items():
            with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),'wb') as stream:
                stream.write(data); stream.flush(); os.fsync(stream.fileno())
    protected(target,True)
    need(set(target.iterdir())==set(values))
    for path,data in values.items():
        protected(path); need(path.read_bytes()==data)
    sync(target)
    os.environ.update(PGSERVICEFILE=str(service),PGPASSFILE=str(pwd))
    with psycopg.connect(service='sv_backup',connect_timeout=5) as conn:
        need(conn.execute('SHOW transaction_read_only').fetchone()==('on',))
        need(conn.execute(query).fetchone()==(actual,))
        need(conn.execute("SELECT current_user,session_user,current_database(),pg_is_in_recovery()").fetchone()==('postgres','postgres','saintvision',False))
    print('BACKUP_FILES_READY')
try: main()
except Exception: raise SystemExit("중단: 파일 또는 DB 확인 실패. 기존 파일을 덮지 말고 중단 표를 보세요") from None
PY
)
