( start || exit
CONFIRM='<이번 작업의 파일 두 개를 확인했으면 REMOVE>'
[[ $EUID = 0 && $CONFIRM = REMOVE ]]
/usr/bin/python3 -ISB - <<'PY'
import os,stat
from pathlib import Path
d=Path('/root/sv-backup-db')
def need(ok):
    if not ok: raise SystemExit("중단: 다른 경로나 파일입니다. 삭제하지 않습니다")
st=d.lstat()
need(d.resolve()==d and st.st_uid==0 and st.st_mode==0o40700)
paths=set(d.iterdir())
need(paths<={d/'pass',d/'service.conf'})
for p in paths:
    s=p.lstat()
    need(s.st_uid==0 and s.st_mode==0o100600 and s.st_nlink==1)
for p in paths: p.unlink()
d.rmdir()
fd=os.open(d.parent,os.O_DIRECTORY|os.O_RDONLY)
try: os.fsync(fd)
finally: os.close(fd)
need(not os.path.lexists(d))
print('BACKUP_FILES_REMOVED')
PY
)
