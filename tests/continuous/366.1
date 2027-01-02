( start || exit
[ "$(id -u)" = 0 ] || { echo '중단: PC3 root 창에서 NB-T0과 NB-T1을 먼저 붙이세요' >&2; exit 2; }
filled "${PYTHON_BIN-}" "${PRIVATE-}" || exit 2
umask 077
env -i PATH=/usr/bin:/bin LC_ALL=C.UTF-8 "$PYTHON_BIN" -IB - "$PRIVATE" <<'PY'
from pathlib import Path
import hashlib, json, os, re, stat, subprocess, sys
import psycopg
def need(ok, why):
    if not ok: raise SystemExit('중단: '+why)
def safe(p, folder=False):
    m=p.lstat()
    need(p.is_absolute() and p.resolve(strict=True)==p and m.st_uid==0 and not m.st_mode&0o077 and
         (stat.S_ISDIR(m.st_mode) if folder else stat.S_ISREG(m.st_mode) and m.st_nlink==1),
         '보호 폴더와 파일의 소유자, 권한, 링크를 확인하세요')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def main():
    root=Path(sys.argv[1])
    safe(root,True)
    dest=root/'space.json'
    need(not os.path.lexists(dest),'space.json이 이미 있습니다. 중간 파일도 지우거나 덮지 말고 알리세요')
    tool=Path('/root/sv-tools/db-move/replace_guard.py')
    safe(tool)
    need(sha(tool)=='b0b0813420a040d319ace2d0eae93eb5e96eaf2a5fb3e89a050a0b1722116e56','replace_guard.py 지문이 다릅니다')
    base=Path('/run/sv-move-db')
    home=base/'old'
    record=base/'old.json'
    safe(base,True)
    safe(home,True)
    safe(record)
    meta=json.loads(record.read_bytes())
    for name in ('service','pass'):
        safe(home/name)
        need(sha(home/name)==meta['files'][name],'NB-323 old 접속 파일이 바뀌었습니다')
    os.environ.update(PGSERVICE='move', PGSERVICEFILE=str(home/'service'), PGPASSFILE=str(home/'pass'),
                      PGOPTIONS='-c default_transaction_read_only=on', PGCONNECT_TIMEOUT='5')
    with psycopg.connect('') as db:
        need(db.info.port==int(meta['port']) and db.info.dbname==meta['database'] and db.info.host=='127.0.0.1','옛 DB 주소 또는 이름이 다릅니다')
        box=meta['container']
        need(re.fullmatch('[0-9a-f]{64}',box),'옛 컨테이너 번호가 다릅니다')
        def inside(*args):
            r=subprocess.run(['docker','exec','-u','postgres',box,*args],capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=45)
            need(r.returncode==0,'옛 컨테이너의 DB를 읽지 못했습니다')
            return r.stdout.strip()
        mark=inside('cat','/proc/1/cwd/postmaster.pid')
        row=mark.split('\n')
        need(len(row)==8 and row[0]=='1' and row[7]=='ready' and re.fullmatch('/[A-Za-z0-9._/-]+',row[4]) and re.fullmatch('[1-9][0-9]{1,4}',row[3]),'옛 DB 소켓과 포트를 확인하세요')
        sql="select system_identifier::text||':'||oid::text from pg_control_system(),pg_database where datname=current_database()"
        need(db.execute("select pg_read_file('postmaster.pid')").fetchone()[0].strip()==mark and
             db.execute(sql).fetchone()[0]==inside('psql','-h',row[4],'-p',row[3],'-XAtw','-U','postgres','-d',meta['database'],'-c',sql),'옛 컨테이너와 접속한 DB가 다릅니다')
        total,other=db.execute("select count(*),count(*) filter(where status is distinct from 'offline') from inv.nodes").fetchone()
        need(total>0,'옛 노드 기록이 없습니다')
        need(not other,'offline이 아닌 옛 노드가 있습니다. 옛 노드 정지를 확인하세요')
    r=subprocess.run([sys.executable,'-IB',str(tool),'record',str(dest)],capture_output=True,stdin=subprocess.DEVNULL,timeout=300)
    need(r.returncode==0,'옛 DB 판, 작업 공간과 파일 참조, 노드 상태를 확인하세요. 남은 파일을 지우지 마세요')
    safe(dest)
    h=sha(dest)
    need(r.stdout==('REPLACE_REVIEW '+h+'\n').encode(),'기록 지문이 다릅니다')
    rows=json.loads(dest.read_bytes())
    fd=os.open(root,os.O_DIRECTORY|os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)
    for name,(count,_) in sorted(rows.items()): print('REPLACE_COUNT',name,count)
    print('REPLACE_REVIEW',h)
try: main()
except Exception: raise SystemExit('중단: NB-323 old와 보호 폴더, 도구, 접속 상태를 확인하세요. 남은 기록은 보존하세요') from None
PY
)
